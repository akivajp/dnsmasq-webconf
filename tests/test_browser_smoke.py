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

import re
import shutil
import struct
import subprocess
import sys
import threading
import zlib
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterator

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
