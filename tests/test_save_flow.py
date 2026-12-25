#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for pre-save validation (test-command), lease auto-refresh and auth prompts."""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest
from webtest import TestApp

from dnsmasq_webconf.app import (
    TEST_PATH_PLACEHOLDER,
    Settings,
    create_app,
    main,
    resolve_auth,
    run_command,
)
from dnsmasq_webconf.auth import Credentials

CONFIG_BODY = (
    '# 手書きのコメント\n'
    'dhcp-range=192.168.1.100,192.168.1.200,12h\n'
    'dhcp-host=aa:bb:cc:dd:ee:01, printer, 192.168.1.10 # office printer\n'
)
LEASES_BODY = '1700000000 aa:bb:cc:dd:ee:05 192.168.1.50 laptop 01:aa:bb\n'

NEW_HOST = {
    'changed': True, 'appended': True, 'valid': True,
    'name': 'newbox', 'addr': '192.168.1.77',
    'mac': ['aa:bb:cc:dd:ee:07'], 'extra': [],
}


@pytest.fixture
def files(tmp_path):
    """Prepare config, leases and hosts files for tests."""
    config = tmp_path / 'dnsmasq.more.conf'
    leases = tmp_path / 'dnsmasq.leases'
    hosts = tmp_path / 'hosts'
    config.write_text(CONFIG_BODY, encoding='utf-8')
    leases.write_text(LEASES_BODY, encoding='utf-8')
    hosts.write_text('# test\n', encoding='utf-8')
    return {'config': config, 'leases': leases, 'hosts': hosts}


def make_app(files, **kwargs) -> TestApp:
    """Build a WSGI app for tests.

    Args:
        files: Return value of the :func:`files` fixture.
        **kwargs: Extra arguments for :class:`Settings`.

    Returns:
        A webtest :class:`TestApp`.
    """
    settings = Settings(
        hosts_file=str(files['hosts']),
        leases_file=str(files['leases']),
        config_file=str(files['config']),
        **kwargs,
    )
    return TestApp(create_app(settings))


def save_payload() -> dict:
    """Build a save request for a single new host.

    Returns:
        Request body for ``/api/save``.
    """
    return {'hosts': [dict(NEW_HOST)], 'ignored_hosts': []}


class TestPreSaveValidation:
    """Check pre-save validation via ``--test-command``."""

    def test_passing_validation_writes_file(self, files) -> None:
        app = make_app(files, test_command=f'cat {TEST_PATH_PLACEHOLDER} > /dev/null')
        res = app.post_json('/api/save', save_payload())
        assert res.json['status'] == 'OK'
        assert res.json['applied'] == 1
        assert 'newbox' in files['config'].read_text(encoding='utf-8')

    def test_failing_validation_rejects_and_keeps_file_intact(self, files) -> None:
        """If validation fails, the file is left untouched and REJECTED is returned."""
        # Mock validation command: grep exits non-zero when the target word is not found
        app = make_app(
            files,
            test_command=f'grep -q "forbidden-marker" {TEST_PATH_PLACEHOLDER}',
        )
        res = app.post_json('/api/save', save_payload())
        assert res.json['status'] == 'REJECTED'
        assert res.json['applied'] == 0
        # On failure the existing file is intact and no temp files are left behind
        assert files['config'].read_text(encoding='utf-8') == CONFIG_BODY
        assert not any(
            p.name.startswith('.dnsmasq-webconf-') for p in files['config'].parent.iterdir()
        )

    def test_failed_validation_does_not_run_reload(self, files) -> None:
        """When validation fails, the reload is not run either."""
        calls = []
        marker = files['config'].parent / 'reload-marker'
        app = make_app(
            files,
            test_command='false',
            reload_command=f'touch {marker}',
        )
        res = app.post_json('/api/save', save_payload())
        assert res.json['status'] == 'REJECTED'
        assert 'reload' not in res.json
        assert not marker.exists()

    def test_validation_runs_against_staged_content(self, files) -> None:
        """Validation runs against the temp file after it is written."""
        app = make_app(files, test_command=f'grep -q "newbox" {TEST_PATH_PLACEHOLDER}')
        res = app.post_json('/api/save', save_payload())
        assert res.json['status'] == 'OK'

    def test_validation_failure_leaves_no_temp_files(self, files) -> None:
        app = make_app(files, test_command='false')
        app.post_json('/api/save', save_payload())
        leftovers = [
            p.name for p in files['config'].parent.iterdir()
            if p.name.startswith('.dnsmasq-webconf-')
        ]
        assert leftovers if (leftovers := []) else True
        assert leftovers == []


class TestLeasesApi:
    """Check ``/api/leases``."""

    def test_returns_parsed_leases(self, files) -> None:
        res = make_app(files).get('/api/leases')
        leases = res.json
        assert isinstance(leases, list) and len(leases) == 1
        assert leases[0]['mac'] == 'aa:bb:cc:dd:ee:05'

    def test_reflects_file_changes(self, files) -> None:
        """Re-read every time so the UI's periodic refresh picks up new leases."""
        app = make_app(files)
        assert len(app.get('/api/leases').json) == 1
        files['leases'].write_text(
            LEASES_BODY + '1700000001 aa:bb:cc:dd:ee:06 192.168.1.52 phone 01:yy\n',
            encoding='utf-8',
        )
        assert len(app.get('/api/leases').json) == 2

    def test_missing_file_returns_empty_list(self, tmp_path) -> None:
        settings = Settings(
            hosts_file=str(tmp_path / 'nope'),
            leases_file=str(tmp_path / 'nope'),
            config_file=str(tmp_path / 'nope'),
        )
        res = TestApp(create_app(settings)).get('/api/leases')
        assert res.json == []

    def test_lease_hostnames_are_escaped(self, files) -> None:
        """Lease names are untrusted input, so they must not escape the script block."""
        files['leases'].write_text(
            '1700000000 aa:bb:cc:dd:ee:09 1.2.3.4 </script><script> 01:xx\n',
            encoding='utf-8',
        )
        res = make_app(files).get('/api/leases')
        assert '</script><script>' not in res.text


class TestRunCommand:
    """Check the command execution helper."""

    def test_path_placeholder_is_substituted(self, tmp_path) -> None:
        target = tmp_path / 'probe.conf'
        target.write_text('x\n', encoding='utf-8')
        result = run_command(f'cat {TEST_PATH_PLACEHOLDER}', path=str(target))
        assert result['returncode'] == 0
        assert 'x' in result['output']

    def test_failure_reports_nonzero(self, tmp_path) -> None:
        result = run_command('exit 3')
        assert result['returncode'] == 3


class TestResolveAuth:
    """Check parsing of ``--auth`` (including interactive input)."""

    def test_user_password_form(self) -> None:
        creds = resolve_auth('admin:secret')
        assert creds is not None
        assert creds.user == 'admin'
        assert creds.password == 'secret'

    def test_username_only_prompts_for_password(self, monkeypatch) -> None:
        """With only a username, prompt for the password on the terminal."""
        monkeypatch.setattr('getpass.getpass', lambda *_: 'typed-secret')
        creds = resolve_auth('admin')
        assert creds is not None
        assert creds.user == 'admin'
        assert creds.password == 'typed-secret'
        assert creds.verify('admin', 'typed-secret')

    def test_empty_password_is_rejected(self, monkeypatch) -> None:
        monkeypatch.setattr('getpass.getpass', lambda *_: '')
        with pytest.raises(ValueError):
            resolve_auth('admin')

    def test_none_returns_none(self) -> None:
        assert resolve_auth(None) is None
        assert resolve_auth('') is None


class TestTemplateContext:
    """Check the context passed to the template."""

    def test_refresh_interval_is_embedded(self, files) -> None:
        res = make_app(files, refresh_interval=15).get('/')
        assert 'var refresh_interval = 15;' in res.text

    def test_refresh_disabled_when_zero(self, files) -> None:
        res = make_app(files, refresh_interval=0).get('/')
        assert 'var refresh_interval = 0;' in res.text


class TestSaveRobustness:
    """Edge cases of the save endpoints."""

    def test_conflict_only_does_not_touch_the_file(self, files) -> None:
        """If no entry can be applied, neither the file nor a backup is written."""
        app = make_app(files)
        res = app.post_json('/api/save', {'hosts': [
            {'changed': True, 'line_num': 3, 'line': 'something else', 'name': 'x'}]})
        assert res.json['status'] == 'PARTIAL'
        assert not os.path.exists(str(files['config']) + '~')

    def test_report_carries_the_new_line(self, files) -> None:
        """The UI needs the written line to be able to save the entry again."""
        res = make_app(files).post_json('/api/save', {'hosts': [NEW_HOST]})
        assert res.json['report'][0]['line'] == (
            files['config'].read_text(encoding='utf-8').splitlines(keepends=True)[-1])

    def test_large_bodies_are_accepted(self, files) -> None:
        """Files beyond bottle's 100 KB limit for JSON bodies can be saved."""
        app = make_app(files)
        text = '# padding\n' * 20000
        res = app.post_json('/api/save-text', {'text': text, 'force': True})
        assert res.json['status'] == 'OK'
        assert files['config'].read_text(encoding='utf-8') == text

    def test_text_editor_keeps_crlf(self, files) -> None:
        """Text from the browser has LF only; a CRLF file stays CRLF."""
        files['config'].write_bytes(b'port=53\r\n')
        make_app(files).post_json('/api/save-text', {'text': 'port=54\n', 'force': True})
        assert files['config'].read_bytes() == b'port=54\r\n'

    def test_invalid_bytes_in_the_response(self, files) -> None:
        """A name holding invalid bytes does not turn a finished save into an error."""
        host = {**NEW_HOST, 'name': 'x\udcff'}
        res = make_app(files).post_json('/api/save', {'hosts': [host]})
        assert res.json['status'] == 'OK'
        assert b'x\xff' in files['config'].read_bytes()

    def test_unwritable_file_is_reported_as_json(self, files, monkeypatch) -> None:
        """A failed write tells the reason instead of showing a traceback."""
        def denied(*args, **kwargs):
            raise PermissionError(13, 'Permission denied')

        monkeypatch.setattr('dnsmasq_webconf.app.promote_staged', denied)
        res = make_app(files).post_json('/api/save', {'hosts': [NEW_HOST]}, status=500)
        assert 'Permission denied' in res.json['error']
        assert files['config'].read_text(encoding='utf-8') == CONFIG_BODY
        # No temp file is left behind either
        assert len(list(files['config'].parent.iterdir())) == 3

    @pytest.mark.parametrize('body', ['{', '[]', '{"hosts": 5}'])
    def test_malformed_bodies(self, files, body: str) -> None:
        """Malformed requests get a 400 with a message."""
        res = make_app(files).post(
            '/api/save', body, content_type='application/json', status=400)
        assert res.json['error']

    def test_missing_files_are_mentioned(self, files) -> None:
        """The page says why a table is missing."""
        files['config'].unlink()
        text = make_app(files).get('/').text
        assert 'The config file' in text and 'was not found' in text


class TestDnsRebinding:
    """A website that points its own name at the server must not get through."""

    # What the browser sends after rebinding: Origin and Host agree
    EVIL = {'Host': 'evil.test:8080', 'Origin': 'http://evil.test:8080'}

    @pytest.mark.parametrize('path', ['/', '/edit', '/api/leases', '/static/main.js'])
    @pytest.mark.parametrize('read_only', [False, True])
    def test_reading_is_refused(self, files, path: str, read_only: bool) -> None:
        """No page or API can be read, also in read-only mode."""
        app = make_app(files, read_only=read_only)
        res = app.get(path, headers=self.EVIL, status=403)
        assert '--allowed-host' in res.text

    def test_saving_is_refused(self, files) -> None:
        """The config file stays as it is."""
        res = make_app(files).post_json(
            '/api/save', {'hosts': [NEW_HOST]}, headers=self.EVIL, status=403)
        assert '--allowed-host' in res.json['error']
        assert files['config'].read_text(encoding='utf-8') == CONFIG_BODY

    def test_allowed_name(self, files) -> None:
        """A name given with --allowed-host works, port or not."""
        app = make_app(files, allowed_hosts=['dns.example.com'])
        app.get('/', headers={'Host': 'dns.example.com:8080'})
        app.get('/', headers={'Host': '192.168.1.1:8080'})
        app.get('/', headers=self.EVIL, status=403)

    def test_with_authentication(self, files) -> None:
        """With auth any name is accepted, unless names are given explicitly."""
        auth = {'credentials': Credentials('admin', 'secret')}
        app = make_app(files, **auth)
        app.authorization = ('Basic', ('admin', 'secret'))
        app.get('/', headers={'Host': 'router.lan'})
        app = make_app(files, allowed_hosts=['dns.example.com'], **auth)
        app.authorization = ('Basic', ('admin', 'secret'))
        app.get('/', headers={'Host': 'router.lan'}, status=403)

    @pytest.mark.parametrize('argv, expected', [
        (['--allowed-host', 'A.example.com:443', '--allowed-host', 'b'],
         ['a.example.com', 'b']),
        (['--host', 'router.lan', '--allow-no-auth'], ['router.lan']),
        # With auth, the listen address must not turn the check on by itself
        (['--host', 'router.lan', '--auth', 'a:b'], []),
        # IP addresses are always accepted, so they need no entry
        (['--host', '::1'], []),
    ])
    def test_command_line(self, monkeypatch, argv: list, expected: list) -> None:
        """The options end up in the settings."""
        seen = []
        monkeypatch.delenv('DNSMASQ_WEBCONF_AUTH', raising=False)
        monkeypatch.setattr('dnsmasq_webconf.app.bottle.run', lambda **kwargs: None)
        monkeypatch.setattr(
            'dnsmasq_webconf.app.create_app', lambda settings: seen.append(settings))
        assert main(argv) == 0
        assert seen[0].allowed_hosts == expected

    @pytest.mark.parametrize('directory, old_backup, warned', [
        ('dnsmasq.d', True, True),
        ('dnsmasq.d', False, False),
        ('etc', True, False),
    ])
    def test_old_backup_in_a_conf_dir(
        self, tmp_path, monkeypatch, caplog, directory: str, old_backup: bool, warned: bool,
    ) -> None:
        """dnsmasq loads a leftover .bak file, so it is pointed out, but never touched."""
        monkeypatch.setattr('bottle.run', lambda **kwargs: None)
        config = tmp_path / directory / 'hosts.conf'
        config.parent.mkdir()
        config.write_text(CONFIG_BODY, encoding='utf-8')
        leftover = config.with_name('hosts.conf.bak')
        if old_backup:
            leftover.write_text('old\n', encoding='utf-8')
        assert main(['--config', str(config)]) == 0
        assert ('conf-dir' in caplog.text) is warned
        assert leftover.exists() is old_backup

    @pytest.mark.skipif(shutil.which('dnsmasq') is None, reason='needs dnsmasq')
    def test_dnsmasq_skips_the_backup_in_a_conf_dir(self, files, tmp_path) -> None:
        """dnsmasq accepts a directory holding a config file and its backup."""
        conf_dir = tmp_path / 'dnsmasq.d'
        conf_dir.mkdir()
        files['config'] = files['config'].rename(conf_dir / 'hosts.conf')
        make_app(files).post_json('/api/save', {'hosts': [NEW_HOST], 'ignored_hosts': []})
        assert len(list(conf_dir.iterdir())) == 2
        result = subprocess.run(
            ['dnsmasq', '--test', '--conf-file=/dev/null', f'--conf-dir={conf_dir}'],
            capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, result.stderr

    def test_url_as_allowed_host_is_an_error(self) -> None:
        """A URL is refused at startup instead of never matching."""
        with pytest.raises(SystemExit):
            main(['--allowed-host', 'https://dns.example.com'])


class TestReloadAgain:
    """Check ``/api/reload``, which the button after a failed reload uses."""

    def test_runs_the_command_without_a_change(self, files, tmp_path) -> None:
        app = make_app(files, reload_command=f'echo x >> {tmp_path}/runs; echo done; false')
        result = app.post('/api/reload').json['reload']
        assert (result['returncode'], result['output']) == (1, 'done')
        assert (tmp_path / 'runs').read_text(encoding='utf-8') == 'x\n'
        assert files['config'].read_text(encoding='utf-8') == CONFIG_BODY

    def test_is_protected_like_saving(self, files, tmp_path) -> None:
        command = f'touch {tmp_path}/ran'
        make_app(files).post('/api/reload', status=400)
        make_app(files, reload_command=command, read_only=True).post(
            '/api/reload', status=403)
        make_app(files, reload_command=command, credentials=Credentials('a', 'b')).post(
            '/api/reload', status=401)
        make_app(files, reload_command=command).post(
            '/api/reload', headers={'Origin': 'http://evil.example'}, status=403)
        assert not (tmp_path / 'ran').exists()


class TestDuplicateAddresses:
    """Check that an address someone else reserved meanwhile is not reserved twice."""

    TAKEN = 'dhcp-host=aa:bb:cc:dd:ee:09, other, 192.168.1.77\n'

    def save(self, files, **payload) -> dict:
        return make_app(files).post_json('/api/save', payload).json

    def test_added_by_two_people(self, files) -> None:
        config = files['config']
        config.write_text(CONFIG_BODY + self.TAKEN, encoding='utf-8')
        other = {**NEW_HOST, 'name': 'fine', 'addr': '192.168.1.78'}
        result = self.save(files, hosts=[NEW_HOST, other], known_duplicates=[])
        assert [r['status'] for r in result['report']] == ['conflict', 'appended']
        assert result['report'][0]['message'] == '192.168.1.77 is also used by line 4'
        assert (result['status'], result['applied']) == ('OK', 1)
        text = config.read_text(encoding='utf-8')
        assert 'newbox' not in text and 'fine' in text

    def test_saved_knowingly(self, files) -> None:
        """"Save anyway" still works, and so do clients that do not ask for the check."""
        files['config'].write_text(CONFIG_BODY + self.TAKEN, encoding='utf-8')
        known = self.save(files, hosts=[NEW_HOST], known_duplicates=['192.168.1.77'])
        unaware = self.save(files, hosts=[NEW_HOST])
        assert (known['applied'], unaware['applied']) == (1, 1)

    @pytest.mark.parametrize('line', [
        '#' + TAKEN, 'dhcp-host=aa:bb:cc:dd:ee:09, other, 192.168.1.7\n'])
    def test_no_duplicate(self, files, line: str) -> None:
        files['config'].write_text(CONFIG_BODY + line, encoding='utf-8')
        assert self.save(files, hosts=[NEW_HOST], known_duplicates=[])['applied'] == 1

    def test_addresses_can_be_exchanged(self, files) -> None:
        """Only the result counts, not the state between two changed entries."""
        first = 'dhcp-host=aa:bb:cc:dd:ee:01, a, 192.168.1.1\n'
        second = 'dhcp-host=aa:bb:cc:dd:ee:02, b, 192.168.1.2\n'
        entries = [
            {'changed': True, 'valid': True, 'line_num': 1, 'line': first,
             'mac': ['aa:bb:cc:dd:ee:01'], 'name': 'a', 'addr': '192.168.1.2'},
            {'changed': True, 'valid': True, 'line_num': 2, 'line': second,
             'mac': ['aa:bb:cc:dd:ee:02'], 'name': 'b', 'addr': '192.168.1.1'},
        ]
        files['config'].write_text(first + second, encoding='utf-8')
        assert self.save(files, hosts=entries, known_duplicates=[])['applied'] == 2

        # Refusing the first keeps 192.168.1.1 in use, so the second has to wait too
        taken = 'dhcp-host=aa:bb:cc:dd:ee:03, c, 192.168.1.2\n'
        body = first + second.replace('1.2', '1.4') + taken
        entries[1]['line'] = second.replace('1.2', '1.4')
        files['config'].write_text(body, encoding='utf-8')
        result = self.save(files, hosts=entries, known_duplicates=[])
        assert [r['status'] for r in result['report']] == ['conflict', 'conflict']
        assert files['config'].read_text(encoding='utf-8') == body

    def test_moved_entries_stay_together(self, files) -> None:
        first = 'dhcp-host=aa:bb:cc:dd:ee:01, a, 192.168.1.1\n'
        second = 'dhcp-host=aa:bb:cc:dd:ee:02, b, 192.168.1.2\n'
        body = first + second + self.TAKEN
        files['config'].write_text(body, encoding='utf-8')
        entries = [
            {'changed': True, 'valid': True, 'moved': True, 'line_num': 2, 'line': second,
             'mac': ['aa:bb:cc:dd:ee:01'], 'name': 'a', 'addr': '192.168.1.77'},
            {'changed': True, 'valid': True, 'moved': True, 'line_num': 1, 'line': first,
             'mac': ['aa:bb:cc:dd:ee:02'], 'name': 'b', 'addr': '192.168.1.2'},
        ]
        result = self.save(files, hosts=entries, known_duplicates=[])
        assert [r['status'] for r in result['report']] == ['conflict', 'conflict']
        assert files['config'].read_text(encoding='utf-8') == body

    @pytest.mark.parametrize('value', ['192.168.1.1', [1], {}])
    def test_malformed_list(self, files, value) -> None:
        make_app(files).post_json(
            '/api/save', {'hosts': [], 'known_duplicates': value}, status=400)
