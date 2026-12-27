#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Parsing and writing of dnsmasq config files, lease files, and hosts files.

This module contains only pure, side-effect-free logic and does not depend on
any web framework such as bottle (for testability).

The parsing rules remain compatible with the legacy version (app/index.py).
"""

from __future__ import annotations

import datetime
import errno
import hashlib
import io
import logging
import os
import re
import shutil
import stat as stat_module
import tempfile
from typing import Any, Iterable

logger = logging.getLogger(__name__)

# errno values returned when the file cannot be replaced by rename.
# EBUSY: the target is a bind-mounted file (e.g. a single file passed via -v in Docker)
# EXDEV: the temp file and the target are on different filesystems
# EACCES / EPERM: the target file is writable, but its parent directory is not
# EROFS: same, when the directory is mounted read-only (e.g. systemd's
#        ProtectSystem=full with only the config file in ReadWritePaths)
_RENAME_FALLBACK_ERRNOS = frozenset({
    errno.EBUSY, errno.EXDEV, errno.EACCES, errno.EPERM, errno.EROFS,
})

# Appended to the name of the config file for the backup. dnsmasq skips files whose
# names end in "~" when it loads a whole directory (conf-dir). It loaded the ".bak"
# files used up to 0.6.0, and did not start because of the duplicate addresses
BACKUP_SUFFIX = '~'
OLD_BACKUP_SUFFIX = '.bak'

# Strings considered valid host names. dnsmasq also accepts names that start
# with a digit (3dprinter) and names with a domain part (nas.lan)
RE_HOST_NAME = re.compile(r'[a-zA-Z0-9][-_a-zA-Z0-9]*(\.[-_a-zA-Z0-9]+)*')

# Lease time as dnsmasq reads it: digits with an optional unit (45, 30m, 12h, 1w)
RE_LEASE_TIME = re.compile(r'[0-9]+[smhdw]?', re.IGNORECASE)

# Directive handled in the config file
DHCP_HOST_PREFIX = 'dhcp-host='

# dnsmasq also accepts spaces around the "="
RE_DHCP_HOST = re.compile(r'dhcp-host\s*=')

# dnsmasq reads at most this many bytes of a line, and takes the rest for another line
MAX_LINE_BYTES = 1024

# A quoted string (in which "," and "#" have no special meaning), or the "#" of a
# trailing comment. As in dnsmasq, a "#" starts a comment only after whitespace
RE_QUOTED_OR_COMMENT = re.compile(r'"(?:\\.|[^"\\])*"?|(?<=\s)#')

# A comma-separated field, which may contain quoted strings
RE_FIELD = re.compile(r'(?:"(?:\\.|[^"\\])*"?|[^",])+')


def parse_hosts(lines: Iterable[str]) -> list[dict[str, Any]]:
    """Parse the hosts file format (``/etc/hosts``).

    Args:
        lines: Sequence of lines (may include trailing newlines).

    Returns:
        A list of dicts with ``{'num', 'addr', 'names'}``.
    """
    hosts: list[dict[str, Any]] = []
    for line in lines:
        line = line.strip()
        # Skip blank lines and lines starting with a comment
        if not line or line[0] == '#':
            continue
        fields = line.split()
        if len(fields) < 2:
            continue
        names: list[str] = []
        for field in fields[1:]:
            field = field.strip()
            if field.startswith('#'):
                # Everything after "#" is a trailing comment, so stop here
                break
            names.append(field)
        if names:
            hosts.append({
                'num': len(hosts) + 1,
                'addr': fields[0],
                'names': names,
            })
    return hosts


def parse_leases(lines: Iterable[str]) -> list[dict[str, Any]]:
    """Parse a dnsmasq lease file.

    Args:
        lines: Sequence of lines. Each line has the form
            ``<expiry-epoch> <MAC> <IP> <hostname> <client-id>``.

    Returns:
        A list of lease info dicts.
    """
    leases: list[dict[str, Any]] = []
    for line in lines:
        fields = line.strip().split()
        if len(fields) < 5:
            continue
        lease: dict[str, Any] = {
            'num': len(leases) + 1,
            'epoch': fields[0],
            'mac': fields[1],
            'addr': fields[2],
            'name': fields[3],
            'id': fields[4],
        }
        # Do not let a line with a broken epoch bring down the whole UI
        try:
            epoch = float(fields[0])
            # dnsmasq writes 0 for a lease that never expires
            lease['timestamp'] = (
                str(datetime.datetime.fromtimestamp(epoch)) if epoch else 'never'
            )
        except (ValueError, OSError, OverflowError):
            lease['timestamp'] = ''
        leases.append(lease)
    return leases


def _split_comment(text: str) -> tuple[str, str | None]:
    """Split off a trailing comment (``None`` if there is none)."""
    for match in RE_QUOTED_OR_COMMENT.finditer(text):
        if match.group() == '#':
            return text[:match.start()], text[match.end():].strip()
    return text, None


def _parse_dhcp_host(remain: str) -> dict[str, Any]:
    """Parse the value part of ``dhcp-host=`` and build a host dict.

    Args:
        remain: The value part without ``dhcp-host=`` (trailing comment removed).

    Returns:
        The parsed dict. Fields that could not be identified go into ``extra``,
        and so does a second address, name or lease time, so that no field is
        lost when the line is written back.
    """
    host: dict[str, Any] = {}
    mac_list: list[str] = []
    extra_list: list[str] = []
    for field in RE_FIELD.findall(remain):
        field = field.strip()
        if not field:
            continue
        if len(field.split(':')) == 6 and not field.startswith(('[', 'id:')):
            # Six colon-separated parts = MAC address, unless it is an IPv6 address
            # ([2001:db8::1:2:3]) or a client ID (id:01:02:03:04:05)
            mac_list.append(field)
            continue
        if field == 'ignore':
            host['ignore'] = True
            continue
        if len(field.split('.')) == 4 and field.split('.')[0].isdigit():
            # Four dot-separated parts starting with a digit = IPv4 address
            key = 'addr'
        elif field == 'infinite' or RE_LEASE_TIME.fullmatch(field):
            key = 'lease'
        elif RE_HOST_NAME.fullmatch(field):
            key = 'name'
        else:
            key = ''
        if key and key not in host:
            host[key] = field
        else:
            extra_list.append(field)
    host['mac'] = mac_list
    host['extra'] = extra_list
    return host


def parse_config(lines: Iterable[str]) -> dict[str, Any]:
    """Extract and parse only the ``dhcp-host=`` lines of a dnsmasq config file.

    Lines other than ``dhcp-host=`` are not parsed, but are kept verbatim on save.

    Args:
        lines: Sequence of lines.

    Returns:
        A dict with ``{'hosts', 'ignored_hosts', 'num_lines'}``.
        Hosts with ``ignore`` set are sorted into ``ignored_hosts``.
    """
    hosts: list[dict[str, Any]] = []
    ignored_hosts: list[dict[str, Any]] = []
    num_lines = 0
    for i, line in enumerate(lines):
        num_lines = i + 1
        remain = line.strip()
        # A leading "#" means a commented-out (disabled) entry
        commented = False
        if remain[:1] == '#':
            commented = True
            remain = remain[1:].strip()
        directive = RE_DHCP_HOST.match(remain)
        if not directive:
            continue
        # The trailing comment is round-tripped as a UI note
        remain, comment = _split_comment(remain[directive.end():])
        host = _parse_dhcp_host(remain)
        if comment is not None:
            host['comment'] = comment
        host['line_num'] = i + 1
        host['line'] = line
        host['valid'] = not commented
        if host.get('ignore'):
            host['num'] = len(ignored_hosts) + 1
            ignored_hosts.append(host)
        else:
            host['num'] = len(hosts) + 1
            hosts.append(host)
    return {
        'hosts': hosts,
        'ignored_hosts': ignored_hosts,
        'num_lines': num_lines,
    }


def _non_blank(values: Iterable[str] | None) -> list[str]:
    """Return the stripped values, leaving out the blank ones."""
    return [value.strip() for value in values or [] if value.strip()]


def _split_eol(line: str) -> tuple[str, str]:
    """Split a line into its content and its line ending (may be empty)."""
    for eol in ('\r\n', '\n', '\r'):
        if line.endswith(eol):
            return line[:-len(eol)], eol
    return line, ''


def restore_newlines(text: str, lines: Iterable[str]) -> str:
    """Give ``text`` the CRLF line endings of the file it was edited from.

    A browser's text box turns every CRLF into LF. If all lines of the current
    file end with CRLF, convert them back.

    Args:
        text: Text sent by the text editor.
        lines: Lines of the current file, with their line endings.

    Returns:
        The text with CRLF line endings, or unchanged if the file does not
        consistently use them.
    """
    endings = {_split_eol(line)[1] for line in lines} - {''}
    if endings != {'\r\n'}:
        return text
    return text.replace('\r\n', '\n').replace('\n', '\r\n')


def host_to_line(host: dict[str, Any]) -> str:
    """Convert a host dict into a ``dhcp-host=`` line string.

    Args:
        host: A host dict in the form returned by :func:`parse_config`.
            Prefixed with ``##`` if ``delete`` is true, or ``#`` if ``valid`` is false.

    Returns:
        A single-line string without a newline.
    """
    fields: list[str] = []
    # dnsmasq requires "id:..." to come before the MAC.
    # Blank entries (a cleared text box) are dropped, not written as ", ,"
    extra_list = _non_blank(host.get('extra'))
    if extra_list:
        rest: list[str] = []
        for entry in extra_list:
            if entry.startswith('id:'):
                fields.append(entry)
            else:
                rest.append(entry)
        extra_list = rest
    mac_list = _non_blank(host.get('mac'))
    if mac_list:
        fields.append(','.join(mac_list))
    if host.get('name'):
        fields.append(host['name'])
    if host.get('addr'):
        fields.append(host['addr'])
    if extra_list:
        fields.append(', '.join(extra_list))
    if host.get('lease'):
        fields.append(host['lease'])
    if host.get('ignore'):
        fields.append('ignore')
    head = ''
    if host.get('delete', False):
        # Deletion double-comments with "##" so it is not picked up on reload
        head += '##'
    elif not host.get('valid', True) or not fields:
        head += '#'
    comment = host.get('comment') or ''
    if comment:
        comment = ' # ' + comment
    return head + DHCP_HOST_PREFIX + ', '.join(fields) + comment


def read_lines(path: str | None) -> list[str] | None:
    """Read a file as a list of lines.

    Args:
        path: Path of the file to read. Returns ``None`` if ``None`` or nonexistent.

    Returns:
        A list of lines, or ``None`` if it cannot be read.
    """
    if not path or not os.path.isfile(path):
        return None
    # surrogateescape preserves bytes that are invalid UTF-8 without loss.
    # Reading with errors='replace' would turn bytes in unchanged lines into
    # U+FFFD as well, since all lines are rewritten on save.
    # newline='' keeps CRLF line endings, which would otherwise become LF.
    with open(path, encoding='utf-8', errors='surrogateescape', newline='') as fobj:
        return fobj.readlines()


def file_digest(path: str | None) -> str:
    """Return the SHA-256 hex digest of a file's raw bytes.

    Used by the text editor to tell whether the file changed on disk since it
    was loaded (optimistic locking for whole-file saves).

    Args:
        path: Path of the file. ``None`` or a nonexistent file is allowed.

    Returns:
        The hex digest, or an empty string if the file does not exist.
    """
    if not path or not os.path.isfile(path):
        return ''
    digest = hashlib.sha256()
    with open(path, 'rb') as fobj:
        # Read in chunks so a large file is not loaded at once
        for chunk in iter(lambda: fobj.read(65536), b''):
            digest.update(chunk)
    return digest.hexdigest()


def stage_temp(path: str, lines: list[str]) -> str:
    """Write a list of lines to a temp file in the same directory as ``path``.

    Writing and replacing are separate steps so that validation before saving
    (``dnsmasq --test`` etc.) can run in between. The caller must dispose of
    the temp file with :func:`promote_staged` or ``os.unlink``.

    Args:
        path: Final destination path (the temp file is created in its directory).
        lines: Lines to write (each line includes its newline).

    Returns:
        Path of the created temp file.
    """
    # Follow a symlink, so that the file it points to is replaced, not the link
    path = os.path.realpath(path)
    directory = os.path.dirname(path)
    try:
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix='.dnsmasq-webconf-')
    except OSError as exc:
        if exc.errno not in _RENAME_FALLBACK_ERRNOS:
            raise
        # Some setups allow writing the target file but not its directory
        # (e.g. a single file bind-mounted in Docker and run with --user).
        # In that case create it in the system temp directory; on promotion,
        # promote_staged falls back to overwriting in place.
        fd, tmp_path = tempfile.mkstemp(prefix='.dnsmasq-webconf-')
    try:
        with os.fdopen(
            fd, 'w', encoding='utf-8', errors='surrogateescape', newline='',
        ) as fobj:
            fobj.writelines(lines)
            fobj.flush()
            os.fsync(fobj.fileno())
    except BaseException:
        # The caller does not know the path yet, so it cannot clean up
        os.unlink(tmp_path)
        raise
    # mkstemp creates files with 0600, so carry over the existing file's mode/owner.
    # Otherwise, in setups where dnsmasq runs as a different user, the config
    # file would become unreadable after the first save.
    if os.path.isfile(path):
        st = os.stat(path)
        os.chmod(tmp_path, stat_module.S_IMODE(st.st_mode))
        try:
            os.chown(tmp_path, st.st_uid, st.st_gid)
        except OSError:
            # Only root can give a file away, but the group can be kept by any
            # member of it. promote_staged deals with an owner that differs
            try:
                os.chown(tmp_path, -1, st.st_gid)
            except OSError:
                pass
    return tmp_path


def _would_change_owner(tmp_path: str, path: str) -> bool:
    """Whether replacing ``path`` by ``tmp_path`` changes its owner or group."""
    try:
        old, new = os.stat(path), os.stat(tmp_path)
    except OSError:
        return False
    return (old.st_uid, old.st_gid) != (new.st_uid, new.st_gid)


def promote_staged(path: str, tmp_path: str, backup: bool = True) -> None:
    """Replace the actual destination with the validated temp file.

    Normally swaps it in atomically with ``os.replace``. When rename is not
    possible (e.g. a bind-mounted file or an unwritable parent directory),
    falls back to overwriting the existing file in place (the inode is kept).
    This path is not atomic, but there is no other way to save. The same goes for
    a file of another user, which would otherwise become the current user's.

    Args:
        path: Destination path.
        tmp_path: Path of the temp file returned by :func:`stage_temp`.
        backup: If true, back up the existing file as ``<path>~``.
    """
    if backup and os.path.isfile(path):
        # Keep one generation of the previous content (copy2 keeps metadata)
        try:
            shutil.copy2(path, path + BACKUP_SUFFIX)
        except OSError as exc:
            if exc.errno not in _RENAME_FALLBACK_ERRNOS:
                raise
            # A backup cannot be created when the directory is not writable.
            # Saving itself is still possible, so just warn and continue.
            logger.warning(
                'Could not create backup %s%s: %s', path, BACKUP_SUFFIX, exc)
    # Follow a symlink, so that the file it points to is replaced, not the link
    path = os.path.realpath(path)
    if _would_change_owner(tmp_path, path) and os.access(path, os.W_OK):
        # Others may rely on it to read or edit the file
        logger.info('Overwriting %s in place to keep its owner and group', path)
        _overwrite_in_place(tmp_path, path)
        os.unlink(tmp_path)
        return
    try:
        os.replace(tmp_path, path)
    except OSError as exc:
        if exc.errno not in _RENAME_FALLBACK_ERRNOS:
            raise
        logger.info(
            'Cannot replace %s by rename (%s); overwriting it in place',
            path, errno.errorcode.get(exc.errno, exc.errno),
        )
        _overwrite_in_place(tmp_path, path)
        os.unlink(tmp_path)


def _overwrite_in_place(src_path: str, dst_path: str) -> None:
    """Overwrite ``dst_path`` with the content of ``src_path`` (keeps inode/mode).

    If writing fails (e.g. the disk is full), the previous content is put back:
    where this is used, there is often no backup to recover it from.

    Args:
        src_path: File holding the content to write.
        dst_path: File to overwrite.
    """
    with open(src_path, 'rb') as src:
        new_content = src.read()
    # Unlike mode 'wb', this does not empty the file before anything is written.
    # Unbuffered, so that a failed write leaves nothing behind to be flushed later
    fd = os.open(dst_path, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, 'r+b', buffering=0) as dst:
        old_content = dst.read()
        try:
            _rewrite(dst, new_content)
        except OSError:
            try:
                _rewrite(dst, old_content)
            except OSError as exc:
                logger.error('Could not restore %s: %s', dst_path, exc)
            raise


def _rewrite(fobj: io.FileIO, content: bytes) -> None:
    """Replace the whole content of an open, unbuffered file."""
    fobj.seek(0)
    rest = memoryview(content)
    while rest:
        # An unbuffered write may write only a part
        rest = rest[fobj.write(rest):]
    fobj.truncate()
    os.fsync(fobj.fileno())


def write_lines_atomic(path: str, lines: list[str], backup: bool = True) -> None:
    """Atomically write a list of lines to a file.

    Writes to a temp file in the same directory and swaps it in with
    ``os.replace``, so an interrupted write does not corrupt the config file.

    Args:
        path: Destination path.
        lines: Lines to write (each line includes its newline).
        backup: If true, back up the existing file as ``<path>~``.
    """
    tmp_path = stage_temp(path, lines)
    try:
        promote_staged(path, tmp_path, backup=backup)
    except BaseException:
        # Do not leave the temp file behind if promotion fails
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _invalid_reason(host: Any) -> str | None:
    """Check that an entry from the UI can be written as a single line.

    Args:
        host: Entry sent by the client (any JSON value).

    Returns:
        Why it cannot be written, or ``None`` if it can.
    """
    if not isinstance(host, dict):
        return 'entry is not an object'
    values: list[Any] = [host.get(key) or '' for key in ('name', 'addr', 'lease', 'comment')]
    for key in ('mac', 'extra'):
        items = host.get(key) or []
        if not isinstance(items, list):
            return f'{key} is not a list'
        values.extend(items)
    for value in values:
        if not isinstance(value, str):
            return 'a field is not a string'
        # A line break would add another directive to the config file
        if '\n' in value or '\r' in value:
            return 'a field contains a line break'
    size = len(host_to_line(host).encode('utf-8', errors='surrogatepass'))
    if size > MAX_LINE_BYTES:
        return f'the line is too long for dnsmasq ({size} bytes; at most {MAX_LINE_BYTES})'
    return None


def _line_problem(lines: list[str], host: dict[str, Any]) -> dict[str, Any] | None:
    """Check that the line an entry is to replace is still the one the UI loaded.

    Args:
        lines: Current lines of the config file.
        host: Entry to be written over an existing line.

    Returns:
        The report fields saying why it cannot be written, or ``None`` if it can.
    """
    line_num = host.get('line_num')
    if not isinstance(line_num, int):
        return {'status': 'invalid', 'message': 'missing line_num'}
    if not (1 <= line_num <= len(lines)):
        return {
            'status': 'out_of_range',
            'line_num': line_num,
            'message': 'line number is out of range',
        }
    # Compare with the original at load time to detect external modification.
    # Line endings are left out: appending may have just added one
    if _split_eol(lines[line_num - 1])[0] != _split_eol(str(host.get('line', '')))[0]:
        return {
            'status': 'conflict',
            'line_num': line_num,
            'message': 'file changed on disk since it was loaded; entry skipped',
        }
    return None


def _active_addresses(lines: list[str]) -> dict[str, list[int]]:
    """Map each reserved IP address to the numbers of the lines in effect."""
    config = parse_config(lines)
    line_nums: dict[str, list[int]] = {}
    for host in config['hosts'] + config['ignored_hosts']:
        if host['valid'] and host.get('addr'):
            line_nums.setdefault(host['addr'], []).append(host['line_num'])
    return line_nums


def apply_changes_without_duplicates(
    lines: list[str],
    hosts: Iterable[dict[str, Any]],
    known_duplicates: Iterable[str],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Apply changes, leaving out those that reserve an IP address twice.

    dnsmasq does not start with such a config. The UI warns about duplicates it can
    see, but not about an entry that someone else added after the page was loaded:
    appended lines do not conflict with each other.

    Args:
        lines: All lines of the current config file.
        hosts: Sequence of host dicts sent from the UI.
        known_duplicates: Addresses the user chose to save although they are used
            by more than one entry.

    Returns:
        The same as :func:`apply_changes`. Entries left out are a ``conflict``.
    """
    allowed = set(known_duplicates)
    targets = [h for h in hosts if not isinstance(h, dict) or h.get('changed', False)]
    refused: dict[int, dict[str, Any]] = {}
    while True:
        kept = [i for i in range(len(targets)) if i not in refused]
        new_lines, report = apply_changes(lines, [targets[i] for i in kept])
        addresses = {
            num: (addr, [other for other in nums if other != num])
            for addr, nums in _active_addresses(new_lines).items()
            if len(nums) > 1 and addr not in allowed
            for num in nums
        }
        found = {}
        for i, item in zip(kept, report):
            if item['status'] not in ('appended', 'updated'):
                continue
            if item['line_num'] in addresses:
                addr, others = addresses[item['line_num']]
                found[i] = {
                    'status': 'conflict',
                    'host': item['host'],
                    'message': f'{addr} is also used by line {others[0]}',
                }
        if not found:
            break
        if any(targets[i].get('moved') for i in found):
            # Entries that traded lines are written all or not at all
            for i, item in zip(kept, report):
                if targets[i].get('moved') and i not in found:
                    found[i] = {
                        'status': 'conflict',
                        'host': item['host'],
                        'message': (
                            'not moved, because another moved entry could not be saved'
                        ),
                    }
        # Leaving an entry out can bring its old address back, so check again
        refused.update(found)
    written = iter(report)
    return new_lines, [refused.get(i) or next(written) for i in range(len(targets))]


def apply_changes(
    lines: list[str],
    hosts: Iterable[dict[str, Any]],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Apply changed hosts to the config file lines.

    Never rewrites non-``dhcp-host=`` lines or unchanged lines (non-destructive).
    When replacing an existing line, checks that it still matches the original
    the UI loaded; if not, it is reported as a conflict, not overwritten
    (optimistic locking).

    Entries with ``moved`` set have traded lines with each other. Writing only some
    of them would overwrite the others, so they are written all or not at all.

    Args:
        lines: All lines of the current config file.
        hosts: Sequence of host dicts sent from the UI.

    Returns:
        A tuple ``(updated lines, report)``. The report has one item per changed
        host, in the same order:
        ``{'status': 'appended'|'updated'|'conflict'|'out_of_range'|'invalid', ...}``.
        Items that were applied carry the new ``line``.
    """
    lines = list(lines)
    # Line ending for appended lines: the one the file already uses
    file_eol = (_split_eol(lines[0])[1] if lines else '') or '\n'
    report: list[dict[str, Any]] = []
    hosts = list(hosts)
    can_move = not any(
        _invalid_reason(host) or (not host.get('appended') and _line_problem(lines, host))
        for host in hosts
        if isinstance(host, dict) and host.get('changed') and host.get('moved')
    )
    for host in hosts:
        if isinstance(host, dict) and not host.get('changed', False):
            continue
        reason = _invalid_reason(host)
        if reason is not None:
            report.append({
                'status': 'invalid',
                'host': '(invalid entry)',
                'message': reason,
            })
            continue
        label = host.get('name') or (host.get('mac') or [''])[0] or '(no name)'
        new_line = host_to_line(host)
        appended = host.get('appended', False)
        problem = None if appended else _line_problem(lines, host)
        if problem is None and host.get('moved') and not can_move:
            problem = {
                'status': 'conflict',
                'message': 'not moved, because another moved entry could not be saved',
            }
        if problem is not None:
            report.append({'host': label, **problem})
            continue
        if appended:
            # Without this, a last line that lacks a newline would run into the new one
            if lines and not _split_eol(lines[-1])[1]:
                lines[-1] += file_eol
            lines.append(new_line + file_eol)
            report.append({
                'status': 'appended',
                'host': label,
                'line_num': len(lines),
                'line': lines[-1],
            })
            continue
        line_num = host['line_num']
        lines[line_num - 1] = new_line + _split_eol(lines[line_num - 1])[1]
        report.append({
            'status': 'updated',
            'host': label,
            'line_num': line_num,
            'line': lines[line_num - 1],
        })
    return lines, report
