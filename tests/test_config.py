#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for parsing and writing config files."""

from __future__ import annotations

import errno
import os
import resource

import pytest

from dnsmasq_webconf import config as config_module
from dnsmasq_webconf.config import (
    apply_changes,
    file_digest,
    host_to_line,
    parse_config,
    parse_hosts,
    parse_leases,
    read_lines,
    restore_newlines,
    write_lines_atomic,
)

SAMPLE_CONFIG = [
    '# 手書きのコメント行 (触ってはならない)\n',
    'dhcp-range=192.168.1.100,192.168.1.200,12h\n',
    'dhcp-host=aa:bb:cc:dd:ee:01, printer, 192.168.1.10, infinite # office printer\n',
    'dhcp-host=aa:bb:cc:dd:ee:02, nas, 192.168.1.11\n',
    '#dhcp-host=aa:bb:cc:dd:ee:03, oldbox, 192.168.1.12\n',
    'dhcp-host=aa:bb:cc:dd:ee:04, ignore # blocked device\n',
]


class TestParseHosts:
    """Check the behavior of ``parse_hosts``."""

    def test_parses_addresses_and_names(self) -> None:
        hosts = parse_hosts(['127.0.0.1\tlocalhost\n', '192.168.1.10 printer p1\n'])
        assert len(hosts) == 2
        assert hosts[0] == {'num': 1, 'addr': '127.0.0.1', 'names': ['localhost']}
        assert hosts[1]['names'] == ['printer', 'p1']

    def test_skips_comments_and_blank_lines(self) -> None:
        hosts = parse_hosts(['\n', '# comment\n', '192.168.1.1 gw\n'])
        assert len(hosts) == 1

    def test_stops_at_inline_comment(self) -> None:
        hosts = parse_hosts(['192.168.1.1 gw # router\n'])
        assert hosts[0]['names'] == ['gw']

    def test_ignores_address_without_name(self) -> None:
        assert parse_hosts(['192.168.1.1\n']) == []


class TestParseLeases:
    """Check the behavior of ``parse_leases``."""

    def test_parses_lease_line(self) -> None:
        leases = parse_leases(
            ['1700000000 aa:bb:cc:dd:ee:05 192.168.1.50 laptop 01:aa:bb\n']
        )
        assert len(leases) == 1
        assert leases[0]['mac'] == 'aa:bb:cc:dd:ee:05'
        assert leases[0]['addr'] == '192.168.1.50'
        assert leases[0]['name'] == 'laptop'
        assert leases[0]['timestamp']

    def test_skips_short_lines(self) -> None:
        assert parse_leases(['1700000000 aa:bb:cc\n']) == []

    def test_tolerates_broken_epoch(self) -> None:
        """A broken epoch does not raise, so it does not bring down the whole UI."""
        leases = parse_leases(['not-a-number aa:bb:cc:dd:ee:05 1.2.3.4 x id\n'])
        assert leases[0]['timestamp'] == ''


class TestParseConfig:
    """Check the behavior of ``parse_config``."""

    def test_splits_hosts_and_ignored(self) -> None:
        config = parse_config(SAMPLE_CONFIG)
        assert len(config['hosts']) == 3
        assert len(config['ignored_hosts']) == 1
        assert config['num_lines'] == len(SAMPLE_CONFIG)

    def test_extracts_fields(self) -> None:
        host = parse_config(SAMPLE_CONFIG)['hosts'][0]
        assert host['mac'] == ['aa:bb:cc:dd:ee:01']
        assert host['name'] == 'printer'
        assert host['addr'] == '192.168.1.10'
        assert host['lease'] == 'infinite'
        assert host['comment'] == 'office printer'
        assert host['valid'] is True
        assert host['line_num'] == 3

    def test_commented_entry_is_invalid(self) -> None:
        host = parse_config(SAMPLE_CONFIG)['hosts'][2]
        assert host['name'] == 'oldbox'
        assert host['valid'] is False

    def test_ignores_non_dhcp_host_lines(self) -> None:
        """Lines such as ``dhcp-range`` are not included in the parse results."""
        config = parse_config(SAMPLE_CONFIG)
        all_lines = [h['line'] for h in config['hosts'] + config['ignored_hosts']]
        assert not any('dhcp-range' in line for line in all_lines)

    def test_spaces_around_the_equals_sign(self) -> None:
        """dnsmasq accepts them, so the entry must not be missing in the table."""
        host = parse_config(['dhcp-host = aa:bb:cc:dd:ee:01, nas\n'])['hosts'][0]
        assert (host['mac'], host['name']) == (['aa:bb:cc:dd:ee:01'], 'nas')

    def test_empty_file_reports_zero_lines(self) -> None:
        """num_lines is present even for an empty file (an old implementation bug)."""
        config = parse_config([])
        assert config == {'hosts': [], 'ignored_hosts': [], 'num_lines': 0}


class TestHostToLine:
    """Check the output of ``host_to_line``."""

    def test_round_trip_preserves_fields(self) -> None:
        """Key fields survive parse -> write -> re-parse."""
        original = parse_config(SAMPLE_CONFIG)['hosts'][0]
        reparsed = parse_config([host_to_line(original) + '\n'])['hosts'][0]
        for key in ('mac', 'name', 'addr', 'lease', 'comment', 'valid'):
            assert reparsed[key] == original[key], key

    def test_invalid_host_is_commented_out(self) -> None:
        line = host_to_line({'valid': False, 'name': 'x', 'mac': ['aa:bb:cc:dd:ee:01']})
        assert line.startswith('#dhcp-host=')

    def test_deleted_host_is_double_commented(self) -> None:
        """Deleted lines become ``##`` and are not picked up on reload."""
        line = host_to_line({'delete': True, 'name': 'x', 'mac': ['aa:bb:cc:dd:ee:01']})
        assert line.startswith('##dhcp-host=')
        assert parse_config([line + '\n'])['hosts'] == []

    def test_id_field_precedes_mac(self) -> None:
        """dnsmasq requires ``id:`` to be emitted before the MAC."""
        line = host_to_line({'extra': ['id:foo'], 'mac': ['aa:bb:cc:dd:ee:01']})
        assert line.index('id:foo') < line.index('aa:bb:cc:dd:ee:01')

    def test_ignore_flag_is_emitted(self) -> None:
        line = host_to_line({'ignore': True, 'mac': ['aa:bb:cc:dd:ee:04']})
        assert line.endswith('ignore')
        assert parse_config([line + '\n'])['ignored_hosts']


class TestApplyChanges:
    """Check non-destructive editing and optimistic locking in ``apply_changes``."""

    def test_unchanged_hosts_are_skipped(self) -> None:
        config = parse_config(SAMPLE_CONFIG)
        lines, report = apply_changes(SAMPLE_CONFIG, config['hosts'])
        assert report == []
        assert lines == SAMPLE_CONFIG

    def test_update_rewrites_only_target_line(self) -> None:
        """Non-target lines (handwritten comments, dhcp-range) never change."""
        config = parse_config(SAMPLE_CONFIG)
        host = config['hosts'][0]
        host['addr'] = '192.168.1.99'
        host['changed'] = True
        lines, report = apply_changes(SAMPLE_CONFIG, [host])
        assert report[0]['status'] == 'updated'
        assert '192.168.1.99' in lines[2]
        # All lines other than the target must be preserved
        for i in (0, 1, 3, 4, 5):
            assert lines[i] == SAMPLE_CONFIG[i]

    def test_append_adds_line_at_end(self) -> None:
        new_host = {
            'changed': True, 'appended': True, 'valid': True,
            'name': 'newbox', 'addr': '192.168.1.77',
            'mac': ['aa:bb:cc:dd:ee:07'], 'extra': [],
        }
        lines, report = apply_changes(SAMPLE_CONFIG, [new_host])
        assert report[0]['status'] == 'appended'
        assert len(lines) == len(SAMPLE_CONFIG) + 1
        assert 'newbox' in lines[-1]

    def test_conflict_is_reported_not_silently_dropped(self) -> None:
        """If the file changed externally, report a conflict instead of overwriting."""
        config = parse_config(SAMPLE_CONFIG)
        host = config['hosts'][0]
        host['changed'] = True
        modified = list(SAMPLE_CONFIG)
        modified[2] = 'dhcp-host=aa:bb:cc:dd:ee:01, printer, 192.168.1.55\n'
        lines, report = apply_changes(modified, [host])
        assert report[0]['status'] == 'conflict'
        # On conflict the original line is preserved
        assert lines[2] == modified[2]

    @pytest.mark.parametrize('appended', [False, True])
    def test_moved_entries_are_written_all_or_not_at_all(self, appended: bool) -> None:
        """A conflict on one line must not let the other entry be overwritten."""
        original = ['dhcp-host=one\n', 'dhcp-host=two\n']
        first, second = parse_config(original)['hosts']
        first.update(line_num=2, line=original[1], changed=True, moved=True)
        second.update(line_num=1, line=original[0], changed=True, moved=True)
        if appended:
            # "one" was moved below an entry that is not saved yet
            first.update(appended=True)
        on_disk = ['dhcp-host=one # edited by hand\n', original[1]]
        lines, report = apply_changes(on_disk, [first, second])
        assert lines == on_disk
        assert [r['status'] for r in report] == ['conflict', 'conflict']

    def test_out_of_range_line_num_is_reported(self) -> None:
        host = {'changed': True, 'line_num': 999, 'line': 'x', 'name': 'y'}
        _, report = apply_changes(SAMPLE_CONFIG, [host])
        assert report[0]['status'] == 'out_of_range'

    def test_missing_line_num_is_reported(self) -> None:
        host = {'changed': True, 'name': 'y'}
        _, report = apply_changes(SAMPLE_CONFIG, [host])
        assert report[0]['status'] == 'invalid'


class TestFileIO:
    """Check the robustness of file I/O."""

    def test_read_lines_returns_none_for_missing(self, tmp_path) -> None:
        assert read_lines(str(tmp_path / 'nope.conf')) is None
        assert read_lines(None) is None

    def test_file_digest_tracks_content(self, tmp_path) -> None:
        target = tmp_path / 'dnsmasq.conf'
        assert file_digest(str(target)) == ''
        assert file_digest(None) == ''
        target.write_bytes(b'a\n')
        first = file_digest(str(target))
        assert len(first) == 64
        target.write_bytes(b'b\n')
        assert file_digest(str(target)) != first

    def test_write_is_atomic_and_leaves_no_temp_file(self, tmp_path) -> None:
        target = tmp_path / 'dnsmasq.conf'
        target.write_text('old\n', encoding='utf-8')
        write_lines_atomic(str(target), ['new\n'], backup=False)
        assert target.read_text(encoding='utf-8') == 'new\n'
        # No temp file must be left behind
        assert [p.name for p in tmp_path.iterdir()] == ['dnsmasq.conf']

    def test_backup_keeps_previous_content(self, tmp_path) -> None:
        target = tmp_path / 'dnsmasq.conf'
        target.write_text('old\n', encoding='utf-8')
        write_lines_atomic(str(target), ['new\n'], backup=True)
        assert (tmp_path / 'dnsmasq.conf.bak').read_text(encoding='utf-8') == 'old\n'

    def test_read_tolerates_invalid_utf8(self, tmp_path) -> None:
        """Reading continues even if invalid bytes are mixed in."""
        target = tmp_path / 'dnsmasq.conf'
        target.write_bytes(b'dhcp-host=aa:bb:cc:dd:ee:01, \xff\xfe, 1.2.3.4\n')
        lines = read_lines(str(target))
        assert lines is not None and len(lines) == 1

    def test_save_preserves_invalid_bytes_in_untouched_lines(
        self, tmp_path
    ) -> None:
        """Saving a file with invalid bytes leaves bytes in untouched lines intact.

        The old implementation read with errors='replace', so editing even one line
        corrupted data: every line was written back with U+FFFD replacements.
        """
        target = tmp_path / 'dnsmasq.conf'
        target.write_bytes(
            b'dhcp-host=aa:bb:cc:dd:ee:01, valid, 1.2.3.4\n'
            b'dhcp-host=aa:bb:cc:dd:ee:02, \xff\xfe, 1.2.3.5\n'
        )
        lines = read_lines(str(target))
        lines[0] = 'dhcp-host=aa:bb:cc:dd:ee:01, edited, 1.2.3.9\n'
        write_lines_atomic(str(target), lines, backup=False)
        after = target.read_bytes()
        # The invalid bytes in the unedited 2nd line remain as they were
        assert b'dhcp-host=aa:bb:cc:dd:ee:02, \xff\xfe, 1.2.3.5\n' in after

    def test_save_preserves_file_mode(self, tmp_path) -> None:
        """mkstemp creates 0600 files, so explicitly carry over the existing mode."""
        target = tmp_path / 'dnsmasq.conf'
        target.write_text('old\n', encoding='utf-8')
        os.chmod(target, 0o644)
        write_lines_atomic(str(target), ['new\n'], backup=False)
        assert os.stat(target).st_mode & 0o777 == 0o644

    def test_falls_back_to_overwrite_when_rename_is_busy(
        self, tmp_path, monkeypatch
    ) -> None:
        """A bind-mounted file cannot be renamed over (EBUSY), so save by overwriting.

        With Docker ``-v /path/dnsmasq.conf:/etc/dnsmasq.conf``, saving always
        failed (Issue #14).
        """
        target = tmp_path / 'dnsmasq.conf'
        target.write_text('old\n', encoding='utf-8')
        inode = os.stat(target).st_ino

        def busy_replace(src: str, dst: str) -> None:
            raise OSError(errno.EBUSY, 'Device or resource busy', src, None, dst)

        monkeypatch.setattr(config_module.os, 'replace', busy_replace)
        write_lines_atomic(str(target), ['new\n'], backup=True)
        assert target.read_text(encoding='utf-8') == 'new\n'
        # Overwritten rather than replaced, so the inode does not change
        assert os.stat(target).st_ino == inode
        assert (tmp_path / 'dnsmasq.conf.bak').read_text(encoding='utf-8') == 'old\n'
        # No temp file must be left behind
        assert sorted(p.name for p in tmp_path.iterdir()) == [
            'dnsmasq.conf', 'dnsmasq.conf.bak',
        ]

    def test_failed_overwrite_restores_the_content(self, tmp_path) -> None:
        """Running out of space while overwriting in place does not truncate the file."""
        target = tmp_path / 'conf'
        staged = tmp_path / 'staged'
        target.write_text('old\n' * 100, encoding='utf-8')
        staged.write_text('new\n' * 1000, encoding='utf-8')
        # A file size limit makes the write fail halfway, like a full disk
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (1000, hard))
        try:
            with pytest.raises(OSError):
                config_module._overwrite_in_place(str(staged), str(target))
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        assert target.read_text(encoding='utf-8') == 'old\n' * 100

    def test_failed_staging_leaves_no_temp_file(self, tmp_path) -> None:
        """A temp file that could not be written completely is removed."""
        target = tmp_path / 'conf'
        target.write_text('old\n', encoding='utf-8')
        # A lone surrogate that does not stand for an invalid byte cannot be written
        with pytest.raises(UnicodeEncodeError):
            write_lines_atomic(str(target), ['\ud800\n'])
        assert [p.name for p in tmp_path.iterdir()] == ['conf']

    def test_other_rename_errors_are_not_swallowed(
        self, tmp_path, monkeypatch
    ) -> None:
        """Non-fallback errors are raised as is and the existing file is left alone."""
        target = tmp_path / 'dnsmasq.conf'
        target.write_text('old\n', encoding='utf-8')

        def failing_replace(src: str, dst: str) -> None:
            raise OSError(errno.ENOSPC, 'No space left on device')

        monkeypatch.setattr(config_module.os, 'replace', failing_replace)
        with pytest.raises(OSError):
            write_lines_atomic(str(target), ['new\n'], backup=False)
        assert target.read_text(encoding='utf-8') == 'old\n'
        assert [p.name for p in tmp_path.iterdir()] == ['dnsmasq.conf']

    @pytest.mark.skipif(
        hasattr(os, 'geteuid') and os.geteuid() == 0,
        reason='root can write regardless of directory permissions',
    )
    def test_saves_writable_file_in_read_only_directory(self, tmp_path) -> None:
        """Saving works when the file is writable but its directory is not.

        This matches bind-mounting a single file in Docker and running with ``--user``
        (as in the README). Neither a temp file nor .bak can be created, yet the save
        must succeed.
        """
        directory = tmp_path / 'etc'
        directory.mkdir()
        target = directory / 'dnsmasq.conf'
        target.write_text('old\n', encoding='utf-8')
        os.chmod(target, 0o644)
        os.chmod(directory, 0o555)
        try:
            write_lines_atomic(str(target), ['new\n'], backup=True)
            assert target.read_text(encoding='utf-8') == 'new\n'
            assert os.stat(target).st_mode & 0o777 == 0o644
            assert [p.name for p in directory.iterdir()] == ['dnsmasq.conf']
        finally:
            # Restore permissions so tmp_path can be cleaned up
            os.chmod(directory, 0o755)

    def test_backup_preserves_content_bytes(self, tmp_path) -> None:
        """The backup is a byte-exact copy, invalid bytes included."""
        target = tmp_path / 'dnsmasq.conf'
        raw = b'dhcp-host=aa:bb:cc:dd:ee:02, \xff\xfe, 1.2.3.5\n'
        target.write_bytes(raw)
        write_lines_atomic(str(target), ['new\n'], backup=True)
        assert (tmp_path / 'dnsmasq.conf.bak').read_bytes() == raw


class TestNoDataLoss:
    """Saving must not damage lines, fields or files that the user did not change."""

    def test_append_after_missing_final_newline(self) -> None:
        """A last line without a newline does not run into the appended entry."""
        host = {'changed': True, 'appended': True, 'mac': ['aa:bb:cc:dd:ee:01']}
        lines, _ = apply_changes(['port=53'], [host])
        assert lines == ['port=53\n', 'dhcp-host=aa:bb:cc:dd:ee:01\n']

    def test_append_then_update_line_without_newline(self) -> None:
        """Completing the last line for an append is not mistaken for a conflict."""
        line = 'dhcp-host=aa:bb:cc:dd:ee:02, nas'
        new = {'changed': True, 'appended': True, 'mac': ['aa:bb:cc:dd:ee:01']}
        old = {'changed': True, 'line_num': 1, 'line': line, 'mac': ['aa:bb:cc:dd:ee:02'],
               'name': 'nas2'}
        lines, report = apply_changes([line], [new, old])
        assert [r['status'] for r in report] == ['appended', 'updated']
        assert lines == [
            'dhcp-host=aa:bb:cc:dd:ee:02, nas2\n', 'dhcp-host=aa:bb:cc:dd:ee:01\n',
        ]

    def test_crlf_is_kept(self, tmp_path) -> None:
        """Changing one line of a CRLF file leaves every line ending as it was."""
        target = tmp_path / 'dnsmasq.conf'
        target.write_bytes(b'port=53\r\ndhcp-host=aa:bb:cc:dd:ee:01, nas\r\n')
        lines = read_lines(str(target))
        assert lines is not None
        host = parse_config(lines)['hosts'][0]
        host.update(changed=True, name='nas2')
        lines, _ = apply_changes(lines, [host])
        write_lines_atomic(str(target), lines)
        assert target.read_bytes() == (
            b'port=53\r\ndhcp-host=aa:bb:cc:dd:ee:01, nas2\r\n')

    @pytest.mark.parametrize('current, expected', [
        (['a\r\n', 'b\r\n'], 'x\r\ny\r\n'),
        (['a\r\n', 'b'], 'x\r\ny\r\n'),
        (['a\n', 'b\r\n'], 'x\ny\n'),
        (['a\n'], 'x\ny\n'),
        ([], 'x\ny\n'),
    ])
    def test_restore_newlines(self, current: list, expected: str) -> None:
        """CRLF is restored only if the whole file uses it."""
        assert restore_newlines('x\ny\n', current) == expected

    def test_symlink_is_kept(self, tmp_path) -> None:
        """Saving through a symlink replaces the file it points to, not the link."""
        target = tmp_path / 'real.conf'
        target.write_text('old\n', encoding='utf-8')
        link = tmp_path / 'dnsmasq.conf'
        link.symlink_to(target)
        write_lines_atomic(str(link), ['new\n'])
        assert link.is_symlink()
        assert target.read_text(encoding='utf-8') == 'new\n'

    @pytest.mark.skipif(
        not set(os.getgroups()) - {os.getgid()}, reason='needs a second group')
    @pytest.mark.parametrize('group_can_be_kept', [True, False])
    def test_file_of_another_user_keeps_its_group(
        self, tmp_path, monkeypatch, group_can_be_kept: bool,
    ) -> None:
        """Without root, the file must not become the current user's own."""
        target = tmp_path / 'dnsmasq.conf'
        target.write_text('old\n', encoding='utf-8')
        group = (set(os.getgroups()) - {os.getgid()}).pop()
        os.chown(target, -1, group)
        inode = target.stat().st_ino
        real_chown = os.chown

        def chown(path, uid, gid):
            # What a normal user gets for the file of someone else
            if uid != -1 or not group_can_be_kept:
                raise PermissionError(errno.EPERM, 'Operation not permitted')
            real_chown(path, uid, gid)

        monkeypatch.setattr(config_module.os, 'chown', chown)
        write_lines_atomic(str(target), ['new\n'])
        assert target.read_text(encoding='utf-8') == 'new\n'
        assert target.stat().st_gid == group
        # Written in place only where replacing the file would change it
        assert (target.stat().st_ino == inode) is not group_can_be_kept
        assert sorted(p.name for p in tmp_path.iterdir()) == [
            'dnsmasq.conf', 'dnsmasq.conf.bak']

    def test_read_only_filesystem_directory(self, tmp_path, monkeypatch) -> None:
        """Saving works under systemd's ProtectSystem=full (EROFS for the directory)."""
        target = tmp_path / 'dnsmasq.conf'
        target.write_text('old\n', encoding='utf-8')
        other = tmp_path / 'tmp'
        other.mkdir()
        real_mkstemp = config_module.tempfile.mkstemp

        def read_only(*args, **kwargs):
            raise OSError(errno.EROFS, 'Read-only file system')

        def mkstemp(dir=None, prefix=None):
            return read_only() if dir else real_mkstemp(dir=str(other), prefix=prefix)

        monkeypatch.setattr(config_module.tempfile, 'mkstemp', mkstemp)
        monkeypatch.setattr(config_module.shutil, 'copy2', read_only)
        monkeypatch.setattr(config_module.os, 'replace', read_only)
        write_lines_atomic(str(target), ['new\n'])
        assert target.read_text(encoding='utf-8') == 'new\n'
        assert list(other.iterdir()) == []

    @pytest.mark.parametrize('value, expected', [
        ('aa:bb:cc:dd:ee:01,3dprinter,192.168.1.5,12h',
         {'name': '3dprinter', 'addr': '192.168.1.5', 'lease': '12h', 'extra': []}),
        ('aa:bb:cc:dd:ee:01,nas.lan,45', {'name': 'nas.lan', 'lease': '45', 'extra': []}),
        # Fields beyond the ones the table has a column for are kept as extra fields
        ('aa:bb:cc:dd:ee:01,a,b,1h,2h', {'name': 'a', 'lease': '1h', 'extra': ['b', '2h']}),
        # Six colon-separated parts, but not a MAC address
        ('id:01:02:03:04:05,aa:bb:cc:dd:ee:01,[2001:db8::1:2:3]',
         {'mac': ['aa:bb:cc:dd:ee:01'],
          'extra': ['id:01:02:03:04:05', '[2001:db8::1:2:3]']}),
        ('aa:bb:cc:dd:ee:01,,a', {'name': 'a', 'extra': []}),
    ])
    def test_fields_survive_a_round_trip(self, value: str, expected: dict) -> None:
        """Every field is recognized or kept, so rewriting the line loses nothing."""
        host = parse_config([f'dhcp-host={value}\n'])['hosts'][0]
        for key, item in expected.items():
            assert host[key] == item
        written = host_to_line(host)[len('dhcp-host='):].split(', ')
        assert sorted(written) == sorted(f for f in value.split(',') if f)

    @pytest.mark.parametrize('value, extra, comment', [
        ('id:foo#1,192.168.1.5', ['id:foo#1'], None),
        ('id:foo#1,192.168.1.5\t#note', ['id:foo#1'], 'note'),
        ('id:"a,b #c",192.168.1.5 # say "hi" # twice', ['id:"a,b #c"'], 'say "hi" # twice'),
    ])
    def test_hash_and_quotes_as_read_by_dnsmasq(
        self, value: str, extra: list, comment: str | None,
    ) -> None:
        """Only a "#" after whitespace and outside quotes starts a comment."""
        host = parse_config([f'dhcp-host={value}\n'])['hosts'][0]
        assert (host['addr'], host['extra']) == ('192.168.1.5', extra)
        assert host.get('comment') == comment
        assert extra[0] in host_to_line(host)

    def test_cleared_boxes_leave_no_empty_fields(self) -> None:
        """Clearing a text box does not write ", ," into the line."""
        line = host_to_line({'mac': [''], 'name': 'a', 'extra': ['', ' '], 'lease': '1h'})
        assert line == 'dhcp-host=a, 1h'

    @pytest.mark.parametrize('fields', [
        {'comment': 'x\ndhcp-script=/tmp/evil'}, {'mac': ['a\rb']},
        {'mac': 'not a list'}, {'name': 5},
        # dnsmasq would take the end of a long comment for another directive
        {'name': 'nas', 'comment': 'あ' * 400},
    ])
    def test_unwritable_entry_is_refused(self, fields: dict) -> None:
        """An entry that would not end up as one line is reported, not written."""
        lines, report = apply_changes(
            ['port=53\n'], [{'changed': True, 'appended': True, **fields}])
        assert lines == ['port=53\n']
        assert [r['status'] for r in report] == ['invalid']

    def test_infinite_lease(self) -> None:
        """An expiry of 0 means the lease never expires, not 1970."""
        lease = parse_leases(['0 aa:bb:cc:dd:ee:01 192.168.1.5 nas *\n'])[0]
        assert lease['timestamp'] == 'never'
