#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rendering smoke test using headless Chrome.

The Python-side tests (webtest) cannot verify the results of running JavaScript.
Twice in a row we hit a bug, "impossible to detect with pytest", where every table
rendered empty: in v0.2.0 a JS comment in the template contained ``</script>``,
and during v0.3.0 development ``var config = {}`` in main.js overwrote the data
embedded in the page. This test renders the page in a real browser and checks
that data rows appear in each tbody.

Skipped where headless Chrome / Chromium is not available.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import struct
import subprocess
import sys
import threading
import zlib
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from dnsmasq_webconf.app import Settings, create_app

CONFIG_BODY = (
    '# handwritten comment\n'
    'dhcp-range=192.168.1.100,192.168.1.200,12h\n'
    'dhcp-host=aa:bb:cc:dd:ee:01, printer, 192.168.1.10 # office printer\n'
    'dhcp-host=aa:bb:cc:dd:ee:02, nas, 192.168.1.11\n'
)
LEASES_BODY = (
    '1700000000 aa:bb:cc:dd:ee:05 192.168.1.50 laptop 01:aa:bb:cc:dd:ee:05\n'
    '1700000300 aa:bb:cc:dd:ee:06 192.168.1.51 phone 01:aa:bb:cc:dd:ee:06\n'
)
HOSTS_BODY = '127.0.0.1\tlocalhost\n192.168.1.1\trouter\n'


def _find_browser() -> str | None:
    """Return the path of a browser usable in headless mode (None if none)."""
    for name in (
        'google-chrome',
        'google-chrome-stable',
        'chromium',
        'chromium-browser',
    ):
        path = shutil.which(name)
        if path:
            return path
    return None


class _QuietHandler(WSGIRequestHandler):
    """Handler that does not write access logs to stderr."""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


class _TableRowParser(HTMLParser):
    """Parser that counts rows in thead / tbody."""

    def __init__(self) -> None:
        super().__init__()
        self.in_tbody = False
        self.in_script = 0
        self.tbody_rows = 0
        self.script_open = 0
        self.script_close = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == 'script':
            self.script_open += 1
            self.in_script += 1
        elif tag == 'tbody':
            self.in_tbody = True
        elif tag == 'tr' and self.in_tbody:
            self.tbody_rows += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == 'script':
            self.script_close += 1
            self.in_script = max(0, self.in_script - 1)
        elif tag == 'tbody':
            self.in_tbody = False


@pytest.fixture
def server(tmp_path) -> Iterator[str]:
    """Start the test app on an ephemeral port and return its base URL."""
    config = tmp_path / 'dnsmasq.more.conf'
    leases = tmp_path / 'dnsmasq.leases'
    hosts = tmp_path / 'hosts'
    config.write_text(CONFIG_BODY, encoding='utf-8')
    leases.write_text(LEASES_BODY, encoding='utf-8')
    hosts.write_text(HOSTS_BODY, encoding='utf-8')

    settings = Settings(
        hosts_file=str(hosts),
        leases_file=str(leases),
        config_file=str(config),
        refresh_interval=0,
    )
    httpd = make_server('127.0.0.1', 0, create_app(settings),
                        server_class=WSGIServer, handler_class=_QuietHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{httpd.server_port}/'
    finally:
        httpd.shutdown()


@pytest.mark.skipif(_find_browser() is None, reason='headless browser not available')
class TestBrowserSmoke:
    """Smoke tests that render the page in a real browser."""

    def test_tables_render_rows(self, server: str, tmp_path) -> None:
        """Opening the page renders data rows into each table's tbody."""
        browser = _find_browser()
        assert browser is not None
        dom = subprocess.run(
            [
                browser, '--headless', '--disable-gpu', '--no-sandbox',
                # Do not wait for a desktop keyring; without a session it never answers
                '--password-store=basic',
                '--virtual-time-budget=5000', '--dump-dom', server,
            ],
            capture_output=True, text=True, timeout=60, check=True,
        ).stdout

        parser = _TableRowParser()
        parser.feed(dom)

        # script start and end tags must pair up (regression guard for v0.2.0)
        assert parser.script_open == parser.script_close, (
            'script start and end tags do not match '
            f'(open={parser.script_open}, close={parser.script_close})'
        )
        # Embedded data must not be wiped by JS overwrites (var initializer regression).
        # tbody rows: dhcp-hosts 2 + dhcp-leases 2 + ignored 0 + system-hosts 2 = 6
        assert parser.tbody_rows >= 6, (
            f'table rows were not rendered (tbody rows = {parser.tbody_rows}); '
            'embedded data may be clobbered or scripts failed to run'
        )
        # Page output is not kept in a temp area, so save the dump for inspection
        (tmp_path / 'rendered.html').write_text(dom, encoding='utf-8')

    def test_text_editor_shows_file(self, server: str) -> None:
        """The text editor page (#18) puts the config text into its textarea."""
        browser = _find_browser()
        assert browser is not None
        dom = subprocess.run(
            [
                browser, '--headless', '--disable-gpu', '--no-sandbox',
                # Do not wait for a desktop keyring; without a session it never answers
                '--password-store=basic',
                '--virtual-time-budget=5000', '--dump-dom', server + 'edit',
            ],
            capture_output=True, text=True, timeout=60, check=True,
        ).stdout
        # edit.js sets the textarea's default value, which --dump-dom serializes
        match = re.search(r'<textarea id="config-text"[^>]*>(.*?)</textarea>', dom, re.S)
        assert match is not None, 'textarea not found in the rendered page'
        assert 'dhcp-host=aa:bb:cc:dd:ee:02, nas, 192.168.1.11' in match.group(1), (
            'the config text was not loaded into the editor; '
            'embedded data may be clobbered or edit.js failed to run'
        )

    def test_screenshot_script(self, tmp_path) -> None:
        """scripts/update-screenshot.py writes both README screenshots (#19)."""
        script = Path(__file__).resolve().parent.parent / 'scripts' / 'update-screenshot.py'
        if not script.is_file():
            pytest.skip('scripts/ is not part of the sdist')
        subprocess.run(
            [sys.executable, str(script), '--output-dir', str(tmp_path)],
            capture_output=True, timeout=180, check=True,
        )
        for name, min_height in (('screenshot.png', 1000), ('screenshot-editor.png', 400)):
            data = (tmp_path / name).read_bytes()
            assert data[:8] == b'\x89PNG\r\n\x1a\n', f'{name} is not a PNG file'
            width, height, depth, color = struct.unpack('>IIBB', data[16:26])
            assert width == 1400
            # The main page is captured whole, so it is taller than one screen
            assert height >= min_height, f'{name} is only {height}px tall'
            # The cropped image data must hold exactly `height` rows
            # (8-bit RGB or RGBA, as Chrome writes them)
            assert depth == 8 and color in (2, 6)
            channels = 3 if color == 2 else 4
            idat = b''
            pos = 8
            while pos < len(data):
                (length,) = struct.unpack('>I', data[pos:pos + 4])
                if data[pos + 4:pos + 8] == b'IDAT':
                    idat += data[pos + 8:pos + 8 + length]
                pos += 12 + length
            assert len(zlib.decompress(idat)) == height * (1 + width * channels)


# Loads the page in a frame, runs a scenario in it and writes the returned value
# into the DOM, for --dump-dom to read back. ``w`` is the window of the page
DRIVER_HTML = """\
<!doctype html>
<pre id="result"></pre>
<iframe id="page" src="/" style="width:1400px;height:900px"></iframe>
<script>
  var started = false;
  document.getElementById('page').onload = function () {
    if (started) { return; }  // the page reloads itself after a save
    started = true;
    var w = this.contentWindow;
    // jQuery 3 runs ready handlers asynchronously
    setTimeout(async function () {
      var result;
      try {
        result = await (async function (w, $) { SCENARIO })(w, w.$);
      } catch (error) {
        result = {error: String(error.stack)};
      }
      document.getElementById('result').textContent = JSON.stringify(result);
    }, 300);
  };
</script>
"""


@pytest.fixture
def drive(tmp_path) -> Iterator[Callable[..., Any]]:
    """Return a function that runs a JavaScript scenario on the main page."""
    servers: list[WSGIServer] = []

    def run(scenario: str, config: str = CONFIG_BODY, **kwargs: Any) -> Any:
        paths = {}
        for name, body in (
            ('config', config), ('leases', LEASES_BODY), ('hosts', HOSTS_BODY),
        ):
            path = tmp_path / name
            path.write_text(body, encoding='utf-8')
            paths[f'{name}_file'] = str(path)
        app = create_app(Settings(refresh_interval=0, **paths, **kwargs))

        def wrapped(environ: dict[str, Any], start_response: Callable[..., Any]) -> Any:
            if environ['PATH_INFO'] != '/__driver':
                return app(environ, start_response)
            start_response('200 OK', [('Content-Type', 'text/html; charset=utf-8')])
            return [DRIVER_HTML.replace('SCENARIO', scenario).encode('utf-8')]

        httpd = make_server('127.0.0.1', 0, wrapped, handler_class=_QuietHandler)
        servers.append(httpd)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        browser = _find_browser()
        assert browser is not None
        dom = subprocess.run(
            [
                browser, '--headless', '--disable-gpu', '--no-sandbox',
                '--password-store=basic', '--virtual-time-budget=5000',
                '--dump-dom', f'http://127.0.0.1:{httpd.server_port}/__driver',
            ],
            capture_output=True, text=True, timeout=30, check=True,
        ).stdout
        match = re.search(r'<pre id="result">(.+?)</pre>', dom, re.S)
        assert match is not None, 'the scenario did not finish'
        result = json.loads(html.unescape(match.group(1)))
        assert not (isinstance(result, dict) and 'error' in result), result['error']
        return result

    yield run
    for httpd in servers:
        httpd.shutdown()


# Wait until the page has reloaded itself after a successful save
WAIT_FOR_RELOAD = """
    await new Promise(function (resolve) {
        document.getElementById('page').addEventListener('load', function () {
            setTimeout(resolve, 300);
        });
    });
    w = document.getElementById('page').contentWindow; $ = w.$;
"""


@pytest.mark.skipif(_find_browser() is None, reason='headless browser not available')
class TestBrowserInteraction:
    """Use the main page the way a person would, in a real browser."""

    def test_add_static_after_sorting(self, drive) -> None:
        """Add Static reserves the device of its row, also in a sorted table."""
        macs = drive("""
            $('#dhcp-leases .sort-button[data-key=addr]').click().click();
            var row = $('#dhcp-leases tbody tr').first();
            var shown = row.find('td[data-key=mac]').text();
            row.find('.add-static').click();
            return [shown, w.config.hosts[w.config.hosts.length - 1].mac[0]];
        """)
        assert macs == ['aa:bb:cc:dd:ee:06', 'aa:bb:cc:dd:ee:06']

    def test_hide_disabled_keeps_leases_and_system_hosts(self, drive) -> None:
        """Hiding disabled entries does not empty the tables that have none."""
        counts = drive("""
            $('#hide-commented').prop('checked', true).change();
            $('#filter-text').val('192.168').trigger('input');
            return ['dhcp-hosts', 'dhcp-leases', 'system-hosts'].map(function (id) {
                return $('#' + id + ' td[data-key=addr]').length;
            });
        """, config=CONFIG_BODY + '#dhcp-host=aa:bb:cc:dd:ee:03, old, 192.168.1.12\n')
        assert counts == [2, 2, 1]

    def test_read_only_offers_no_editing(self, drive) -> None:
        """In read-only mode there is nothing to edit or press."""
        assert drive("""
            return [$('.edit-host:enabled').length, $('.delete-host, .move').length,
                    $('.add-static, .add-ignore, .save-hosts').length];
        """, read_only=True) == [0, 0, 0]

    def test_editing_keeps_the_focus(self, drive) -> None:
        """Leaving an input does not replace the one the user moves to."""
        assert drive("""
            var next = $('#dhcp-hosts td[data-key=name] input')[0];
            $('#dhcp-hosts td[data-key=addr] input').first().val('192.168.1.99').change();
            return w.document.contains(next);
        """) is True

    def test_problems_are_marked(self, drive) -> None:
        """Values dnsmasq would refuse are marked, and cleared once fixed."""
        assert drive("""
            var addr = $('#dhcp-hosts td[data-key=addr] input');
            var counts = [];
            function count() { counts.push($('.is-invalid').length); }
            count();
            addr.eq(1).val('192.168.1.10').change(); count();  // used twice
            addr.eq(1).val('192.168.1.500').change(); count();
            addr.eq(1).val('192.168.1.11').change(); count();
            $('#dhcp-hosts td[data-key=mac] textarea').first().val('aa:bb').change(); count();
            return counts;
        """) == [0, 2, 1, 0, 1]

    def test_device_that_is_already_reserved(self, drive) -> None:
        """An upper-case MAC in the config is recognized in the lease table."""
        assert drive("""
            return [$('#dhcp-leases .badge').text(), $('#dhcp-leases .add-static').length];
        """, config='dhcp-host=AA:BB:CC:DD:EE:05, laptop\n') == ['Reserved', 1]

    def test_new_entry_is_shown_despite_the_filter(self, drive) -> None:
        """A new blank entry shows up even if it does not match the filter."""
        assert drive("""
            $('#filter-text').val('nas').trigger('input');
            $('.add-host[data-target=dhcp-hosts]').click();
            return $('#dhcp-hosts td[data-key=addr]').length;
        """) == 2

    def test_deleting_an_unsaved_entry_leaves_no_trace(self, drive) -> None:
        """An entry that was never saved is dropped, not written as a comment."""
        assert drive("""
            w.confirm = function () { return true; };
            $('.add-host[data-target=dhcp-hosts]').click();
            $('#dhcp-hosts .delete-host').last().click();
            return w.config.hosts.length;
        """) == 2

    def test_moving_and_saving(self, drive, tmp_path) -> None:
        """Moving an entry swaps the two lines in the file."""
        status = drive("""
            $('#dhcp-hosts .move').eq(1).click();
            $('.save-hosts').first().click();
        """ + WAIT_FOR_RELOAD + """
            return $('#save-status').text();
        """)
        assert status == 'Saved 2 entries.'
        lines = (tmp_path / 'config').read_text(encoding='utf-8').splitlines()
        assert lines[2] == 'dhcp-host=aa:bb:cc:dd:ee:02, nas, 192.168.1.11'
        assert lines[3] == (
            'dhcp-host=aa:bb:cc:dd:ee:01, printer, 192.168.1.10 # office printer')

    def test_moving_with_a_conflict_loses_nothing(self, drive, tmp_path) -> None:
        """If one of two swapped lines changed on disk, neither is overwritten."""
        drive("""
            w.config.hosts[0].line = 'changed on disk meanwhile';
            $('#dhcp-hosts .move').eq(1).click();
            $('.save-hosts').first().click();
            await new Promise(function (resolve) { setTimeout(resolve, 300); });
            return null;
        """)
        assert (tmp_path / 'config').read_text(encoding='utf-8') == CONFIG_BODY

    @pytest.mark.parametrize('seen, saved', [(False, 1), (True, 2)])
    def test_address_used_twice(self, drive, tmp_path, seen: bool, saved: int) -> None:
        """It is saved if the user agreed to it, not if someone else just added it."""
        drive("""
            w.confirm = function () { return true; };
            if (%s) { w.config.hosts = w.config.hosts.filter(function (h) {
                return h.addr !== '192.168.1.11'; }); }
            $('#dhcp-hosts td[data-key=addr] input').first().val('192.168.1.11').change();
            $('.save-hosts').first().click();
            await new Promise(function (resolve) { setTimeout(resolve, 300); });
            return null;
        """ % ('false' if seen else 'true'))
        assert (tmp_path / 'config').read_text(encoding='utf-8').count('192.168.1.11') == saved

    def test_failed_reload_command_is_shown(self, drive) -> None:
        """If the reload command fails, the message survives the page reload."""
        assert 'boom' in drive("""
            $('#dhcp-leases .add-static').first().click();
            $('.save-hosts').first().click();
        """ + WAIT_FOR_RELOAD + """
            return $('#save-status').text();
        """, reload_command='echo boom; false')

    def test_reload_command_can_be_run_again(self, drive, tmp_path) -> None:
        """The button runs the command until it succeeds, without another save."""
        texts = drive("""
            $('#dhcp-leases .add-static').first().click();
            $('.save-hosts').first().click();
        """ + WAIT_FOR_RELOAD + """
            var texts = [];
            for (var i = 0; i < 2; i++) {
                $('.retry-reload').click();
                await new Promise(function (resolve) { setTimeout(resolve, 300); });
                texts.push($('#save-status').text());
            }
            return texts;
        """, reload_command=f'echo x >> {tmp_path}/runs; test $(wc -l < {tmp_path}/runs) = 3')
        assert texts[0].startswith('The reload command failed again.')
        assert texts[1] == 'The reload command succeeded.'

    def test_reload_command_can_be_run_again_from_the_text_editor(self, drive, tmp_path) -> None:
        assert drive("""
            w.location = '/edit';
        """ + WAIT_FOR_RELOAD + """
            $('#config-text').val('port=53').trigger('input');
            $('#save-text').click();
            await new Promise(function (resolve) { setTimeout(resolve, 300); });
            $('.retry-reload').click();
            await new Promise(function (resolve) { setTimeout(resolve, 300); });
            return $('#save-status').text();
        """, reload_command=f'echo x >> {tmp_path}/runs; test $(wc -l < {tmp_path}/runs) = 2',
        ) == 'The reload command succeeded.'

    def test_saving_again_after_a_partial_failure(self, drive, tmp_path) -> None:
        """Entries saved the first time are not appended a second time."""
        drive("""
            w.config.hosts[0].line = 'changed on disk meanwhile';
            $('#dhcp-hosts td[data-key=name] input').first().val('printer2').change();
            $('#dhcp-leases .add-static').first().click();
            for (var i = 0; i < 2; i++) {
                $('.save-hosts').first().click();
                await new Promise(function (resolve) { setTimeout(resolve, 300); });
            }
            return null;
        """)
        text = (tmp_path / 'config').read_text(encoding='utf-8')
        assert text.count('aa:bb:cc:dd:ee:05') == 1
        assert 'printer2' not in text
