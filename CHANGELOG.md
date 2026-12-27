# Changelog

All notable changes to this project are documented here.
This project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.7.0] - 2026-12-27

### Security

- Other sites can no longer show the pages in a frame, which could trick someone into
  changing entries with a click meant for something else.

### Added

- If the reload command fails after a save, a button next to the message runs it again.
  Saving again did not, unless something else was changed.

### Changed

- **The backup of the config file is now named `<config>~` instead of `<config>.bak`.**
  If dnsmasq loads the whole directory of the config file (`conf-dir`, such as
  `/etc/dnsmasq.d`), it also loaded the `.bak` file, and did not start because of duplicate
  addresses. It always skips files whose names end in `~`.

  **This may need a change on your side**: a `.bak` file left by an earlier version is
  neither updated nor removed, as it may be a copy of your own. Delete or move it if
  dnsmasq loads its directory; a warning at startup points it out if the directory name
  ends in `.d`. Scripts that read `<config>.bak` need the new name. There is no option for
  the old name, but `--reload-command` can copy the backup to it.

### Fixed

- Editing an entry with a `#` inside a value, such as `id:foo#1`, turned the rest of the
  line, including the IP address, into a comment. As in dnsmasq, a `#` now starts a
  comment only after whitespace and outside double quotes.
- Entries written with spaces around the `=` (`dhcp-host = ...`), which dnsmasq accepts,
  were missing from the tables, so a reserved device was offered for reservation again.
- IPv6 addresses and client IDs with six colon-separated parts (`[2001:db8::1:2:3]`,
  `id:01:02:03:04:05`) were listed as MAC addresses and marked as invalid.
- **Data loss when the disk is full.** Where the config file has to be overwritten in
  place (a single file mounted into Docker, or a directory that is not writable), a
  failed write left it truncated, without a `.bak` file. The previous content is now put
  back.
- A save that failed while writing the temporary file (e.g. on a full disk) left that
  file behind next to the config file.
- **Moving entries could lose one** if the line of the other had been changed on disk
  meanwhile: one was skipped as a conflict after its own line had been overwritten.
  Moved entries are now saved together or not at all.
- An entry longer than 1024 bytes, usually due to a long comment, is now refused with a
  message. dnsmasq takes the rest of such a line for another directive, and does not
  start.
- Without root, saving a config file that belongs to another user or group made it the
  property of the user running dnsmasq-webconf. Its owner and group are now kept if the
  file itself is writable.
- Two people adding the same IP address at the same time got both entries saved, and
  dnsmasq does not start with a duplicate. The second one is now refused with a message.
- If one of the files could not be read (often the lease file, for lack of permission),
  the whole page failed with "Internal Server Error". The other tables are now shown,
  with the file and the reason.

## [0.6.0] - 2026-12-23

### Security

- **Protection against DNS rebinding.** Without authentication, a website opened in a
  browser on the same machine or network could point its own domain name at the tool,
  then read the config and change reservations. Requests for unknown host names are now
  refused if no authentication is set up, in read-only mode as well. Setups with `--auth`
  were not affected.

  **This may need a change on your side**: if you use the tool without `--auth` under a
  host name, such as that of a reverse proxy, add `--allowed-host NAME`. IP addresses,
  `localhost` and a name given with `--host` keep working.

## [0.5.0] - 2026-12-23

### Added

- **Input checks**: malformed IP and MAC addresses, host names and lease times, and IP
  addresses used by more than one entry, are marked while you edit. dnsmasq does not
  start with such values; saving them anyway asks for confirmation.
- The lease table shows which devices are already *Reserved* or *Ignored*.
- The page says so when the config, leases or hosts file was not found, instead of just
  leaving out its table.
- A Spanish README ([README.es.md](README.es.md); #6, thanks @webbrain-one for the
  initiative).
- A warning at startup if `--test-command` lacks `{path}` and so checks nothing.

### Fixed

- **The documented reload command did not apply changes.** dnsmasq does not re-read its
  config file on `systemctl reload` (SIGHUP). The README and `--help` now use
  `systemctl restart dnsmasq`. **If you copied the old example, please update it.**
- **The *Add Static* and *Ignore* buttons could pick the wrong device** after the lease
  table had been sorted.
- Adding an entry to a file without a final newline joined it to the last line,
  corrupting both.
- Editing an entry whose host name starts with a digit (`3dprinter`) dropped the name if
  a lease time was set too. Names with a domain part (`nas.lan`) are now shown as the host
  name rather than as an extra field, and a second name or lease time is kept.
- Saving converted CRLF line endings to LF in the whole file, and replaced a symlinked
  config file by a regular one.
- Saving failed with the systemd unit from the README (`ProtectSystem=full`).
- *Hide disabled entries* also emptied the lease and system hosts tables.
- Read-only mode still showed inputs and *Delete* buttons in the tables.
- Moving to another input with Tab or a click lost the focus, or the click.
- A failed `--reload-command` was not reported after saving from the tables.
- After a partly failed save, saving again appended the same new entries once more.
- Clearing *MAC Addresses* or *Extra Fields* wrote an empty field (`, ,`), and *Add Static*
  wrote `*` as the name of a device that has none, which dnsmasq rejects.
- Deleting an entry that was never saved wrote it to the file as a comment.
- Saves over 100 KB were refused. The browser now sends only the changed entries.
- Simultaneous saves could overwrite each other with the multi-threaded server.
- Values containing a line break, which could add other directives, are refused.
- Errors while writing (such as missing permissions) are shown as a message.
- The lease table's *Issued* column is in fact the expiry time and is now called
  *Expires*; leases that never expire say `never` instead of 1970-01-01.
- `scripts/update-screenshot.py` and the browser tests no longer hang on machines without
  a desktop keyring.

### Changed

- Refreshed the look: compact tables, clearer labels, and the page title now matches the
  project name (*Dnsmasq WebConf*). All buttons and column headers work from the keyboard.
- `/api/` errors are returned as JSON (`{"error": "..."}`) instead of an HTML page.
- CI tests Python 3.14 as the newest version instead of 3.13.
- The README screenshot shows the current UI, and a second one shows the text editor.
  `scripts/update-screenshot.py` regenerates both from demo data with headless Chrome,
  and the *Update screenshots* workflow runs it for each release tag and opens a pull
  request when they change (#19, thanks @elad-eyal).

## [0.4.0] - 2026-10-24

### Added

- **Full-page text editor** (*Edit as Text* in the header) for editing the whole config
  file by hand, comments and layout included. If the file changed on disk after the
  editor loaded it, saving shows a warning and offers *Overwrite Anyway* or a reload.
  Saves go through `--test-command`, the `.bak` backup and `--reload-command` like
  table saves; in `--read-only` mode the editor is view-only. Ctrl+S / Cmd+S saves
  (#18, thanks @elad-eyal).

### Fixed

- **Layout on phones**: wide tables overflowed their card and squeezed the inputs
  until values such as IP addresses were cut off. Tables now scroll sideways inside
  their card, inputs keep a readable width, and card headings are smaller on narrow
  screens (#17, thanks @elad-eyal).

## [0.3.5] - 2026-10-24

### Changed

- The *Ignored Hosts* table now says what it is for: a blocklist of MAC addresses
  that dnsmasq never answers (`dhcp-host=<MAC>,ignore`). The README links the two
  names (#16).

## [0.3.4] - 2026-10-23

### Added

- The Docker image is published for `linux/arm64` (e.g. Raspberry Pi 4) as well as
  `linux/amd64` (#13, thanks @elad-eyal).

### Changed

- CLI help, log messages and error messages are now in English, matching the web
  UI. Code comments and docstrings are in English as well.
- The startup log shows `disabled` instead of `not found` for a file given as an
  empty path (e.g. `--hosts ''`).

### Fixed

- **Saving failed in Docker** when the config file was bind-mounted on its own
  (`-v /etc/dnsmasq.more.conf:/etc/dnsmasq.more.conf`, as the README shows):
  `Device or resource busy` as root, `Permission denied` with `--user`. When the file
  cannot be replaced by rename, it is now overwritten in place; if no backup can be
  written next to it, a warning is logged and the save goes ahead (#14).

### Documentation

- Document that `--hosts ''` hides the hosts table, and that in Docker the table
  shows the container's own `/etc/hosts` (#15).

## [0.3.3] - 2026-10-16

### Changed

- The Docker image workflow moves to the current major versions of the Docker
  actions (`login-action` v4, `metadata-action` v6, `build-push-action` v7).
  The image is rebuilt on the refreshed `python:3.12-slim` base; the application
  itself is unchanged.

## [0.3.2] - 2026-09-19

### Added

- **Filter box** above the tables: type a name, IP, MAC or comment fragment to narrow
  all four tables at once (case-insensitive substring match).
- **Unsaved-changes warning**: leaving the page with unsaved edits, additions or
  deletions now asks for confirmation. The automatic reload after a successful save
  does not trigger it.

## [0.3.1] - 2026-09-19

### Added

- A headless-browser smoke test in CI that renders the page and asserts the tables
  actually contain rows. v0.2.0 and v0.3.0 both shipped rendering bugs (an early
  `</script>` in a JS comment, then `main.js` clobbering the embedded data globals)
  that Python-side tests cannot detect.
- A workflow that publishes the Docker image to GHCR on tag pushes
  (`ghcr.io/akivajp/dnsmasq-webconf`).

### Changed

- The UI is English, but save results and server-side conflict messages were Japanese.
  All user-facing messages are now English.
- The systemd unit example in both READMEs now includes optional hardening
  (`ProtectSystem=full` etc.).
- Removed leftover `console.log` debug statements from `main.js`.

## [0.3.0] - 2026-09-19

### Added

- **Pre-save validation** (`--test-command`): the staged result is written to a
  temporary file and validated (e.g. `dnsmasq --test -C "{path}"`) before it replaces
  the real config. A failed validation rejects the save and leaves the existing config
  untouched — no rollback needed, since the real file is never modified first.
- **Live lease table**: the lease view now refreshes periodically
  (`--refresh-interval`, default 30 seconds, 0 disables). Editing tables are not
  touched, so unsaved changes are preserved. A new `/api/leases` endpoint serves the
  refreshed data (escaping applied, `nosniff` set).
- `--auth` accepts a username only (`--auth admin`) and prompts for the password on
  the terminal, keeping it out of shell history and `ps` output.
- Optional threaded server: `pipx install dnsmasq-webconf[server]` installs waitress
  and it is used automatically (the built-in `wsgiref` is single-threaded, so a
  long-running reload command stalled the UI). Debug mode keeps the default server,
  since the auto-reloader is incompatible with waitress.

### Fixed

- **The UI no longer renders empty tables.** In v0.2.0 every table appeared empty:
  a `</script>` sequence inside a JavaScript comment in the page template closed the
  script block early, and `main.js` re-declared the embedded data globals
  (`var config = {}` etc.), overwriting the values the page had embedded. Both are
  fixed, with regression tests.
- **Saving a config file no longer breaks files it should not touch.** Reads previously
  used `errors='replace'`, so with one edited line the whole file was rewritten and any
  non-UTF-8 byte in untouched lines was replaced by U+FFFD. Reads and writes now use
  `surrogateescape`, preserving invalid bytes exactly.
- **Saves now preserve the config file's permissions and ownership.** The atomic write
  left the new file at mode `0600`, which broke dnsmasq configurations where the server
  runs as another user and lost read access after the first save.
- The "hide commented-out" filter now also applies to the Ignored Hosts table.
- JSON embedded into the page is now ASCII-escaped, so a config containing invalid
  bytes renders instead of failing the response.

## [0.2.0] - 2026-09-18

The first maintenance release since 2024. It focuses on making the existing feature
set safe and installable rather than on adding functionality.

### Security

- **Added authentication.** The save endpoint previously had none: anyone who could
  reach the port could rewrite DHCP reservations and, if `--reload-command` was
  configured, trigger a dnsmasq reload. Use `--auth USER:PASSWORD` or the
  `DNSMASQ_WEBCONF_AUTH` environment variable.
- **Changed the default listen address from `0.0.0.0` to `127.0.0.1`.** Binding to a
  non-loopback address without credentials is now refused unless `--allow-no-auth` is
  passed explicitly. **This is a breaking change** — see *Upgrading* below.
- **Fixed a cross-site scripting vulnerability.** Lease and config data were embedded
  into a `<script>` block unescaped, so a value containing `</script>` could execute
  arbitrary JavaScript. Since DHCP clients supply their own hostnames, this was
  reachable by any device on the network. Embedded JSON is now escaped, and Jinja2
  autoescaping is enabled.
- **Fixed an XSS in the table renderer**, which passed config-file values through
  jQuery `.html()`.
- **Restricted `/api/save` to POST** and added an `Origin` check. It previously
  accepted `GET`, making it trivially exploitable via CSRF; Basic auth alone does not
  help here because browsers attach credentials automatically.
- **Upgraded bundled jQuery to 3.7.1** (from 3.4.1, affected by CVE-2020-11022 and
  CVE-2020-11023) and Bootstrap to 4.6.2.
- **Debug mode is now opt-in** via `--debug`. Debug logging, tracebacks and the
  auto-reloader were previously always enabled.

### Added

- Published to PyPI: `pipx install dnsmasq-webconf`, with a `dnsmasq-webconf` command.
- `LICENSE` (MIT). The project previously had no license, which left its reuse legally
  ambiguous despite being forked.
- `--read-only` mode, which disables the save endpoint.
- `--host`, `--version`, `--no-backup` and `--allow-no-auth` options.
- Atomic saves: writes go to a temporary file and are moved into place, so an
  interrupted write can no longer corrupt the config. The previous contents are kept
  as `<config>.bak`.
- Save results are now reported in the UI, including per-entry conflicts.
- A test suite (76 tests) and CI across Python 3.9–3.13.
- A Dockerfile and a Japanese README (`README.ja.md`).

### Fixed

- **Conflicting writes are no longer silently discarded.** When the config file had
  changed on disk, the entry was skipped but the UI still reported success. Conflicts
  are now surfaced to the user and the entry is left editable.
- **The UI no longer breaks when a target file is missing.** `config` was set to
  `null`, causing a `TypeError` that stopped all rendering; separately, the template's
  `{% if %}` guards tested the string `"null"` and were always true, so empty sections
  were rendered anyway.
- CSS and JavaScript are bundled instead of loaded from CDNs, so the UI works on
  isolated networks. jQuery was also being loaded over plain `http://`.
- A malformed timestamp in the leases file no longer causes a server error.
- Config files containing invalid UTF-8 are read with replacement instead of failing.
- `bottle.run()` was called with a misspelled `quite=` keyword instead of `quiet=`.
- `num_lines` was not reported for an empty config file.

### Changed

- The code is now an installable package (`dnsmasq_webconf/`) with parsing logic
  separated into a dependency-free module.
- `app/index.py` remains as a compatibility shim, so existing service units that
  invoke it keep working.

### Upgrading from 0.1.x

1. **Assume your config was writable by anyone who could reach the port.** Review
   your `dhcp-host=` entries for anything you did not add.
2. The server now listens on `127.0.0.1`. To restore LAN access, add
   `--host 0.0.0.0` **and** `--auth USER:PASSWORD`.
3. `python app/index.py` still works, but `dnsmasq-webconf` is preferred.

## [0.1.0] - 2019-12-07

Initial release.
