#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lightweight web UI for editing dnsmasq static DHCP reservations.

Performs "non-destructive editing": instead of regenerating the existing
dnsmasq config file, it replaces only the ``dhcp-host=`` lines that changed.
"""

from __future__ import annotations

import argparse
import datetime
import ipaddress
import json
import logging
import os
import subprocess
import sys
import threading
from typing import Any

import bottle

from . import __version__
from .auth import (
    Credentials,
    is_allowed_host,
    make_auth_plugin,
    parse_host_name,
    require_same_origin,
)
from .config import (
    BACKUP_SUFFIX,
    OLD_BACKUP_SUFFIX,
    apply_changes,
    apply_changes_without_duplicates,
    file_digest,
    parse_config,
    parse_hosts,
    parse_leases,
    promote_staged,
    read_lines,
    restore_newlines,
    stage_temp,
)

logger = logging.getLogger(__name__)

# Location of the templates/static files bundled with the package
PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
VIEW_DIR = os.path.join(PACKAGE_DIR, 'views')
STATIC_DIR = os.path.join(PACKAGE_DIR, 'static')

DEFAULT_HOSTS = '/etc/hosts'
DEFAULT_LEASES = '/var/lib/misc/dnsmasq.leases'
DEFAULT_CONFIG = '/etc/dnsmasq.more.conf'
DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 8080

# Upper limit (seconds) so a runaway reload/test command does not hang the UI
COMMAND_TIMEOUT = 30

# Upper limit (bytes) for the body of a save request. bottle's own limit for
# JSON is 100 KB, which a large config file exceeds in the text editor
MAX_BODY_SIZE = 16 * 1024 * 1024

# Placeholder replaced with the file path in the pre-save validation command
TEST_PATH_PLACEHOLDER = '{path}'


class Settings:
    """Holds the server's runtime settings."""

    def __init__(
        self,
        hosts_file: str | None = None,
        leases_file: str | None = None,
        config_file: str | None = None,
        reload_command: str | None = None,
        test_command: str | None = None,
        credentials: Credentials | None = None,
        read_only: bool = False,
        backup: bool = True,
        refresh_interval: int = 30,
        allowed_hosts: list[str] | None = None,
    ) -> None:
        """Initialize the settings.

        Args:
            hosts_file: Path to the hosts file (view only).
            leases_file: Path to the dnsmasq leases file (view only).
            config_file: Path to the dnsmasq config file to edit.
            reload_command: Shell command to run after saving.
            test_command: Validation command to run before saving. ``{path}``
                is replaced with the path of the target file.
            credentials: BASIC auth credentials. ``None`` means no auth.
            read_only: If true, the save API is disabled.
            backup: Whether to keep the previous content as ``<config>~`` when saving.
            refresh_interval: Auto-refresh interval of the lease list
                (seconds). 0 disables it.
            allowed_hosts: Host names the server may be reached under, besides
                ``localhost`` and IP addresses. Checked if there is no auth
                (against DNS rebinding) or if any name is given.
        """
        self.hosts_file = hosts_file
        self.leases_file = leases_file
        self.config_file = config_file
        self.reload_command = reload_command
        self.test_command = test_command
        self.credentials = credentials
        self.read_only = read_only
        self.backup = backup
        self.refresh_interval = refresh_interval
        self.allowed_hosts = [parse_host_name(name) for name in allowed_hosts or []]


def to_embedded_json(obj: Any) -> str:
    """Build a JSON string that can be safely embedded in an HTML ``<script>``.

    Escaping ``<`` and similar characters ensures that a ``</script>`` in the
    config or leases file cannot break out of the script block
    (hostnames reported by DHCP clients are untrusted input).

    Args:
        obj: Object to serialize as JSON.

    Returns:
        The escaped JSON string.
    """
    # ensure_ascii=True escapes non-ASCII characters as \uXXXX.
    # This prevents a 500 when a string containing invalid bytes read via
    # surrogateescape (lone surrogates) is UTF-8 encoded in the response.
    text = json.dumps(obj, ensure_ascii=True)
    return (
        text.replace('<', '\\u003c')
            .replace('>', '\\u003e')
            .replace('&', '\\u0026')
            # Escape raw U+2028/U+2029, which JS treats as line terminators
            .replace(' ', '\\u2028')
            .replace(' ', '\\u2029')
    )


def run_command(
    command: str, path: str | None = None
) -> dict[str, Any]:
    """Run the post-save reload command or the pre-save validation command.

    Args:
        command: Shell command to run (specified by the server admin at startup).
        path: File path that replaces the ``{path}`` placeholder. Pass the temp
            file path for the validation command and ``None`` for the reload.

    Returns:
        Result containing ``{'command', 'returncode', 'output'}``.
    """
    if path is not None:
        # Plain substitution only, so the admin can quote the path in the command
        command = command.replace(TEST_PATH_PLACEHOLDER, path)
    try:
        completed = subprocess.run(
            command,
            shell=True,  # Only runs the string the admin specified at startup
            capture_output=True,
            text=True,
            # The save already happened when the reload command runs, so its
            # output must not raise, whatever bytes it contains
            errors='replace',
            timeout=COMMAND_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        logger.error('Command timed out: %s', command)
        return {'command': command, 'returncode': None, 'output': 'timeout'}
    output = (completed.stdout + completed.stderr).strip()[:2000]
    if completed.returncode != 0:
        logger.error(
            'Command failed (code=%s): %s', completed.returncode, output
        )
    return {
        'command': command,
        'returncode': completed.returncode,
        'output': output,
    }


def create_app(settings: Settings) -> bottle.Bottle:
    """Create a bottle application from the settings.

    Uses a factory so the settings are enclosed without global variables
    (tests can instantiate it with multiple settings).

    Args:
        settings: The server's runtime settings.

    Returns:
        A bottle application with its routes registered.
    """
    app = bottle.Bottle()
    require_auth = make_auth_plugin(settings.credentials)
    # A save reads, modifies and replaces the file. With a multi-threaded server,
    # two at once could otherwise drop one of the changes
    save_lock = threading.Lock()

    def api_error(error: bottle.HTTPError) -> Any:
        """Return errors of the API as JSON, so the UI can show the message."""
        if not bottle.request.path.startswith('/api/'):
            return bottle.Bottle.default_error_handler(app, error)
        bottle.response.headers['Content-Type'] = 'application/json'
        return json.dumps({'error': str(error.body)})

    for code in (400, 403, 413, 500):
        app.error(code)(api_error)

    @app.hook('before_request')
    def check_host() -> None:
        """Refuse unknown host names, as used in a DNS rebinding attack."""
        # Browsers do not send the credentials to another domain name, so
        # authentication already prevents the attack
        if settings.credentials is not None and not settings.allowed_hosts:
            return
        host = bottle.request.get_header('Host')
        if not is_allowed_host(host, settings.allowed_hosts):
            logger.warning('Refused a request for the unknown host name %r', host)
            raise bottle.HTTPError(403, (
                'This host name is not allowed. If you trust it, start '
                'dnsmasq-webconf with --allowed-host NAME (without the port), '
                'or set up authentication with --auth.'
            ))

    @app.hook('before_request')
    def forbid_framing() -> None:
        """Keep other sites from showing the pages in a frame.

        They could lay an invisible one over their own page, so that a click
        there deletes or saves entries here (clickjacking).
        """
        bottle.response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        bottle.response.headers['Content-Security-Policy'] = "frame-ancestors 'self'"

    def read_json_body() -> Any:
        """Parse the JSON request body (``None`` if it is not JSON)."""
        content_type = (bottle.request.content_type or '').split(';')[0].strip()
        if content_type.lower() != 'application/json':
            return None
        body = bottle.request.body.read(MAX_BODY_SIZE + 1)
        if len(body) > MAX_BODY_SIZE:
            raise bottle.HTTPError(413, 'The request is too large')
        try:
            return json.loads(body)
        except ValueError:
            raise bottle.HTTPError(400, 'Invalid JSON')

    def write_config(lines: list[str]) -> dict[str, Any] | None:
        """Write the lines to the config file, validating them first if configured.

        Shared by the table editor and the text editor, so both go through the
        same ``--test-command`` / backup / atomic replace path.

        Args:
            lines: All lines of the new config file (each with its newline).

        Returns:
            ``None`` if the file was written, or the failed validation result
            (in which case the existing file is untouched).
        """
        assert settings.config_file
        tmp_path: str | None = None
        try:
            # If a validation command is set, first write to a temp file and
            # validate that path. The real file is not touched until it passes,
            # so no rollback is needed on failure.
            tmp_path = stage_temp(settings.config_file, lines)
            if settings.test_command:
                validation = run_command(settings.test_command, path=tmp_path)
                if validation['returncode'] != 0:
                    return validation
            promote_staged(settings.config_file, tmp_path, backup=settings.backup)
            tmp_path = None
        except OSError as exc:
            # Typically missing write permission; tell the user instead of a traceback
            logger.error('Could not write %s: %s', settings.config_file, exc)
            raise bottle.HTTPError(
                500, f'Could not write {settings.config_file}: {exc.strerror}',
            )
        finally:
            # Always clean up a temp file that was not promoted
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
        return None

    def read_config() -> tuple[str, list[str] | None]:
        """Read the config file, reporting why if it cannot be read.

        Returns:
            Its digest and lines (an empty string and ``None`` if it does not exist).
        """
        try:
            # Take the digest before reading, so a write in between shows up as a
            # conflict on save instead of being silently overwritten
            return file_digest(settings.config_file), read_lines(settings.config_file)
        except OSError as exc:
            logger.error('Could not read %s: %s', settings.config_file, exc)
            raise bottle.HTTPError(
                500, f'Could not read {settings.config_file}: {exc.strerror}',
            )

    @app.route('/')
    @require_auth
    def index() -> str:
        """Render the main page."""
        # Files that were specified but could not be read, to say why a table is
        # missing. The other tables are still shown
        unreadable: list[dict[str, str | None]] = []

        def read_file(label: str, path: str | None) -> list[str] | None:
            if not path:
                return None
            reason = None
            try:
                lines = read_lines(path)
                if lines is not None:
                    return lines
                # Tell a missing file from one in a directory without access
                os.stat(path)
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.warning('Could not read %s: %s', path, exc)
                reason = exc.strerror
            unreadable.append({'label': label, 'path': path, 'reason': reason})
            return None

        config_lines = read_file('config', settings.config_file)
        leases_lines = read_file('leases', settings.leases_file)
        hosts_lines = read_file('hosts', settings.hosts_file)

        hosts = parse_hosts(hosts_lines) if hosts_lines is not None else None
        leases = parse_leases(leases_lines) if leases_lines is not None else None
        config = parse_config(config_lines) if config_lines is not None else None

        context = dict(
            hosts_json=to_embedded_json(hosts),
            leases_json=to_embedded_json(leases),
            config_json=to_embedded_json(config),
            hosts_file=settings.hosts_file,
            leases_file=settings.leases_file,
            config_file=settings.config_file,
            # Pass explicit booleans for template branches, since the
            # string "null" would otherwise evaluate as true
            has_hosts=hosts is not None,
            has_leases=leases is not None,
            has_config=config is not None,
            unreadable_files=unreadable,
            # The text editor can also create a missing file, so it only needs a path
            has_text_editor=bool(settings.config_file),
            read_only=settings.read_only,
            refresh_interval=settings.refresh_interval,
            version=__version__,
            timestamp=datetime.datetime.now().strftime('%y/%m/%d-%H:%M:%S'),
        )
        return bottle.jinja2_template(
            'main.html.j2',
            template_lookup=[VIEW_DIR],
            # Enable Jinja2 autoescaping as defense in depth.
            # JSON variables get | safe, as to_embedded_json() already escaped them.
            template_settings={'autoescape': True},
            **context,
        )

    @app.route('/edit')
    @require_auth
    def edit() -> str:
        """Render the full-page text editor for the config file (#18)."""
        if not settings.config_file:
            raise bottle.HTTPError(404, 'No config file is specified')
        digest, lines = read_config()
        context = dict(
            # The text goes through JSON, not straight into the HTML, so that
            # bytes kept by surrogateescape do not break the UTF-8 response
            text_json=to_embedded_json(''.join(lines or [])),
            digest_json=to_embedded_json(digest),
            config_file=settings.config_file,
            exists=lines is not None,
            read_only=settings.read_only,
            version=__version__,
            timestamp=datetime.datetime.now().strftime('%y/%m/%d-%H:%M:%S'),
        )
        return bottle.jinja2_template(
            'edit.html.j2',
            template_lookup=[VIEW_DIR],
            template_settings={'autoescape': True},
            **context,
        )

    @app.route('/static/<path:path>')
    @require_auth
    def static(path: str) -> Any:
        """Serve the bundled static files."""
        # Use the path filter to also serve files under vendor/, not just the top level.
        # static_file() prevents access outside root.
        return bottle.static_file(path, root=STATIC_DIR)

    @app.route('/api/leases')
    @require_auth
    def leases_api() -> str:
        """Return the lease list as JSON (for periodic refresh by the UI)."""
        bottle.response.headers['Content-Type'] = 'application/json'
        bottle.response.headers['Cache-Control'] = 'no-store'
        bottle.response.headers['X-Content-Type-Options'] = 'nosniff'
        lines = read_lines(settings.leases_file)
        leases = parse_leases(lines) if lines is not None else []
        # Lease names are untrusted input, so escape "<" etc. in the JSON API too
        return to_embedded_json(leases)

    @app.route('/api/save', method='POST')
    @require_auth
    def save() -> str:
        """Apply the changed hosts to the config file."""
        # Browsers send BASIC auth automatically, so CSRF needs separate protection
        require_same_origin()
        bottle.response.headers['Content-Type'] = 'application/json'
        bottle.response.headers['Cache-Control'] = 'no-store'

        if settings.read_only:
            raise bottle.HTTPError(403, 'The server is running in read-only mode')
        if not settings.config_file:
            raise bottle.HTTPError(400, 'No config file is specified')

        data = read_json_body()
        if not isinstance(data, dict):
            raise bottle.HTTPError(400, 'A JSON request body is required')
        targets: list[Any] = []
        for key in ('hosts', 'ignored_hosts'):
            entries = data.get(key) or []
            if not isinstance(entries, list):
                raise bottle.HTTPError(400, f'"{key}" must be a list')
            targets.extend(entries)
        # Sent by the UI: the duplicate addresses the user was warned about and
        # chose to save. Without it, duplicates are not checked
        known_duplicates = data.get('known_duplicates')
        if known_duplicates is not None and not (
            isinstance(known_duplicates, list)
            and all(isinstance(addr, str) for addr in known_duplicates)
        ):
            raise bottle.HTTPError(400, '"known_duplicates" must be a list of strings')

        # The responses keep json.dumps' ASCII escaping: values from the file may
        # hold bytes kept by surrogateescape, which cannot be encoded as UTF-8
        with save_lock:
            current_lines = read_config()[1] or []
            if known_duplicates is None:
                lines, report = apply_changes(current_lines, targets)
            else:
                lines, report = apply_changes_without_duplicates(
                    current_lines, targets, known_duplicates)
            applied = sum(r['status'] in ('appended', 'updated') for r in report)
            # Don't touch the file if nothing changed
            if applied:
                validation = write_config(lines)
                if validation is not None:
                    # Abort the write if validation fails (existing file is untouched)
                    return json.dumps({
                        'status': 'REJECTED',
                        'applied': 0,
                        'report': report,
                        'validation': validation,
                    })

        result: dict[str, Any] = {
            'status': 'OK' if applied or not report else 'PARTIAL',
            'applied': applied,
            'report': report,
        }
        # Reload dnsmasq only if changes were actually written
        if settings.reload_command and applied:
            result['reload'] = run_command(settings.reload_command)
        return json.dumps(result)

    @app.route('/api/reload', method='POST')
    @require_auth
    def reload() -> str:
        """Run the reload command again, after it failed following a save."""
        require_same_origin()
        bottle.response.headers['Content-Type'] = 'application/json'
        bottle.response.headers['Cache-Control'] = 'no-store'

        if settings.read_only:
            raise bottle.HTTPError(403, 'The server is running in read-only mode')
        if not settings.reload_command:
            raise bottle.HTTPError(400, 'No reload command is specified')
        return json.dumps({'reload': run_command(settings.reload_command)})

    @app.route('/api/save-text', method='POST')
    @require_auth
    def save_text() -> str:
        """Replace the whole config file with the text editor's content."""
        require_same_origin()
        bottle.response.headers['Content-Type'] = 'application/json'
        bottle.response.headers['Cache-Control'] = 'no-store'

        if settings.read_only:
            raise bottle.HTTPError(403, 'The server is running in read-only mode')
        if not settings.config_file:
            raise bottle.HTTPError(400, 'No config file is specified')

        data = read_json_body()
        if not isinstance(data, dict) or not isinstance(data.get('text'), str):
            raise bottle.HTTPError(400, 'A JSON body with a "text" string is required')
        text: str = data['text']
        base_digest = str(data.get('digest') or '')
        force = data.get('force') is True

        with save_lock:
            # Optimistic locking: refuse if the file changed since the editor loaded
            # it, unless the user chose to overwrite anyway
            current_digest, lines = read_config()
            if current_digest != base_digest and not force:
                return json.dumps({'status': 'CONFLICT'})

            current_lines = lines or []
            text = restore_newlines(text, current_lines)
            # Don't touch the file (or reload) if the content is the same
            if text == ''.join(current_lines) and current_digest:
                return json.dumps(
                    {'status': 'OK', 'changed': False, 'digest': current_digest},
                )

            validation = write_config([text])
            if validation is not None:
                return json.dumps({'status': 'REJECTED', 'validation': validation})
            result: dict[str, Any] = {
                'status': 'OK',
                'changed': True,
                # The editor keeps this as its new base, so it can save again
                # without reloading the page
                'digest': file_digest(settings.config_file),
            }
        if settings.reload_command:
            result['reload'] = run_command(settings.reload_command)
        return json.dumps(result)

    return app


def resolve_auth(spec: str | None) -> Credentials | None:
    """Convert the CLI ``--auth`` value into credentials.

    Args:
        spec: A ``user:password`` string. Without ``:`` it is treated as a
            username only, and the password is prompted for on the terminal
            (to keep the password out of shell history and ``ps`` output).

    Returns:
        The parsed credentials, or ``None`` if ``spec`` is empty.

    Raises:
        ValueError: If the format is invalid or the input is empty.
    """
    if not spec:
        return None
    if ':' in spec:
        return Credentials.parse(spec)
    import getpass
    password = getpass.getpass(f'Password for BASIC auth ({spec}): ')
    if not password:
        raise ValueError('no password was entered')
    return Credentials(spec, password)


def host_name_argument(value: str) -> str:
    """Parse the value of ``--allowed-host`` for argparse."""
    try:
        return parse_host_name(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f'{value!r} is not a host name (expected e.g. dnsmasq.example.com)'
        )


def is_ip_address(host: str) -> bool:
    """Determine whether the listen address is an IP address, not a name."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def is_loopback(host: str) -> bool:
    """Determine whether the listen address is loopback only.

    Args:
        host: Listen address string.

    Returns:
        ``True`` for a loopback address; ``False`` if undeterminable (e.g. a hostname).
    """
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        # Treat "localhost" as loopback without resolving it
        return host == 'localhost'


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser.

    Returns:
        A configured :class:`argparse.ArgumentParser`.
    """
    parser = argparse.ArgumentParser(
        prog='dnsmasq-webconf',
        description='Lightweight web UI for editing dnsmasq static DHCP reservations',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            'Examples:\n'
            '  # Local access only (default)\n'
            '  dnsmasq-webconf --config /etc/dnsmasq.more.conf\n'
            '\n'
            '  # Expose it on the LAN (authentication is required)\n'
            '  dnsmasq-webconf --host 0.0.0.0 --auth admin:secret \\\n'
            '      --config /etc/dnsmasq.more.conf \\\n'
            '      --test-command \'dnsmasq --test -C "{path}"\' \\\n'
            '      --reload "systemctl restart dnsmasq"\n'
        ),
    )
    parser.add_argument(
        'port', nargs='?', type=int, default=DEFAULT_PORT,
        help=f'port to listen on (default: {DEFAULT_PORT})',
    )
    parser.add_argument(
        '--host', type=str, default=DEFAULT_HOST,
        help=f'address to listen on (default: {DEFAULT_HOST})',
    )
    parser.add_argument(
        '--hosts', '-H', type=str, default=DEFAULT_HOSTS,
        help=(
            f"path to the hosts file; '' hides the hosts table "
            f'(default: {DEFAULT_HOSTS})'
        ),
    )
    parser.add_argument(
        '--leases', '-L', type=str, default=DEFAULT_LEASES,
        help=f'path to the dnsmasq leases file (default: {DEFAULT_LEASES})',
    )
    parser.add_argument(
        '--config', '-C', type=str, default=DEFAULT_CONFIG,
        help=f'dnsmasq config file to edit (default: {DEFAULT_CONFIG})',
    )
    parser.add_argument(
        '--reload-command', '--reload', '-R', type=str, default=None,
        help=(
            'command to run after saving (e.g. "systemctl restart dnsmasq"; '
            'dnsmasq does not re-read its config file on "reload")'
        ),
    )
    parser.add_argument(
        '--test-command', '-T', type=str, default=None,
        help=(
            'validation command to run before saving; {path} is replaced with the '
            'path of the file to check (e.g. \'dnsmasq --test -C "{path}"\'). '
            'Nothing is written unless it succeeds'
        ),
    )
    parser.add_argument(
        '--refresh-interval', type=int, default=30, metavar='SECONDS',
        help=(
            'auto-refresh interval of the lease table in seconds; '
            '0 disables it (default: 30)'
        ),
    )
    parser.add_argument(
        '--auth', '-A', type=str, default=None, metavar='USER:PASSWORD',
        help='enable BASIC authentication (can also be set via DNSMASQ_WEBCONF_AUTH)',
    )
    parser.add_argument(
        '--allow-no-auth', action='store_true',
        help=(
            'explicitly allow serving on a non-loopback address '
            'without authentication (not recommended)'
        ),
    )
    parser.add_argument(
        '--allowed-host', action='append', default=[], metavar='NAME',
        type=host_name_argument, dest='allowed_hosts',
        help=(
            'host name under which the server may be opened without '
            'authentication, besides localhost and IP addresses (e.g. the name '
            'of a reverse proxy). Can be repeated. With --auth, any name is '
            'accepted unless this is given'
        ),
    )
    parser.add_argument(
        '--read-only', action='store_true',
        help='start in view-only mode with the save API disabled',
    )
    parser.add_argument(
        '--no-backup', action='store_true',
        help='do not keep the previous content as CONFIG~ when saving',
    )
    parser.add_argument(
        '--debug', action='store_true',
        help=(
            'run in debug mode (verbose logs and auto-reload; '
            'do not use on exposed servers)'
        ),
    )
    parser.add_argument(
        '--version', action='version', version=f'%(prog)s {__version__}',
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Command-line arguments. ``None`` means ``sys.argv[1:]``.

    Returns:
        Exit code (0 on success).
    """
    args = build_parser().parse_args(argv)

    logging.basicConfig(
        format='[%(levelname)s] %(asctime)s %(message)s',
        level=logging.DEBUG if args.debug else logging.INFO,
    )

    # For credentials, the environment variable does not override the command line
    # (using the environment variable is recommended, so they are hidden from ps)
    try:
        credentials = resolve_auth(
            args.auth or os.environ.get('DNSMASQ_WEBCONF_AUTH')
        )
    except ValueError as exc:
        logger.error('Invalid --auth value: %s', exc)
        return 2

    # Exposing without auth would let anyone rewrite the DHCP reservations
    if credentials is None and not is_loopback(args.host) and not args.read_only:
        if not args.allow_no_auth:
            logger.error(
                'Refusing to serve on %s without authentication. '
                'Set --auth USER:PASSWORD, '
                'or add --allow-no-auth if this is intentional.',
                args.host,
            )
            return 2
        logger.warning(
            'Serving on %s without authentication. '
            'Anyone on the network can rewrite the dnsmasq config.',
            args.host,
        )

    allowed_hosts: list[str] = args.allowed_hosts
    if credentials is None and args.host and not is_ip_address(args.host):
        # A name given to listen on is one the server is meant to be opened under.
        # With auth it must not be added, since that would turn the check on
        allowed_hosts = [*allowed_hosts, args.host]

    if args.test_command and TEST_PATH_PLACEHOLDER not in args.test_command:
        logger.warning(
            '--test-command does not contain %s, so it does not check the file '
            'about to be saved', TEST_PATH_PLACEHOLDER,
        )

    # A backup left by 0.6.0 or earlier. It is only pointed out, not removed, since
    # nothing tells it apart from a copy that the user made. Debian loads
    # /etc/dnsmasq.d as a whole, for example
    old_backup = args.config + OLD_BACKUP_SUFFIX
    in_conf_dir = os.path.dirname(os.path.abspath(args.config)).endswith('.d')
    if args.config and in_conf_dir and os.path.isfile(old_backup):
        logger.warning(
            'If dnsmasq loads the whole directory of %s (conf-dir), it also reads %s '
            'and may not start because of duplicate addresses. Backups are now named '
            '%s, which dnsmasq skips. Delete or move the old one if you do not need it.',
            args.config, old_backup, args.config + BACKUP_SUFFIX,
        )

    settings = Settings(
        hosts_file=args.hosts,
        leases_file=args.leases,
        config_file=args.config,
        reload_command=args.reload_command,
        test_command=args.test_command,
        credentials=credentials,
        read_only=args.read_only,
        backup=not args.no_backup,
        refresh_interval=args.refresh_interval,
        allowed_hosts=allowed_hosts,
    )

    # Show which files can actually be read at startup (to catch misconfiguration early)
    for label, path in (
        ('config', args.config), ('leases', args.leases), ('hosts', args.hosts),
    ):
        if not path:
            # An empty path (e.g. --hosts '') hides that table on purpose
            state = 'disabled'
        else:
            state = 'OK' if os.path.isfile(path) else 'not found'
        logger.info('%-7s %s (%s)', label, path, state)
    logger.info('Authentication: %s', 'enabled' if credentials else 'disabled')
    if args.allowed_hosts:
        logger.info('Allowed host names: %s', ', '.join(args.allowed_hosts))
    if args.read_only:
        logger.info('Starting in read-only mode')

    app = create_app(settings)

    # Use multithreaded waitress only if that dependency is installed.
    # wsgiref (the default) is single-threaded, so other requests wait while
    # the reload command runs. With --debug, keep the default server because
    # the reloader cannot be used together with waitress.
    server = 'wsgiref'
    if not args.debug:
        try:
            import waitress  # noqa: F401
            server = 'waitress'
            logger.info('HTTP server: waitress (multi-threaded)')
        except ImportError:
            logger.info('HTTP server: wsgiref (install waitress for multi-threading)')
    bottle.run(
        app=app,
        host=args.host,
        port=args.port,
        server=server,
        quiet=not args.debug,
        debug=args.debug,
        reloader=args.debug,
    )
    return 0


if __name__ == '__main__':
    sys.exit(main())
