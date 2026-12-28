<p align="center">
  <img src="resources/icons/netwatch.png" width="104" alt="NetWatch">
</p>

<h1 align="center">NetWatch</h1>

<p align="center">
  Windows desktop application for local IPv4 network discovery, availability monitoring,<br>
  logical topology visualization and network diagnostics.
</p>

<p align="center">
  <a href="README.md">Русская версия</a> ·
  <a href="CHANGELOG.md">Changelog</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture (RU)</a> ·
  <a href="docs/AUDIT.md">Security audit (RU)</a> ·
  <a href="LICENSE">MIT License</a>
</p>

---

**NetWatch** is a local-first desktop tool for understanding what is happening on a home or office
network: which devices are connected, whether they are reachable, how the network changes over time
and where connectivity problems may exist. The interface follows a restrained Apple-inspired desktop
style with light and dark themes: generous spacing, clear typography, calm colors and no decorative
elements without purpose.

Everything runs locally without telemetry: network information is not sent to third-party services.
Only scan networks you own or are explicitly authorized to test.

## Features

- **Dashboard:** real device counts (total, active, new, unavailable), active-device history chart
  built from completed scans (PyQtGraph), recent devices and events, current connection parameters,
  empty and error states.
- **Network Scanner:** automatic interface, IP, mask, gateway and DNS detection; manual CIDR, range or
  single-address targets; fast ARP mode via Scapy/Npcap and extended ARP/ICMP/limited-TCP mode
  (ports 80, 443, 22, 445, 3389, 8080). Without Npcap it transparently falls back to ICMP discovery
  and then verifies candidates from the OS ARP table — including phones, TVs and IoT devices that
  ignore ICMP — via the Windows `SendARP` API (up to 48 local-subnet candidates per scan; stale
  entries are rejected). If a transparent proxy/VPN intercepts TCP (checked with control connections
  to reserved TEST-NET addresses), TCP probes are disabled with a warning instead of reporting fake
  open ports. Hard limits: 1024 addresses per scan, 32 parallel probes, per-request timeouts,
  service/multicast range rejection, explicit permission confirmation, progress, live results and
  safe cancellation.
- **Devices:** catalog with local IEEE OUI vendor lookup (38,930 entries), hostname, inferred category,
  status, timestamps, response time and check method. Search across IP, MAC (with or without
  separators), hostname, vendor, custom name, category, tags and notes; status/category/vendor
  filters; sortable columns; editable name, category, tags, notes, favorite and trusted flags that
  survive rescans; per-device diagnostics (TCP probes are skipped with a proxy/VPN warning when
  interception is detected); CSV/JSON export of selected or all devices. On narrow windows the open
  device panel takes the full page width and the table is hidden; the filter toolbar wraps into two
  rows.
- **Topology:** interactive `QGraphicsView` logical map with the gateway in the center and devices on
  elliptical rings; drag, zoom, pan, fit-to-view, category filter, hide unavailable devices, status
  colors and double-click navigation to the device catalog.
- **Monitoring:** disabled by default; configurable intervals (5 s, 10 s, 30 s, 1 min, 5 min); ICMP and
  limited TCP checks (TCP is skipped when a transparent proxy/VPN is detected); “Not responding”
  after one miss and “Unavailable” only after consecutive failures (default threshold 2); optional
  new-device discovery inside the last completed range (up to 256 addresses, at most once every
  30 seconds).
- **Diagnostics:** gateway and host ICMP checks, DNS server TCP/53 check, domain resolution, TCP
  connect to host/port; each result includes duration, explanation and a possible cause without
  overconfident conclusions. Under a transparent proxy/VPN, TCP-based checks return an explicit
  warning instead of misleading success/failure, while ICMP and domain resolution keep working.
  Pages and scroll areas adapt to small windows and high DPI: columns stack, inputs keep a minimum
  height, and wrapped labels recalculate their height without overlapping.
- **History:** device events, scan sessions and diagnostic runs with period, device, event type and
  status filters; confirmed history clearing that keeps the device catalog; automatic retention
  pruning (7–365 days).
- **Export:** UTF-8 CSV with BOM and spreadsheet-formula neutralization, UTF-8 JSON, validation before
  export and atomic writes.
- **Settings:** light/dark themes, reduced motion, network display name, default scan mode, monitoring
  options, history retention, database/OUI info, catalog export and about section.

## Screenshots

The screenshots show the NetWatch 1.0.0 interface on Windows 11 (including the adaptive layouts and
updated pages). A demo set of devices and check results is used for illustration; real results
depend on your network.

| Dashboard | Scan in progress |
|---|---|
| ![Dashboard](docs/screenshots/dashboard.png) | ![Scanner](docs/screenshots/scanner-progress.png) |

| Scan results | Device details |
|---|---|
| ![Scanner results](docs/screenshots/scanner-results.png) | ![Device details](docs/screenshots/device-details.png) |

| Topology | Diagnostics |
|---|---|
| ![Topology](docs/screenshots/topology.png) | ![Diagnostics](docs/screenshots/diagnostics.png) |

| History | Dark theme |
|---|---|
| ![History](docs/screenshots/history.png) | ![Dark theme](docs/screenshots/dashboard-dark.png) |

More images (devices, history diagnostics, settings, dark devices) are available in
[`docs/screenshots`](docs/screenshots).

## Technology stack

| Area | Technology |
|---|---|
| Language | Python 3.12+ |
| GUI | PySide6 (Qt 6), custom widgets, token-driven QSS theme |
| Storage | SQLite (WAL, `BEGIN IMMEDIATE`), SQLAlchemy 2.x, versioned migrations |
| Network probes | Scapy ARP (optional Npcap), OS `ping`/`arp` without `shell=True`, Windows `SendARP` candidate verification, TCP sockets |
| System info | psutil, Windows registry (`winreg`) for IP/gateway/DNS — no PowerShell process is spawned |
| Charts | PyQtGraph |
| Topology | QGraphicsView / QGraphicsScene |
| Configuration | pydantic-settings + `settings` table |
| Quality | pytest, pytest-qt, coverage.py, Ruff, mypy (strict), Bandit, pip-audit |
| Packaging | PyInstaller (onedir), Pillow for icon generation only |

Pinned runtime dependencies are in [`requirements.txt`](requirements.txt); development tools in
[`requirements-dev.txt`](requirements-dev.txt).

## Run from source

Requirements: Windows 10/11 x64 and Python 3.12+ (verified on 3.12.10). [Npcap](https://npcap.com/) is
optional and recommended for the real ARP mode; without it ICMP fallback is used.

```powershell
git clone <your-repository-url> NetWatch
cd NetWatch
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python main.py
```

Runtime data is stored in `%LOCALAPPDATA%\NetWatch` (`netwatch.db`, `logs\netwatch.log`). Override the
directory with `NETWATCH_DATA_DIR`; other `AppConfig` fields use the `NETWATCH_` environment prefix
(e.g. `NETWATCH_SCAN_MAX_HOSTS`, `NETWATCH_LOG_LEVEL`).

## Windows build

```powershell
python scripts/build.py --smoke-test --archive --installer
```

Release assets are published on the [Releases](https://github.com/Memovoff/NetWatch/releases) page:

- `NetWatch-Setup-1.0.0.exe` — Windows x64 installer (recommended): per-user install without
  administrator rights, Start Menu and optional desktop shortcuts, standard uninstaller; user data
  in `%LOCALAPPDATA%\NetWatch` is preserved on uninstall;
- `NetWatch-1.0.0-windows-x64.zip` — portable archive (unpack and run `NetWatch\NetWatch.exe`).

Build outputs:

- `dist/NetWatch/NetWatch.exe` — self-contained onedir build (no installed Python required);
- `dist/NetWatch-1.0.0-windows-x64.zip` — release archive;
- `dist/NetWatch-Setup-1.0.0.exe` — Inno Setup installer (built from `scripts/installer.iss`; requires
  Inno Setup 6 / `ISCC.exe`).

The build script generates the icon, runs PyInstaller, bundles `resources/databases/oui.csv`, and runs
a launch smoke test (process stays alive, database and log are created). Update the local OUI database
manually with `python scripts/update_oui.py` (HTTPS only).

## Verification

```powershell
python -m ruff format --check .
python -m ruff check .
python -m mypy app core database models services ui main.py scripts/update_oui.py
python -m bandit -q -c pyproject.toml -r app core database models services ui main.py scripts
python -m pip_audit -r requirements.txt
python -m pytest --cov --cov-report=term-missing
```

Status after the 1.0.0 post-release fixes (Windows 11 x64, Python 3.12.10): **228 tests passing**,
~**89%** line coverage; Ruff and mypy (strict, 65 files) clean; Bandit clean; no known
vulnerabilities reported by pip-audit for runtime requirements; the PyInstaller build and launch
smoke test passed, and the `NetWatch-Setup-1.0.0.exe` installer (55.8 MB) was built and verified by
a silent install → launch → uninstall cycle. Network tests use isolated probe doubles and never contact real networks. Added
tests cover the transparent proxy/VPN guard, ARP-table candidates and `SendARP`, and adaptive
layout/wrapping regressions. Measured on the development machine: registry interface discovery takes
~37 ms on the first call and ~0.01 ms cached (previously PowerShell `Get-NetIPConfiguration` took
~7.5 s and froze the UI); page switches take 8–65 ms; a real `/24` fast scan without Npcap takes
~8 s; an extended scan behind a transparent proxy performs no TCP probes and creates no fake devices.
See [docs/AUDIT.md](docs/AUDIT.md) for scope, method and residual risks.

## Architecture

```text
app/        configuration, bootstrap, dependency container (AppContext)
core/       interfaces, ranges, probes, scanner, diagnostics, OUI, topology layout
models/     domain enums and dataclasses
database/   SQLAlchemy models, connection, migrations, repositories
services/   scanning, monitoring, diagnostics, history, export, preferences
ui/         main window, navigation, pages, components, theme tokens
resources/  OUI database, application icons
tests/      unit, service and GUI tests
scripts/    build, icon generation, OUI update
```

- Long-running work runs off the GUI thread via `QThreadPool`/`ThreadPoolExecutor`; scanning and
  monitoring cycles are mutually exclusive; cancellation uses `threading.Event`.
- Every worker thread uses its own SQLAlchemy session. SQLite runs in WAL mode with `BEGIN IMMEDIATE`
  to avoid snapshot-upgrade errors under concurrency.
- Device identity is based on the normalized MAC address when available (IP fallback otherwise, merged
  later when a MAC is learned). User edits are preserved across rescans.
- See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for details (Russian).

## Security and responsible use

- No password guessing, exploit execution, stealth scanning, traffic content collection or remote
  device control.
- User-selected ranges only; explicit confirmation and permission checkbox; bounded address counts,
  ports, concurrency and timeouts.
- No telemetry or external data transfer: network requests go only to targets you choose and the DNS
  resolvers configured in Windows; the only download scenario is the manual HTTPS OUI update script,
  which is not part of the runtime application.
- System utilities (`ping.exe`, `arp.exe`) are invoked with argument lists, `shell=False`, fixed
  executable names and timeouts; user input is never interpolated into commands. Interface
  parameters are read directly from the Windows registry (`winreg`) without spawning PowerShell;
  `SendARP` is called only for ARP-table candidates in the local subnet (at most 48 per scan).
  Transparent-proxy detection uses only control TCP connections to reserved TEST-NET (RFC 5737)
  addresses with no data sent.
- Untrusted strings are rendered as plain text (`QLabel` PlainText) and escaped in tooltips.
- See [SECURITY.md](SECURITY.md) and [docs/AUDIT.md](docs/AUDIT.md).

## Known limitations

- IPv4 only; IPv6 is not supported.
- Full ARP scanning requires Npcap; without it ICMP plus the OS ARP table with point `SendARP`
  verification of candidates is used. A device that ignores ICMP and is not yet present in the OS
  ARP table may be missed until traffic is exchanged with it.
- In an environment where a transparent proxy/VPN intercepts TCP, TCP discovery and TCP diagnostics
  are disabled with a warning; results then rely on ICMP and ARP.
- Device type inference is a conservative heuristic and is labeled as a guess in the UI.
- UI is Russian-only in 1.0.0; English localization is planned.
- Monitoring auto-discovery is limited to the last completed range of up to 256 addresses.
- The DNS server check uses TCP/53; behind a transparent proxy it returns a proxy/VPN warning. Use
  domain resolution for the final conclusion.
- Tested on Windows 11 x64; Windows 10 and a clean VM without Python need separate verification.
- No tray icon, autostart or Windows service.

## Roadmap

English localization, network profiles and comparison, extended analytics and monitoring rules,
system tray/autostart/notifications, PDF reports, richer topology, IPv6 and additional name discovery
methods under the same safety constraints.

## Documentation

- [README.md](README.md) — Russian README
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — architecture and design decisions (RU)
- [docs/AUDIT.md](docs/AUDIT.md) — security and quality audit report (RU)
- [CHANGELOG.md](CHANGELOG.md) — release history (RU)
- [CONTRIBUTING.md](CONTRIBUTING.md) — contribution rules (RU)
- [SECURITY.md](SECURITY.md) — vulnerability disclosure policy (RU)
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) — third-party components and data

## License

MIT — see [LICENSE](LICENSE). Third-party components and data are described in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
