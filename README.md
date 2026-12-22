# Vektor OBD — Phases 1 to 5

> **User manual with screenshots:** [docs/manual/MANUAL.en.md](docs/manual/MANUAL.en.md)
> (also in [Spanish](docs/manual/MANUAL.md) and [Portuguese](docs/manual/MANUAL.pt.md)) ·
> **Android app:** [android/README.md](android/README.md)

<p align="center"><img src="assets/vektor-obd-logo.svg" alt="Vektor OBD — Telemetry // AI" height="80"></p>

OBD-II communication core for the **vLinker FS USB** adapter on Ubuntu: its own serial layer
(no opaque OBD libraries), ELM327 initialization, ISO-TP assembly (11/29-bit CAN), dynamic PID
discovery, VIN + NHTSA vPIC with an offline cache, a cascading odometer, diagnostics (DTCs, readiness,
freeze frame), telemetry logging to SQLite and an optional Claude API key.
Phase 4 adds extended DIDs per profile, a CAN monitor, a per-vehicle knowledge base and
before/after session comparison. Phase 5 (at the end) brings the official icon/logo, the
Ubuntu launcher and a multi-provider copilot: **Claude, DeepSeek or Kimi**.

## File tree

```
vektor-obd/
├── pyproject.toml
├── requirements.txt
├── README.md
└── src/                         # installed as the `vektor_obd` package
    ├── __init__.py
    ├── __main__.py              # python -m src  /  python -m vektor_obd
    ├── config.py                # baud rate (115200), timeouts, logger intervals, SQLite path
    ├── cli.py                   # scan, info, pids, dtcs, monitor, odometer, config, ports, sessions
    ├── models/
    │   ├── diagnostics.py       # DerivedMetrics, TelemetrySnapshot, DiagnosticCard, ChatMessage, OfflinePromptJob
    │   ├── vehicle.py           # ProtocolInfo, ECUCapabilities, VehicleProfile, OdometerReading
    │   └── telemetry.py         # PIDReading, DTCCode, FreezeFrame, ReadinessStatus, SessionRecord
    ├── obd/
    │   ├── transport.py         # thread-safe pyserial, '>' prompt, port detection, dialout/brltty errors
    │   ├── mock_transport.py    # vLinker FS simulator + sedan-i4-map and suv-v6-maf profiles
    │   ├── protocol.py          # ELM327: ATZ/ATE0/ATL0/ATS1/ATH1/ATSP0/ATRV/ATDP + parser + ISO-TP
    │   ├── discovery.py         # 0100→01C0 bitmap chain + 0900, VIN reading
    │   └── decoders.py          # Mode 01/02/03/07/0A/09, readiness, VIN (with check digit)
    ├── analytics/               # Phase 2
    │   ├── derived_metrics.py   # fuel trims idle vs. load, voltages, thermal, loop, min/max/avg/p95
    │   └── snapshot_builder.py  # compact TelemetrySnapshot (anonymized VIN, supported vs. missing PIDs)
    ├── ai/                      # Phase 2
    │   ├── prompts.py           # diagnostic system prompt + DiagnosticCard JSON Schema
    │   ├── claude_client.py     # Claude with streaming, history in SQLite, --mock-ai mode
    │   └── offline_queue.py     # persistent queue of questions asked without internet
    ├── services/
    │   ├── settings_service.py  # anthropic_api_key: keyring → SQLite fallback; is_ai_enabled()
    │   ├── vin_decoder.py       # NHTSA vPIC + vin_cache
    │   ├── odometer.py          # 01A6 → estimate (0131 + calibrated base, re-anchored after clearing)
    │   ├── diagnostics.py       # readiness, DTCs from every ECU, freeze frame
    │   └── session_logger.py    # sampling thread + writer thread with a Queue, parked/driving modes
    └── storage/
        └── database.py          # SQLite schema (WAL) and thread-safe repository
```

## SQLite schema

| Table | Main columns | Use |
|---|---|---|
| `settings` | `key` PK, `value`, `updated_at` | Settings; fallback for `anthropic_api_key` when there is no keyring |
| `vehicles` | `vin` PK, `year`, `make`, `model`, `trim`, `displacement_l`, `cylinders`, `fuel_type`, `protocol`, `supported_pids_json`, `odometer_base_km`, `last_distance_since_clear_km` | Profile per VIN and discovered capabilities |
| `vin_cache` | `vin` PK, `decoded_json`, `raw_json`, `error_code`, `fetched_at` | NHTSA response: 100% offline identification after the first time |
| `sessions` | `id` PK, `vin` FK, `mode` (`parked`/`driving`), `started_at`, `ended_at`, `end_reason`, `sample_count`, `protocol`, `adapter_voltage` | One row per recording |
| `telemetry_samples` | `id` PK, `session_id` FK, `ts`, `key` (`010C`, `ATRV`…), `name`, `value`, `unit` | Long format, index `(session_id, key, ts)` |
| `dtc_events` | `id` PK, `session_id` FK, `vin` FK, `ts`, `code`, `kind` (`stored`/`pending`/`permanent`), `description`, `ecu`, `mil_on` | Code history |

`end_reason` can be `user`, `duration`, `engine_off`, `ecu_unreachable`, `usb_disconnected`,
`transport_error`, `error` or `interrupted` (orphaned sessions closed on the next start).

The database lives in `~/.local/share/vektor-obd/vektor.db` (permissions `0600`). Change it with `--db` or `VEKTOR_DB`.

## Installation

```bash
cd vektor-obd
python3 -m venv .venv
.venv/bin/pip install -e .
```

That provides the `.venv/bin/vektor-obd` command. Without installing, `python -m src <command>` also works
from the repo root (with the dependencies from `requirements.txt` installed).

## Installers for Linux, Windows and macOS

The installers bundle Python, Qt and the public data (OBDex and NHTSA TSBs): users don't need to
install anything else.

| System | File | Built with |
|---|---|---|
| Linux (Ubuntu 24.04+) | `vektor-obd_<version>_amd64.deb` | `packaging/build_deb.sh` |
| Windows 10/11 x64 | `vektor-obd-<version>-windows-x64-setup.exe` | `packaging/build_windows.ps1` (Inno Setup 6) |
| macOS (Apple Silicon) | `vektor-obd-<version>-macos-arm64.dmg` | `packaging/build_macos.sh` |

Each script only works on its own system (PyInstaller does not cross-compile). That is why all three are
built on **GitHub Actions** (`.github/workflows/build.yml`):

1. Push the project to a GitHub repository (it can be private).
2. **Test run:** *Actions* tab → *Installers* → *Run workflow*. When it finishes, the three installers
   appear as artifacts of that run.
3. **Publish a version:** bump `version` in `pyproject.toml`, commit and push a matching tag:
   `git tag v0.2.0 && git push origin main v0.2.0`. This creates a *Release* with the three installers and
   `SHA256SUMS.txt`; the download link is the repository's Releases page.

The `data/` folder is not versioned (the `.zip` files and `all.min.json` weigh ~100 MB): the workflow downloads
them from OBDex and NHTSA before building and caches them. On each system the workflow also runs the tests; on
Windows and macOS they report but don't block the installer (check the "Tests" step if it shows yellow).

To build only the Linux one on this machine:

```bash
.venv/bin/pip install pyinstaller pillow   # once
packaging/build_deb.sh                     # → dist/vektor-obd_<version>_amd64.deb (~165 MB)
```

Details:
- Files: `packaging/entry.py` (with no arguments it opens the window), `packaging/vektor-obd.spec` (PyInstaller,
  folder mode, shared by all three), `packaging/make_icons.py` and `packaging/windows/vektor-obd.iss`.
  The output goes to `build/` and `dist/` (ignored by git).
- **Linux:** installs into `/opt/vektor-obd`, the `vektor-obd` and `vektor` commands into `/usr/bin`, and the menu
  icon. Built on Ubuntu 24.04, it works on Ubuntu 24.04 or newer (and Mint 22, Pop!_OS 24.04…).
- **Windows:** installs per user without asking for administrator rights; creates the Start menu shortcut (and a
  desktop one if ticked). Besides the window it ships `vektor.exe` to use the CLI from a terminal.
  The vLinker port shows up as `COM3`, `COM4`…; if it doesn't, the USB-serial chip driver is missing.
- **macOS:** drag *Vektor OBD* into *Applications*. The port is `/dev/cu.usbserial-…`. Apple Silicon only
  (M1 or later); for an Intel Mac it has to be built on an Intel Mac.
- **Not code-signed:** Windows shows "Windows protected your PC" (*More info → Run anyway*) and macOS won't
  open it the first time (*System Settings → Privacy & Security → Open Anyway*). Removing those warnings
  requires a Windows code-signing certificate and an Apple developer account (USD 99/year).
- **User data** (database, photos, profiles), which uninstalling does not delete:
  Linux `~/.local/share/vektor-obd` and `~/.config/vektor-obd`; Windows `%LOCALAPPDATA%\vektor-obd` and
  `%APPDATA%\vektor-obd`; macOS `~/Library/Application Support/vektor-obd`.

## Ubuntu setup

**1. Serial port permissions (`dialout` group).**

```bash
sudo usermod -aG dialout $USER
```

Log out and back in. Check with `groups` that `dialout` is listed.

**2. brltty.** On Ubuntu, the braille display service grabs USB-serial adapters and
`/dev/ttyUSB0` appears and disappears. If you don't use a braille display:

```bash
sudo systemctl mask brltty-udev.service
```

```bash
sudo apt remove brltty
```

**3. Optional udev rule to get `/dev/vlinker`.** Find the VID/PID with `lsusb`
(FTDI is usually `0403:6001`; CH340 is `1a86:7523`) and create `/etc/udev/rules.d/99-vlinker.rules`:

```
SUBSYSTEM=="tty", ATTRS{idVendor}=="0403", ATTRS{idProduct}=="6001", SYMLINK+="vlinker", MODE="0660", GROUP="dialout"
```

```bash
sudo udevadm control --reload-rules && sudo udevadm trigger
```

Vektor OBD looks for ports in this order: `/dev/vlinker` → `/dev/serial/by-id/*vlinker*` →
known USB bridges → `/dev/ttyUSB*` → `/dev/ttyACM*`. To force one, use `--port`.

## Test commands with the simulator (`--mock`)

Profiles: `sedan-i4-map` (default: 2.0 I4 with MAP, 11-bit CAN, no 01A6, no DTCs) and
`suv-v6-maf` (3.5 V6 with MAF, Bank 1/2, oil temperature, 01A6, 29-bit CAN with two ECUs,
MIL on with P0171/P0174, P0442 pending and a freeze frame).

```bash
vektor-obd scan --mock
```

```bash
vektor-obd scan --mock suv-v6-maf
```

```bash
vektor-obd info --mock suv-v6-maf
```

```bash
vektor-obd pids --mock
```

```bash
vektor-obd dtcs --mock suv-v6-maf
```

```bash
vektor-obd odometer --mock --calibrate 61500
```

```bash
vektor-obd monitor --mock suv-v6-maf --mode driving --duration 30
```

Simulate the USB being unplugged or the engine turning off after 10 s (the session closes without errors):

```bash
vektor-obd monitor --mock --mode driving --mock-fault usb --mock-fault-after 10
```

```bash
vektor-obd monitor --mock suv-v6-maf --mode parked --mock-fault engine-off --mock-fault-after 10
```

```bash
vektor-obd sessions
```

## Commands with the real vLinker FS

With the ignition ON (or the engine running):

```bash
vektor-obd ports
```

```bash
vektor-obd scan
```

```bash
vektor-obd scan --port /dev/ttyUSB0 -v
```

```bash
vektor-obd dtcs
```

```bash
vektor-obd monitor --mode driving
```

`-v` shows every serial exchange (`TX 010C RX '7E8 04 41 0C 1A F8'`), useful to look into
problems with a specific ECU. Without an internet connection, `--offline` uses only the VIN cache.

## Claude API key (optional)

```bash
vektor-obd config --set-claude-key
```

(asks for the key without showing it on screen)

```bash
vektor-obd config --status
```

```bash
vektor-obd config --clear-claude-key
```

It is stored in the system keyring (Secret Service / GNOME Keyring). If no backend is
available (SSH, a headless server), it is stored in the SQLite `settings` table, in a
file with `0600` permissions. Without a key, `SettingsService.is_ai_enabled()` returns `False` and nothing in
the OBD-II side depends on it.

## Design notes

- The interpreter always runs with `ATH1` and `ATS1` to identify the responding ECU
  (`7E8`, `7E9`, `18DAF110`…) and see the ISO-TP PCI. The parser also understands the header-less
  format (`014` / `0:` / `1:`) and the pre-CAN protocols (J1850 / ISO 9141 / KWP).
- The bitmap chain goes up to `01C0`: `01A0` is needed to discover the odometer (`01A6`).
- `monitor` only queries the PIDs the vehicle announced. If a PID returns `NO DATA` 3 times in a row while
  the others still answer, it stops being queried. If 4 full cycles fail, the session closes
  as `engine_off`.

---

# Phase 2 — Derived metrics and a diagnostic copilot with Claude

## New SQLite tables (schema v2, automatic migration)

| Table | Main columns | Use |
|---|---|---|
| `ai_conversations` | `id` PK, `session_id` FK, `vin`, `model`, `title`, `snapshot_json`, `card_json`, `created_at`, `updated_at` | One conversation per analysis; stores the snapshot sent and the validated card |
| `ai_messages` | `id` PK, `conversation_id` FK, `role` (`user`/`assistant`), `kind` (`analysis_request`/`analysis`/`question`/`answer`), `text`, `content_json`, `input_tokens`, `output_tokens`, `created_at` | History. `content_json` keeps the exact API blocks so follow-up questions resend them unchanged |
| `ai_offline_queue` | `id` PK, `kind` (`analyze`/`chat`), `status` (`pending`/`processing`/`done`/`failed`), `session_id`, `conversation_id`, `question`, `snapshot_json`, `attempts`, `last_error`, `created_at`, `processed_at`, `result_conversation_id` | Questions asked without internet, with the snapshot frozen at the time of the question |

`sessions` also gains a `diagnostic_json` column: `monitor` stores the readiness and freeze frame there
when it starts, so a later snapshot of that session includes them.

## `TelemetrySnapshot` structure

```
TelemetrySnapshot
├── schema_version, generated_at
├── vehicle        vin (anonymized: 5FNYF6H51KB******), year, make, model, trim, engine,
│                  fuel_type, odometer_km, odometer_source (ecu | estimated)
├── capture        source (session | live), session_id, mode (parked | driving),
│                  duration_s, analyzed_window_s, protocol, sample_count
├── capabilities   air_metering, has_bank2,
│                  supported_pids      {"010C": "Engine RPM", ...}  ← only what the car announced
│                  missing_key_sensors ["015C Engine oil temperature", "0110 MAF (not fitted: ...)"]
├── diagnostics    mil_on, dtcs [{code, kind, description}], freeze_frame {trigger, ...},
│                  monitors_ready, monitors_incomplete
└── metrics        DerivedMetrics
    ├── fuel         banks [{bank, stft_avg, ltft_avg, total_avg, total_idle, total_load, n}],
    │                bank_delta, pattern (vacuum_leak_suspected | fuel_delivery_suspected |
    │                lean_overall | rich_overall | within_spec | insufficient_data)
    ├── electrical   rest_voltage, running_voltage, min_voltage, cranking_dip_detected,
    │                charging_status (ok | undercharging | overcharging | engine_off)
    ├── thermal      ect_start, ect_max, ect_sustained, time_to_operating_s, oil_temp_max, iat_avg
    ├── fuel_loop    source (pid_0103 | inferred), closed_loop_pct, time_to_closed_loop_s
    ├── pid_stats    [{key, name, unit, n, min, max, avg, p95}]
    └── findings     objective findings as text
```

It is serialized without spaces, null values or empty lists. A 75 s V6 session takes
about 7.7 KB, some 1,900 tokens.

**Metric criteria.** Idle is RPM < 1000 and speed 0. Under load is load > 40 % or
RPM > 2000. Undercharging is below 13.2 V with the engine running and overcharging above
15.0 V. Operating temperature is ECT ≥ 80 °C. If the car doesn't support a PID, the matching
metric stays empty and is not estimated.

## Claude's output: `DiagnosticCard`

`summary`, `severity`, `safe_to_drive`, `probable_causes[]` (with `probability_pct` and a
rationale), `measured_evidence[]`, `missing_data[]` and `physical_tests[]` (procedure,
expected result and tools). The API forces the response to match the JSON Schema
(`output_config.format`), and it is also validated with Pydantic. Follow-up questions are
answered in Markdown.

API call details:

- Model `claude-opus-5-5`, with `effort: high`.
- Streaming, with `max_tokens` of 64,000.
- The system prompt is static, so it can be cached with `cache_control`.
- Server-side fallback (`fallbacks: "default"`): if a safety classifier
  rejects the request by mistake, the API retries it on another model within the same call.
  To remove it, delete `betas` and `fallbacks` in `ClaudeClient._complete`.

## Activation rule

`analyze`, `chat` and `queue --flush` first call `SettingsService.is_ai_enabled()`. Without a
key, they show a notice with the command to set one and exit with code 0, without a traceback.
`analyze` still shows the computed metrics. `--mock-ai` needs no key and spends no tokens.
The `vektor` command is an alias of `vektor-obd`.

## Examples

**Record a simulated session (V6 with a vacuum leak) and build its JSON snapshot:**

```bash
vektor monitor --mock suv-v6-maf --mode driving --duration 75
```

```bash
vektor snapshot --session last --pretty
```

```bash
vektor snapshot --session last -o snapshot.json
```

```bash
vektor metrics --session last --window 60
```

Live window without recording first (records N seconds and analyzes that window):

```bash
vektor metrics --mock suv-v6-maf --live 45 --mode driving
```

**Diagnosis with `--mock-ai` (no key, no tokens):**

```bash
vektor analyze --session last --mock-ai -q "Rough idle when cold"
```

```bash
vektor chat --session last --mock-ai -q "Could it be the PCV valve?"
```

```bash
vektor chat --list
```

**Diagnosis with the real API:**

```bash
vektor config --set-claude-key
```

```bash
vektor analyze --session last -q "Check engine light comes on at highway speed"
```

```bash
vektor chat --conversation 1
```

With the real vLinker connected:

```bash
vektor analyze --live 60 --mode driving
```

**Without internet, the question goes to the queue and is processed later:**

```bash
vektor analyze --session last --mock-ai --simulate-offline -q "Smells like gasoline"
```

```bash
vektor chat --conversation 1 --mock-ai --simulate-offline -q "What about the brake booster?"
```

```bash
vektor queue --list
```

```bash
vektor queue --flush --mock-ai
```

With the real API no flag is needed: if the network or DNS fails or there is a timeout
(`APIConnectionError`), or the API returns a 5xx, the question is queued automatically. Once the
connection is back, `vektor queue --flush` processes it. If there is still no network while processing,
it stops without losing jobs. If the API returns any other error, the job is retried
up to 3 times and then marked `failed`.

---

# Phase 3 — Desktop app (PySide6 + pyqtgraph)

## Why PySide6 + pyqtgraph and not FastAPI + PyWebView

- **Everything is Python in a single process.** The UI calls `SessionLogger`, `DiagnosticsService`,
  `snapshot_from_session` and `DiagnosticCopilot` directly. There is no local HTTP API to maintain, no
  serializing every reading, and no two builds (backend and frontend).
- **The charts keep up with real rates.** pyqtgraph draws thousands of points per series at 5 Hz with
  very little CPU. With Canvas or SVG in a WebView, driving mode (4 Hz × ~30 PIDs) gets heavy.
- **The concurrency already fits.** Phases 1 and 2 use threads and the app uses them as they are.
- **It works on stock Ubuntu** (Wayland/X11, dark theme, Secret Service keyring). The same code
  runs on Windows and macOS.

The downside is that the Stitch design can't be reused as HTML/Tailwind: it was turned into tokens in
`ui/theme.py` (colors, typography, states) and a QSS style sheet.

### What runs on each thread (the UI never blocks)

| Thread | What it does |
|---|---|
| GUI (Qt) | Widgets only. Receives data through queued signals and a buffer that a QTimer drains at 5 Hz |
| `vektor-obd-ctl` | A single serialized thread to connect, initialize the ELM327, identify the VIN/NHTSA, read DTCs and the freeze frame, switch modes and calibrate |
| `vektor-poller` / `vektor-writer` | Phase 1's `SessionLogger`: samples the supported PIDs and writes to SQLite in batches |
| `vektor-task-*` | Claude (streaming), heavy SQLite queries, snapshots and the offline queue |

Worker threads never touch widgets: they hand data over with `StateBridge.post()` or
`push_reading()` (`ui/state_bridge.py`). In testing, `connect_adapter()` returned in ~1 ms
even though the port didn't exist.

## Phase 3 tree

```
src/
├── cli.py                         # + `ui` subcommand
├── services/
│   ├── session_logger.py          # + persist=False: live sampling without recording
│   └── vehicle_session.py         # vehicle identification (shared by the CLI and the UI)
├── storage/database.py            # schema v3: session_markers table (+ add_marker/get_markers)
└── ui/
    ├── app.py                     # MainWindow, navigation, signal wiring, run_app()
    ├── theme.py                   # Design System tokens, fonts, dark QSS, traffic-light colors
    ├── state_bridge.py            # StateBridge, TaskRunner, ObdController, AlertEngine, UiPreferences
    ├── assets/fonts/              # (optional) Archivo and Spline Sans Mono .ttf files
    ├── views/
    │   ├── parked_view.py         # KPIs, multi-scale charts, DTCs, freeze frame, monitors
    │   ├── driving_view.py        # large readouts, REC, threshold alerts, Drop Marker
    │   ├── sessions_view.py       # history, playback with a cursor, comparison, export
    │   └── settings_view.py       # port, base odometer, privacy, alerts, API key, queue
    └── widgets/
        ├── common.py              # Badge, Card, KpiCard, StatusDot
        ├── header_bar.py          # vLinker FS status, vehicle, odometer, mode, Capture & Ask AI
        ├── multi_series_plot.py   # stacked panels with their own Y axis per quantity
        ├── dtc_readiness_panel.py # Active/Pending/Permanent DTCs, freeze frame, monitors
        └── claude_copilot_panel.py# streaming chat, structured card, no-key state
```

## Install and launch

```bash
cd vektor-obd && .venv/bin/pip install -e .
```

With the simulator, no car and no API key:

```bash
.venv/bin/vektor ui --mock suv-v6-maf
```

With the simulator and the simulated copilot, spending no tokens:

```bash
.venv/bin/vektor ui --mock suv-v6-maf --mock-ai
```

The `python -m src.cli` form also works from the project root:

```bash
.venv/bin/python -m src.cli ui --mock --mock-ai
```

With the **real vLinker FS**: plug it in, turn the ignition or the engine on and run the following. Without
`--port`, the app connects when you press **Connect** and auto-detects `/dev/vlinker`, `/dev/ttyUSB*` or
`/dev/ttyACM*`.

```bash
.venv/bin/vektor ui
```

```bash
.venv/bin/vektor ui --port /dev/ttyUSB0
```

To test the USB being cut mid-recording:

```bash
.venv/bin/vektor ui --mock --mock-fault usb --mock-fault-after 40 --mode driving
```

To test the offline queue from the UI:

```bash
.venv/bin/vektor ui --mock --mock-ai --simulate-offline
```

The `dialout` permission and ModemManager are set up just like in Phase 1, in the
"Ubuntu setup" section of this README.

**Optional fonts.** The app uses Archivo and Spline Sans Mono when available. Both come from
Google Fonts under the OFL license. Install them system-wide or copy their `.ttf` files to
`src/ui/assets/fonts/`. Otherwise it uses Ubuntu/Cantarell and Ubuntu Mono/DejaVu Sans Mono.

## What to try in each view

**Top bar**
- The vLinker FS status dot and port, the protocol (ATDP) and the live AT RV voltage.
- `Year Make Model Trim · engine` and the VIN.
- The odometer with a **01 A6 · ECU** badge (direct reading) or **Estimated** (base + 0131). The
  **✎ Edit** button saves the dashboard reading in km or miles.
- The **Parked / Diagnostics ↔ Driving / Blackbox Recorder** switch restarts sampling with each
  mode's rates (parked 2 s / 15 s, driving 0.25 s / 5 s).
- **Capture Snapshot & Ask AI** freezes the last 60 s (configurable), attaches the snapshot to the
  copilot and focuses the chat.

**Parked / Diagnostics** (Ctrl+1)
- The KPIs adapt to the vehicle. With `--mock sedan-i4-map`, *Total fuel trim B2* disappears (a
  single bank) and unsupported sensors show as `N/A`.
- Charts in separate panels: fuel trims (±25 %, guides at ±10 %), RPM, temperatures and voltage.
  Each bank's *Total* is computed as STFT + current LTFT.
- DTCs with **Active / Pending / Permanent** status and an **Active MIL** badge. The freeze frame has an
  *Explain with AI* button. Monitors show as **Ready / Incomplete / N/A**.
- **● Record to SQLite** turns the live view into a recorded session.

**Driving / Blackbox Recorder** (Ctrl+2)
- On entering it shows live sampling **without recording**. Recording starts only when you press
  **● Record**. The **REC** band then blinks with the session number, the duration and the
  samples written. If you were already recording in Parked, the recording carries on in the new mode.
- Six large readouts: RPM, speed, ECT, load, Total fuel trim and voltage.
- Threshold alerts, configurable in Settings: high ECT, voltage out of range with the engine
  running and a new DTC (03/07 are checked every 30 s). They show as a band that hides itself after
  8 s, with a short beep. They never open a modal dialog.
- **⚑ Drop Marker** saves a timestamped note in `session_markers` (chips: *climbing under load*,
  *idle with A/C*, *stumble on acceleration*…). They show up in Sessions.
- If the USB disconnects or the engine turns off, the session is closed in SQLite with its reason
  (`usb_disconnected`, `engine_off`) and an alert appears.

**Sessions** (Ctrl+3)
- Picking a session shows the same multi-scale charts, with the markers as amber lines.
- **▶ Play** at 1×/4×/16×/60×, or drag the cursor: the table shows each PID's value
  at that moment. Double-click a marker to jump to it.
- **Compare with** overlays another session as a dotted line, aligned at t = 0.
- **Analyze session with Claude** attaches the snapshot of the whole session. **Export JSON
  snapshot** saves the file.

**Settings** (Ctrl+4)
- Port: auto-detection, the list of detected ports or the simulator profiles. Also the
  baud rate and the option to skip NHTSA.
- Base odometer in km or miles: recalibrates the estimate with 0131.
- Anonymize VIN (on by default) and the snapshot window.
- Alert thresholds and sound.
- Claude API key: save (in the keyring) or delete, with confirmation.
- Offline queue: see the jobs, **Sync now** or **Empty queue**, with confirmation.

**Claude copilot** (right panel)
- **Without an API key:** the chat and *Send* are disabled, with a notice and a **Go to
  Settings** button. OBD and recording keep working the same. Once the key is saved, the panel
  turns on without restarting the app.
- **With a key or with `--mock-ai`:** the attached snapshot card and the *Analyze Fuel Trims*,
  *Explain Freeze Frame* and *Pre-Purchase Check* chips. While the structured card is generated you see
  the summary and how many causes it has so far. At the end come the causes with a % bar, the measured
  evidence, the missing data and the physical tests. Follow-up questions are shown in
  Markdown as they arrive.
- **Offline:** the question stays in the queue (amber notice with the job number) and is sent with
  *Sync queue*.

Screenshots (V6 simulator + `--mock-ai`): `docs/screenshots/parked.png`, `driving.png`, `copilot.png`,
`sessions.png`, `settings.png` and `parked-sedan-sin-key.png` (sedan, AI disabled).

# Phase 4 — Extended DIDs, CAN monitor, per-vehicle knowledge and session comparison

## SQLite schema v4 (automatic migration from v3)

When the database opens, `Database` applies `SCHEMA_V4_SQL` and raises `PRAGMA user_version` to 4. The earlier
tables don't change.

```sql
-- Every Mode 22/21 reading: ok, NRC, NO DATA, error or disabled (the "why not" is never lost).
CREATE TABLE extended_readings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER REFERENCES sessions(id) ON DELETE CASCADE,   -- NULL = one-off reading
    vin TEXT, ts TEXT NOT NULL, profile TEXT NOT NULL, module TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT '22', did TEXT NOT NULL, key TEXT NOT NULL, name TEXT NOT NULL,
    value REAL, unit TEXT NOT NULL DEFAULT '', raw_hex TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('ok','nrc','no_data','error','disabled')),
    detail TEXT                                                        -- e.g. "7F 22 31 · requestOutOfRange"
);
CREATE INDEX idx_ext_session ON extended_readings(session_id, key, ts);
CREATE INDEX idx_ext_vin     ON extended_readings(vin, key, ts);

-- Notes, measurements, procedures, local files and NHTSA bulletins per VIN or per family.
CREATE TABLE vehicle_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vin TEXT, year INTEGER, make TEXT, model TEXT, engine TEXT,
    category TEXT NOT NULL CHECK (category IN
             ('note','measurement','procedure','repair','pinout','file','bulletin')),
    title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '', value REAL, unit TEXT, file_path TEXT,
    source TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('user','nhtsa')), source_ref TEXT,
    tags TEXT NOT NULL DEFAULT '', pinned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    CHECK (vin IS NOT NULL OR (make IS NOT NULL AND model IS NOT NULL))
);
CREATE INDEX idx_notes_vin ON vehicle_notes(vin);
CREATE INDEX idx_notes_vehicle ON vehicle_notes(make, model, year);
CREATE UNIQUE INDEX idx_notes_nhtsa ON vehicle_notes(source_ref, make, model, year) WHERE source = 'nhtsa';
CREATE VIRTUAL TABLE vehicle_notes_fts USING fts5(            -- accent-insensitive search: "valvula" ≈ "válvula"
    title, body, tags, content='vehicle_notes', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2');
-- + vehicle_notes_ai / _ad / _au triggers that keep the FTS index in sync

-- CAN monitor captures (summary + frames).
CREATE TABLE can_captures (
    id INTEGER PRIMARY KEY AUTOINCREMENT, vin TEXT,
    session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    started_at TEXT NOT NULL, ended_at TEXT NOT NULL, protocol TEXT,
    filter_desc TEXT NOT NULL DEFAULT '', frame_count INTEGER NOT NULL DEFAULT 0,
    dropped_count INTEGER NOT NULL DEFAULT 0, buffer_full_events INTEGER NOT NULL DEFAULT 0,
    note TEXT, summary_json TEXT                               -- serialized CanCaptureSummary
);
CREATE TABLE can_frames (
    capture_id INTEGER NOT NULL REFERENCES can_captures(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL, t_rel REAL NOT NULL, can_id TEXT NOT NULL, dlc INTEGER NOT NULL,
    data_hex TEXT NOT NULL, PRIMARY KEY (capture_id, seq)
) WITHOUT ROWID;
```

Valid DID readings taken during a session are also stored in `telemetry_samples` under the
key `X:<key>` (e.g. `X:atf_temp`). That way they appear in the charts, the comparison and the
snapshot without parallel tables. `compute_derived_metrics` ignores those keys.

## DID profile: full example

> **Shortcut: OBDb community profile.** In *Modules / DIDs → DID profile*, **Download OBDb profile for this model…** fetches the v3 signalset from [OBDb](https://github.com/OBDb) (`OBDb/<Make-Model>/signalsets/v3/default.json`), filters it by year and converts it to this format (`src/services/obdb_converter.py`). It is saved in `<data>/obdb/` and is never included in the repository or the installers. All its signals carry `source: obdb` and `verified: false`. License CC BY-SA 4.0: for a commercial product, OBDb asks you to write to `obdb@clutch.engineering` first.

Profiles are declarative YAML or JSON and are validated with Pydantic (`models/extended.py`). They are loaded
from two folders:

- `~/.config/vektor-obd/profiles/` (user; can be changed with `VEKTOR_PROFILES_DIR`);
- the repo's `profiles/` (bundled).

```yaml
schema_version: 1
name: simulador-suv-v6
description: Módulos ECM/TCM/IPC/BCM del simulador SUV 3.5 L V6 (CAN 29-bit)
author: Vektor OBD
source: Simulador interno (src/obd/mock_bus.py) — valores ficticios
vehicle_match:                       # all optional; scores VIN > model > make > year > engine
  vin_prefixes: ["5FNYF6H51KB054321"]
  can_bits: 29                       # DIDs with headers of another width are discarded as incompatible
modules:                             # tx_header → ATSH (29-bit: ATCP 18 + ATSH DA10F1); rx_header → ATCRA
  - {id: ECM, name: Motor (ECM),       tx_header: 18DA10F1, rx_header: 18DAF110}
  - {id: TCM, name: Transmisión (TCM), tx_header: 18DA18F1, rx_header: 18DAF118}
  - {id: IPC, name: Tablero (IPC),     tx_header: 18DA60F1, rx_header: 18DAF160}
  - {id: BCM, name: Carrocería (BCM),  tx_header: 18DA40F1, rx_header: 18DAF140}
dids:
  - key: atf_temp                    # → sample "X:atf_temp"
    name: Temperatura ATF
    did: "1101"                      # request 22 1101 → response 62 11 01 <data>
    target_module: TCM
    mode: "22"                       # "22" UDS (default) or "21" KWP2000
    start_byte: 0                    # A = first byte after the DID echo
    length: 1
    formula: "A - 40"                # A..H, N (big-endian integer), X (bytes) · s8 s16 u16 u24 u32 bit min max abs round
    unit: "°C"
    expected_min: -40
    expected_max: 110                # out of range → red in the UI and evidence for Claude
    rate: fast                       # fast: every cycle · slow: every slow_interval_s (default 10 s)
    category: transmision
  - {key: tcc_slip, name: Deslizamiento TCC, did: "1103", target_module: TCM,
     length: 2, formula: "s16(A, B)", unit: rpm, expected_min: -50, expected_max: 120}
  - {key: misfire_c3, name: Misfires cil. 3, did: "1203", target_module: ECM,
     length: 2, formula: "u16(A,B)", unit: cuentas, expected_max: 10, category: misfire}
  - key: ect_ecm
    name: Refrigerante (DID ECM)
    did: "1220"
    target_module: ECM
    formula: "A - 40"
    unit: "°C"
    mode01_pid: "05"                 # if the car already provides PID 05 in Mode 01 it is marked redundant
  - {key: bcm_battery, name: Batería según BCM, did: "0101", target_module: BCM, formula: "A / 10", unit: V}
```

The full file is `profiles/simulador-suv-v6.yaml` (its display names are in Spanish). There is an 11-bit JSON
equivalent in `profiles/simulador-sedan-i4.json`. For a real car, start from `profiles/templates/plantilla-uds.yaml`,
which is commented field by field and is not loaded automatically.

**Formula safety.** No free `eval` is used. The formula is parsed with `ast` and checked
against an allowlist (numbers, A–H/N/X, arithmetic and the listed functions). It is then compiled
and run without builtins. A profile with `__import__` or any other disallowed call doesn't load.

**Read-only.** Only services 0x22 and 0x21 exist. The manual console (`dids --raw` and the UI)
rejects 04, 10, 11, 14, 27, 28, 2E, 2F, 31, 34, 36, 3D and 85.

## How the UDS client works (`obd/uds_client.py`)

1. `UDSClient.read_dids` takes `transport.exclusive()`, the same RLock `SessionLogger` uses. That way
   a Mode 01 cycle and a Mode 22 cycle never interleave on the port.
2. Readings are grouped by module. For each module it sends `ATSH`, `ATCRA` and then each
   `22 xxxx`. The `7F 22 78` response (response pending) is waited for; any other `7F 22 nn` is
   logged with the NRC name.
3. In `finally` the functional header (`ATSH7DF`, or `ATCP18` + `ATSHDB33F1` on 29 bits),
   `ATCRA` and `ATAR` are restored, even after a timeout or an exception.
4. A DID with a permanent NRC (0x11, 0x12, 0x31, 0x33…) or 3 failures in a row becomes `disabled` for
   the session. The other DIDs carry on.
5. `ExtendedPoller` interleaves the DIDs into the logger: `fast` ones every cycle and `slow` ones every
   `slow_interval_s`. In a session it is used with `monitor --profile auto` or from the Modules tab.

## CAN monitor (`obd/can_sniffer.py`)

- **Filters.** `""` captures the whole bus. `7E8` uses ATCRA. A list `0C9,1A0,3E9` uses the smallest
  ATCF/ATCM mask covering those IDs, and software filters out the rest. A range `700-7FF` and a
  wildcard `7EX` or `18DAF1XX` use ATCRA with X.
- **Format.** It sets `ATCAF0 ATH1 ATS1 ATD1` and starts `ATMA`. Each line becomes a
  `CANFrame(t, can_id, dlc, data, delta_ms)`. The adapter leaves monitor mode when it receives any
  byte and answers with `>`.
- **Bounded memory.** Frames go into a `deque(maxlen=max_frames)` (20,000 by default) and the
  dropped ones are counted. Per-ID statistics (period, jitter with Welford, largest gap and
  changing bytes) are computed online. The UI doesn't get one signal per frame: a `QTimer` reads
  `view()` every 250 ms and paints at most 200 frames.
- **BUFFER FULL.** The vLinker's USB sustains about 380 fps. If the bus exceeds that, the adapter stops
  the monitor; `CANSniffer` logs it, resumes it (up to 20 times) and reports it as an anomaly.
- At the end it restores `ATCAF1 ATD0 ATCRA ATAR` and the logger resumes OBD sampling.
- **Export.** CSV (`t_rel,can_id,dlc,data_hex,delta_ms`) or `candump -l`
  (`(epoch) can0 7E8#0441…`), which can-utils, SavvyCAN and cantools open.

## Knowledge base (`services/knowledge_base.py`)

- **Scope.** A note is tied to the VIN (`--scope vin`) or to the year/make/model family
  (`--scope model`). Either way, lookups use both the VIN and the family.
- **Content.** Notes, measurements with value and unit, procedures, repairs, pinouts and
  files. For a file the path is stored; if it is a text file, its first 20 kB are indexed.
- **Recalls.** Public recalls are downloaded from `api.nhtsa.gov/recalls/recallsByVehicle` and
  deduplicated by campaign number.
- **Selector for Claude** (`relevant_context`), in this order:
  1. hand-picked notes;
  2. pinned notes;
  3. FTS5 matches with the DTCs and the trim pattern (e.g. P0171 → "vacuum", "PCV", "MAF");
  4. recent repairs and measurements.

  The cap is 8 notes and 3,500 characters, and the VIN is masked if anonymization is on.
- **What it doesn't do.** It doesn't scrape websites or copy protected commercial databases (Alldata,
  Mitchell, Identifix…), and it doesn't fine-tune. It only uses what the technician writes and NHTSA's
  public API. NHTSA doesn't publish a TSB API; TSBs are stored as a note or your own file with
  `--category bulletin`.

## Session comparator (`services/session_comparator.py`)

Per bank it computes:

- total fuel trim (STFT+LTFT) on average, at idle and under load;
- LTFT at idle and under load;
- the idle−load difference, which is the signature of a vacuum leak.

It also compares maximum ECT and oil temperature, the minimum and average running voltage, the %
in closed loop, every shared `X:` DID (misfires are normalized per minute) and the resolved, new
and persistent DTCs.

Each metric is judged by its own rule: closer to 0, lower is better, or within range.
The resulting verdict is `improved | worse | mixed | unchanged | inconclusive`.

**Warnings.** It warns about a different VIN or mode, a session shorter than 60 s, an engine that
never reached operating temperature, or codes that only persist as permanent because the drive cycle
hasn't run yet.

## Phase 4 tree

```
profiles/
  simulador-suv-v6.yaml          # full example, 29 bits (simulator VIN only)
  simulador-sedan-i4.json        # JSON example, 11 bits
  templates/plantilla-uds.yaml   # commented template for your car (not loaded automatically)
src/
  models/extended.py             # VehicleProfileSpec, DIDDefinition, ExtendedReading, CANFrame,
                                 # VehicleNote, SessionComparison… + formula validator
  obd/uds_client.py              # UDSClient, ExtendedPoller, NRC_NAMES
  obd/can_sniffer.py             # CanFilter, CANSniffer, export_csv, export_candump
  obd/mock_bus.py                # the simulator's fictitious modules/DIDs/CAN bus
  obd/transport.py               # + exclusive(), monitor(), _read_line()
  services/profile_loader.py     # loading, validation, matching and ProfileLibrary
  services/knowledge_base.py     # notes, FTS, NHTSA recalls, context selector
  services/session_comparator.py # deltas, verdict, JSON/CSV/Markdown export
  ui/views/modules_view.py       # Modules / DIDs tab
  ui/views/can_view.py           # CAN Monitor tab
  ui/views/knowledge_view.py     # Knowledge tab
  ui/views/compare_view.py       # Compare tab
```

## Try everything with `--mock` / `--mock-ai` on Ubuntu

The tests need no car and no API key. Use a separate database so it doesn't mix with your data:

```bash
source .venv/bin/activate
pip install -e .          # includes pyyaml for YAML profiles
export VEKTOR_DB=/tmp/vektor-demo.db
```

### Profiles and DIDs

```bash
vektor profiles --db $VEKTOR_DB                                  # loaded profiles and errors
vektor profiles --validate profiles/templates/plantilla-uds.yaml
vektor profiles --mock suv-v6-maf --match --db $VEKTOR_DB        # which profile applies and why
vektor dids --mock suv-v6-maf --db $VEKTOR_DB                    # table: OK, NRC 0x31/0x33, NO DATA (BCM)
vektor dids --mock suv-v6-maf --only atf_temp,tcc_slip --watch 2 --db $VEKTOR_DB
vektor dids --mock suv-v6-maf --raw 18DA18F1 18DAF118 "22 1101" --db $VEKTOR_DB
vektor dids --mock suv-v6-maf --raw 7E0 7E8 "2E 1101 00" --db $VEKTOR_DB    # rejected: read-only
vektor profiles --install my-car.yaml                            # validates and copies to ~/.config/vektor-obd/profiles
```

### CAN monitor

```bash
vektor can --mock suv-v6-maf --filter 18FEF100,0CF00400 --duration 10 --save --note "idle" --db $VEKTOR_DB
vektor can --mock suv-v6-maf --duration 5 --db $VEKTOR_DB        # no filter: you'll see BUFFER FULL and auto-resume
vektor can --mock sedan-i4-map --filter 700-7FF --csv /tmp/can.csv --candump /tmp/can.log --db $VEKTOR_DB
vektor can --list --db $VEKTOR_DB
vektor can --export 1 --csv /tmp/capture1.csv --db $VEKTOR_DB
```

### Vehicle knowledge

```bash
V="--mock suv-v6-maf --db $VEKTOR_DB"
vektor notes $V --add "Smoke test" --category repair --body "Leak in the bank 2 PCV hose" --tag pcv --tag vacuum
vektor notes $V --add "Vacuum at idle" --category measurement --value 17 --unit inHg --pinned
vektor notes $V --add "MAF connector pinout" --category pinout --scope model --body "1 signal, 2 ground, 3 12 V"
vektor notes $V --file ~/manuals/maf-procedure.md
vektor notes $V --search "pcv valve"            # FTS5, accent-insensitive
vektor notes $V --recalls                       # public NHTSA recalls (needs internet)
vektor notes $V --context                       # which notes would be attached to the analysis and why
vektor notes $V --pin 3 ; vektor notes $V --delete 4
```

### Before / after a repair (comparator)

The simulator has the same SUV in two states: `suv-v6-maf` (vacuum leak and a misfire on cylinder 3)
and `suv-v6-reparado` (repaired).

```bash
vektor monitor --mock suv-v6-maf      --profile auto --mode driving --duration 95 --db $VEKTOR_DB   # session 1
vektor monitor --mock suv-v6-reparado --profile auto --mode driving --duration 95 --db $VEKTOR_DB   # session 2
vektor compare 1 2 --db $VEKTOR_DB                         # verdict: IMPROVED, P0174/P0442 resolved
vektor compare 1 2 -o /tmp/comparison.md --db $VEKTOR_DB   # .md, .csv or .json depending on the extension
vektor compare 1 2 --analyze --mock-ai --db $VEKTOR_DB     # Claude (simulated) validates the repair
vektor analyze --session 2 --baseline 1 --notes auto --mock-ai --db $VEKTOR_DB
vektor export 2 -o /tmp/session2.csv --db $VEKTOR_DB       # also .json and .md
```

With a real API key just drop `--mock-ai`. Without a key and without `--mock-ai`, `--analyze` and the chat
stay disabled, as in the earlier phases.

### In the desktop app

```bash
vektor ui --mock suv-v6-maf --mock-ai --db $VEKTOR_DB                   # automatic DID profile
vektor ui --mock suv-v6-maf --mock-ai --profile none --db $VEKTOR_DB    # generic OBD-II only
```

| Tab (shortcut) | What to try |
|---|---|
| **Compare** (Ctrl+4) | Baseline #1 and test #2 → *Compare*: verdict, resolved and persistent DTCs, delta table. Write what you repaired and press *Validate repair with Claude*. Export Markdown, CSV or JSON. |
| **Modules / DIDs** (Ctrl+5) | The profile is picked automatically (`simulador-suv-v6`). *Read now*: 12 OK, NRC 0x33 on 1104, NRC 0x31 on 1230 and NO DATA from the BCM. Values update with the session and TCC slip turns red when out of range. In the console, `22 1101` answers and `2E…` is rejected. |
| **CAN Monitor** (Ctrl+6) | No filter, 6 s: ~370 fps, 3 BUFFER FULL and the anomalies listed. With the filter `0CF00400,18FEF100`, the rate drops and nothing is lost. From here you can save to SQLite, export to CSV or candump, and tick "Attach to snapshot". |
| **Knowledge** (Ctrl+7) | Notes, measurements and files for the connected vehicle; *NHTSA recalls*; FTS5 search. The "Claude" column picks which notes go with the next snapshot. |

The copilot panel shows the extra context being sent under *Attached snapshot*, for example
"12 DIDs · 6 notes · CAN capture · comparison #1→#2 (improved)".

Screenshots: `docs/screenshots/modules-dids.png`, `can-monitor.png`, `knowledge.png`, `compare.png`.

### With the real vLinker FS

- Without a profile for your VIN, make and model, the Modules tab shows "No profile applies" and the
  session carries on with generic OBD-II only. No DID is ever sent blindly.
- Before trusting a new DID, check its scaling against a known value. For example,
  compare the DID's ECT with PID 05, or the odometer with the dashboard.
- On busy buses, always filter the CAN monitor. Without a filter, the adapter's USB
  saturates and the capture drops frames, although Vektor counts them and warns you.

## Honest notes on Phase 4

- The simulator's modules, DIDs and CAN IDs are **fictitious**. The simulator profiles only
  match the simulator's exact VINs. Vektor doesn't ship real manufacturer DIDs: you
  add them yourself from your documentation.
- There are NHTSA recalls, but no TSBs, because NHTSA doesn't offer them through an API. Bulletin notes are
  manual.
- The CAN monitor's periods and jitter are measured with PC timestamps after the USB. They are good for
  comparing IDs and spotting gaps, not as a lab measurement. That needs an interface with
  hardware timestamps.

# Phase 5 — Official icon and logo + multi-provider copilot (Claude, DeepSeek, Kimi)

| Copilot with DeepSeek (`--mock-ai`) | Settings: provider and keys |
|---|---|
| ![copilot](docs/screenshots/phase5-copilot-deepseek-mock.png) | ![settings](docs/screenshots/phase5-settings-providers.png) |

## Phase 5 tree

```
assets/
  vektor-obd-icon.svg            # NEW · square 112×112 icon (window, dock, launcher)
  vektor-obd-logo.svg            # REWRITTEN · symbol + "VEKTOR OBD" + "TELEMETRY // AI" (440×112)
docs/screenshots/phase5-*.png    # NEW · screenshots of this phase
src/
  config.py                      # + ASSETS_DIR, ICON_SVG, LOGO_SVG, DESKTOP_APP_ID,
                                 #   AI_PROVIDERS, ProviderDefaults/PROVIDER_DEFAULTS (endpoint and model)
  desktop_entry.py               # NEW · generates/installs/removes the .desktop launcher + hicolor icons
  cli.py                         # + --provider, config --set-provider/--set-<p>-key/--clear-<p>-key,
                                 #   --set-model/--set-base-url/--reset-endpoint, `desktop` command
  ai/base_provider.py            # NEW · BaseAIProvider interface + normalized errors + ProviderInfo
  ai/claude_client.py            # Claude only (official anthropic SDK), inherits from BaseAIProvider
  ai/openai_compat.py            # NEW · streaming (SSE) HTTP client shared by DeepSeek and Kimi
  ai/deepseek_client.py          # NEW · DeepSeekClient
  ai/kimi_client.py              # NEW · KimiClient (Moonshot)
  ai/mock_provider.py            # NEW · simulated copilot per provider (--mock-ai)
  ai/provider_factory.py         # NEW · create_provider() and ProviderFactory (settings or --provider)
  ai/prompts.py                  # + JSON mode with schema and example (for DeepSeek/Kimi)
  ai/offline_queue.py            # each job stores its provider; flush with ProviderFactory
  services/settings_service.py   # ai_provider + 3 keys (keyring → SQLite), is_ai_enabled(), AIStatus
  storage/database.py            # schema v5: provider column in ai_conversations and ai_offline_queue
  models/diagnostics.py          # ConversationRecord/OfflinePromptJob.provider
  ui/app.py                      # SVG window icon, setDesktopFileName, --provider
  ui/widgets/header_bar.py       # crisp SVG logo on HiDPI next to the vLinker status and the VIN
  ui/widgets/claude_copilot_panel.py  # provider selector, "X key missing" notice, streaming
  ui/views/settings_view.py      # active provider, key/model/endpoint per provider, "Test"
  ui/views/*.py                  # "Claude" texts → "AI" where the provider varies
```

The database migrates itself from v4 to v5: existing conversations and queue jobs are
marked as `claude`.

## Icon and logo on Ubuntu

- **Window and dock:** the app uses `assets/vektor-obd-icon.svg` as its icon (`QApplication.setWindowIcon`), and
  `setDesktopFileName("vektor-obd")` makes GNOME (Wayland or X11) associate the window with its launcher.
- **Header:** `assets/vektor-obd-logo.svg` is rasterized with QtSvg at the screen's density. If the
  file is missing, the brand is shown as text.
- **Launcher in Activities/dock:**

```bash
vektor desktop --install
```

This copies the SVG to `~/.local/share/icons/hicolor/scalable/apps/vektor-obd.svg`, generates 48 to 512 px PNGs
with QtSvg (no external tools needed) and writes `~/.local/share/applications/vektor-obd.desktop`
(validated with `desktop-file-validate`). Then search for "Vektor OBD" in Activities. To pin it to the dock:
right click → *Add to Favorites*.

```bash
vektor desktop --print                               # only shows the .desktop file
vektor desktop --install --launch-args "--provider deepseek"
vektor desktop --install --no-png                    # SVG only
vektor desktop --uninstall
```

`Exec=` points to the `vektor` executable of the virtual environment you installed it from. If you move the
project, run `--install` again.

**Manual alternative** (for example, for packaging). Generate PNGs with any of these tools:

```bash
rsvg-convert -w 256 -h 256 assets/vektor-obd-icon.svg -o vektor-obd-256.png     # librsvg2-bin
inkscape assets/vektor-obd-icon.svg -w 256 -h 256 -o vektor-obd-256.png         # inkscape ≥ 1.0
magick -background none -density 384 assets/vektor-obd-icon.svg -resize 256x256 vektor-obd-256.png  # ImageMagick 7 (`convert` in IM6)
```

Example `~/.local/share/applications/vektor-obd.desktop`:

```ini
[Desktop Entry]
Type=Application
Name=Vektor OBD
Comment=OBD-II/UDS/CAN telemetry with the vLinker FS and an AI copilot
Exec="/path/to/vektor-obd/.venv/bin/vektor" ui
Icon=vektor-obd
Terminal=false
Categories=Utility;
StartupWMClass=vektor-obd
```

The logo uses the Inter font if it is installed. Otherwise it uses DejaVu Sans, which ships with Ubuntu. For an
identical logo on any machine, convert it to paths in Inkscape: *Path → Object to Path*.

## AI providers

| Provider | `--provider` | Key (keyring / setting) | Default endpoint | Default model | Where to create the key |
|---|---|---|---|---|---|
| Claude (Anthropic) | `claude` | `anthropic_api_key` | `https://api.anthropic.com` (official SDK) | `claude-opus-5-5` | console.anthropic.com → Settings → API keys |
| DeepSeek | `deepseek` | `deepseek_api_key` | `https://api.deepseek.com` | `deepseek-v4-pro` | platform.deepseek.com → API keys |
| Kimi (Moonshot) | `kimi` | `kimi_api_key` | `https://api.moonshot.ai/v1` | `kimi-k3.1-pro` | platform.moonshot.ai → Console → API keys |

They all share the same architecture:

- compact snapshot;
- automotive system prompt;
- `DiagnosticCard` validated with Pydantic;
- streaming text;
- history in SQLite;
- offline queue.

There are two differences depending on the provider:

- **Claude** gets the card through *structured outputs* (JSON guaranteed by the schema).
- **DeepSeek and Kimi** use `response_format: json_object`, plus the schema and an example in the prompt. The app
  validates the JSON and, if it comes back empty, retries once.

A conversation can be continued with another provider. Only the text is resent: Claude's internal reasoning
is not shared with other providers.

### Set keys and choose a provider

```bash
vektor config --set-claude-key        # asks for the key hidden and saves it in the keyring (Secret Service)
vektor config --set-deepseek-key
vektor config --set-kimi-key
vektor config --set-provider deepseek # default provider (saved in settings)
vektor config                         # table of the 3 providers: status, masked key, model, endpoint
```

- With no keyring available, the key is stored in SQLite with 0600 permissions.
- If you paste a key with another provider's prefix (for example `sk-ant-…` into DeepSeek), the app warns you.
- `--clear-<provider>-key` deletes that key.

To use a provider for a single run, without changing what is saved:

```bash
vektor analyze --session 3 --provider kimi
vektor chat --conversation 12 --provider claude
vektor ui --provider deepseek
```

To change the model or endpoint (for example, Kimi's China endpoint or a compatible proxy):

```bash
vektor config --provider kimi --set-model kimi-k3.1-pro-highspeed
vektor config --provider kimi --set-base-url https://api.moonshot.cn/v1
vektor config --provider kimi --reset-endpoint
```

The endpoint must use `https://`. `http://` is only accepted for `localhost`.

In the UI, under **Settings → AI copilot**, you can:

- pick the active provider;
- save or delete each provider's key;
- change its model and endpoint.

The **Test** button asks for the provider's model list. That validates the key and the model **without spending
tokens**. The copilot panel also has a provider selector in its header.

### Activation rule

`SettingsService.is_ai_enabled()` is `True` only if the **selected provider** has a non-empty key.
It never raises.

Without a key:

- The copilot is disabled. The CLI shows a panel; the UI shows the "AI disabled" card.
- The notice says which provider and which key are missing, and how to set it. In the UI it includes a "Set
  X key" button that goes to Settings and, if another provider already has a key, suggests switching to it.
- The OBD-II connection, ECU discovery, DIDs, the CAN monitor and session recording
  work the same.

The rule is re-evaluated instantly when:

- you switch providers (in Settings, in the copilot panel, with `config --set-provider` or with
  `--provider`);
- you save or delete a key.

### Normalized errors

| Situation | Error | What the app does |
|---|---|---|
| The provider's key is missing | `AIUnavailableError` | Disables the copilot with the notice; makes no network call |
| No network, DNS, timeout, HTTP 5xx/408 (after retries with backoff) | `AIOfflineError` | Saves the question in the offline queue with its provider |
| HTTP 429 for rate limiting | retries (honors `Retry-After`, max. 20 s); if it persists, `AIRequestError` | Shows the message and doesn't queue |
| HTTP 429 for exhausted quota (Kimi `exceeded_current_quota_error`), HTTP 402 for insufficient balance (DeepSeek) | `AIRequestError` | Tells you to top up your balance and doesn't retry |
| HTTP 401/403 | `AIRequestError` | Invalid key or from another region: shows the command to update it |
| HTTP 404 | `AIRequestError` | Unknown model or endpoint: suggests `--set-model`/`--set-base-url` |
| Truncated, filtered or off-schema response | `AIRequestError` | Shows what failed; nothing is left half-written in the history |

### Offline queue per provider

Each queued job stores the provider it was requested with, and `vektor queue --flush` retries it with
that same provider. If that provider no longer has a key, the job:

- stays **pending** without using up attempts;
- shows up in the "X jobs waiting" notice.

To move the pending jobs to another provider:

```bash
vektor queue --flush --provider claude   # reassigns the pending jobs to Claude and sends them
```

### Test without keys or tokens (`--mock-ai`)

```bash
DB=/tmp/vektor-phase5.db
vektor analyze --session 1 --provider deepseek --mock-ai --db $DB      # card "DeepSeek · mock-deepseek (simulated)"
vektor chat --session 1 -q "What about the PCV?" --provider kimi --mock-ai --db $DB
vektor analyze --session 1 --provider kimi --mock-ai --simulate-offline --db $DB   # queued with provider=kimi
vektor queue --db $DB                                                  # Provider column
vektor queue --flush --db $DB        # without keys: the jobs wait and it says which key is missing
vektor queue --flush --mock-ai --db $DB                                # each job with its simulated provider
vektor analyze --session 1 --provider deepseek --db $DB                # without a key: clear notice, no network, exit 0
vektor ui --mock --mock-ai --provider deepseek --db $DB
```

`--mock-ai` works even if the provider has no key, because it is there to test the flow. The CLI reminds you
that, without `--mock-ai`, that provider would be disabled.

## Honest notes on Phase 5

- **Default models:** the IDs were checked against the official DeepSeek (api-docs.deepseek.com) and Kimi
  (platform.kimi.ai) documentation in December 2026, and they change often:
  - DeepSeek: `deepseek-v4-pro`, `deepseek-flash`. `deepseek-v4-flash` is already legacy.
  - Kimi: `kimi-k3.1-pro`. `kimi-k2.6`/`k2.7` are retired at the end of December 2026.

  If a provider answers "model does not exist", change the model with `--set-model` without touching code.
- **Kimi has two platforms** (`api.moonshot.ai` international and `api.moonshot.cn` China). A key from one
  doesn't work on the other and returns 401: adjust `--set-base-url`.
- **DeepSeek and Kimi reason before answering.** That reasoning (`reasoning_content`) is neither shown nor
  stored. Only the answer text is streamed.
- **DeepSeek/Kimi JSON mode doesn't guarantee the schema** the way Claude's *structured outputs* do. That is why
  the app validates the card, rejects it with a clear error if it doesn't match, and never stores an invalid card.
- **What was tested:**
  - The DeepSeek/Kimi adapters were tested against a simulated HTTP server (`httpx.MockTransport`):
    SSE streaming, JSON with and without a code fence, empty JSON with a retry, 401, 402, 404, 429 with
    a retry, 429 for quota, 503, no network, truncation by `length` and an invalid schema.
  - They were not tested against the real APIs because there were no DeepSeek or Kimi keys, and the
    Anthropic account had no credits. Use **Test** in Settings to validate your key without spending tokens.

## Reading and clearing trouble codes (DTCs)

**Reading:** in **Parked / Diagnostics**, the "Trouble codes" panel shows:
- stored (03), pending (07) and permanent (0A) codes;
- the MIL status;
- the freeze frame and the emission monitors.

**Re-read** queries the ECU again. While it works it shows "Reading…" and when done it shows the time of the reading.

**Clearing (Mode 04):** the **Clear codes** button asks for confirmation. The confirmation lists the codes that will be lost and what clearing implies:
- the MIL turns off;
- the freeze frame is erased;
- the emission monitors go back to "Incomplete", so the car won't pass an inspection until it completes drive cycles;
- the distance since codes were cleared (0131) resets. The estimated odometer adjusts itself.

After clearing, the app waits, re-reads and tells you:
- what was really cleared;
- what came back (the fault is still active);
- which permanent codes remain. Permanent codes can't be cleared with Mode 04: the ECU removes them when the monitor passes again.

Every clear is logged as a vehicle note in **Knowledge**.

```bash
vektor dtcs                 # read
vektor dtcs --clear         # read, confirm by typing BORRAR, clear and re-read
vektor dtcs --clear --yes   # no confirmation (scripts)
```

Clear with the **engine off and the ignition ON**. Many ECUs reject Mode 04 with the engine running (response `7F 04 22`), and the app explains that with this message. Clearing a code doesn't fix the fault: before clearing, save or analyze the freeze frame.

## Self-test results (Mode 06)

![Self-tests](docs/screenshots/mode06-automonitoreo.png)

The ECU tests the catalyst, the O2 sensors and their heaters, EVAP, EGR/VVT, the fuel system and per-cylinder misfires on its own. For each test it stores the measured value and its own limits. The trouble code appears when the value goes outside those limits. Reading those values early lets you see an **incipient failure**, that is, a test getting close to its limit before it has turned on the MIL.

In the app, open **Self-tests** (Ctrl+8) and press **Read tests**. Each test shows its value, minimum and maximum, the margin and the previous reading. The status can be:

| Status | Meaning |
|---|---|
| ✗ Fail | Outside the ECU's limits (usually there already is, or will be, a DTC) |
| ▲ Near the limit | Within limits, but less than 10 % of the range away from the limit. For misfires, any recorded count |
| ✓ Pass | Within limits with margin |
| … Not completed | The ECU hasn't run the test yet (for example, after clearing codes or disconnecting the battery) |

Also:
- **Alerts only** filters failures and tests near the limit.
- Selecting a row shows its **history**: every reading is stored in SQLite (`monitor_results` table, schema v6) to see the trend between visits.
- **⚡ Analyze alerts with AI** sends the alerts to the copilot along with the telemetry snapshot.

```bash
vektor monitors              # all tests
vektor monitors --alerts     # failures and near-limit only
vektor monitors --no-save    # without saving to the history
```

Notes:
- It is only decoded on **CAN** protocols (ISO 15765-4, most 2008+ cars). On older protocols, each manufacturer defines the Mode 06 format.
- Monitor names, standard tests and units follow SAE J1979. Tests `0x80`+ are manufacturer-defined: they are shown as "Manufacturer test 0x8X" with their value and limits, which is what matters for the margin.
- A minimum of 0 (or a maximum of 65535) is treated as an open limit. That way, a test with a value of 0 doesn't show up as a false alert.
- Clearing codes (Mode 04) resets these tests: they stay "Not completed" until the ECU runs them again while driving.

## Local OBDex database: codes and PIDs without AI or internet

[OBDex](https://github.com/foerbsnavi/OBDex) is an open database (public domain, CC0) of the 9,533 generic OBD-II codes and the standard PIDs. Each code comes with its title, description, symptoms, probable causes with their likelihood, and related codes.

Vektor OBD stores it in SQLite (schema v7). That way it can describe a DTC instantly, offline, without spending tokens and without calling the AI. A lookup takes less than 1 ms.

### First use: bundled seed

The app ships a seed with the 60 most frequent DTCs (P0171/P0174, P0300–P0308, P0420, EVAP, MAF, U0100…) and the 132 Mode 01/09 PIDs. It loads itself the first time the database opens, without network:

```bash
.venv/bin/vektor obdex dtc P0171                     # full entry
.venv/bin/vektor obdex dtc P0171 P0174 P0300 P0420   # several: detects which ones are linked
.venv/bin/vektor obdex pid 010C --raw "1A F8"        # a PID's metadata and its formula applied to raw bytes
.venv/bin/vektor obdex search "misfire"              # search by title
.venv/bin/vektor obdex import --seed-minimal         # reload only the seed
```

### Import the full dataset

```bash
# Downloads the official bundle (all.min.json, ~32 MB) and imports it (about 2 s):
.venv/bin/vektor obdex import

# From local files: the JSON bundle, a folder with a clone of the repo (YAML) or your own CSV
.venv/bin/vektor obdex import --path ~/Downloads/all.min.json
.venv/bin/vektor obdex import --path ~/src/OBDex --lang de
.venv/bin/vektor obdex import --path my_codes.csv      # columns: code,title,description,causes,symptoms,related_codes (lists separated by |)

.venv/bin/vektor obdex stats
```

The import is idempotent: it runs in a single transaction and, if you import twice, the database ends up the same. OBDex doesn't publish "normal" PID ranges, so the seed's reference ranges are kept when importing the full dataset. Those ranges apply with a warm engine: coolant 80–105 °C, fuel trims ±10 %, voltage 12–15 V, oil 70–120 °C and barometric pressure 70–106 kPa. OBDex texts are in English or German; the short Spanish description still appears when the app knows it.

### Where it shows up

| Place | What you see |
|---|---|
| `vektor dtcs` | Below the codes read: OBDex title, severity, the 3 most likely causes and which other codes from the same scan are linked. Groups are marked with "Start with…" when one code may be the root cause of the others (e.g. P0171/P0174 → P0300 → P0420) |
| App, **Trouble codes** panel | `⟷ P0174` next to each linked code, one line per group and the OBDex entry in the tooltip |
| AI snapshot (Claude / DeepSeek / Kimi) and `vektor analyze` | Each DTC carries `obdex: {title, causes (top 3), related_active, severity}` once per code. `pid_alerts` lists the PIDs whose average fell outside the normal range. It is about 80 tokens per code: the AI starts from the entry and doesn't repeat diagnoses for codes that are the same problem |

### Tables

```sql
obdex_dtcs(code PK, category, is_generic, title, description, symptoms_json, causes_json, severity,
           flags_json, repair_difficulty, related_json, source)
obdex_dtc_relations(dtc_code, related_code, relation_type, source, PRIMARY KEY(dtc_code, related_code))
           -- + index (related_code, dtc_code) to look up both ways
obdex_pids(pid_hex PK, mode, pid, name, short_name, unit, min_value, max_value, normal_min, normal_max,
           formula, bytes_expected, description, source)
obdex_meta(key PK, value)  -- source, language and date of each import
```

`relation_type` values:
- `related`: OBDex's list.
- `co-occurring` and `root-cause`: curated by Vektor OBD. `(X, Y, root-cause)` means "Y may be the root cause of X".

`severity` doesn't come from OBDex: it is derived from its flags. It is high if the code can trigger limp mode, medium if it turns on the MIL or affects emissions, and low otherwise.

### Safe formulas

OBDex formulas, such as `(256*A + B) / 4` or `100/128 * A - 100`, are evaluated with `src/obd/safe_formula.py`. That module never uses `eval()`: it walks the `ast` tree and only accepts:
- numbers;
- the bytes `A`…`Z`;
- the operators `+ - * / // %` and `& | ^ << >>`.

Calls, attributes, powers, comparisons, huge shifts and formulas longer than 200 characters raise `UnsafeFormulaError`. It also understands OBDex's compound formulas, for example `… (lambda); … (voltage)`.

### Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```

They include:
- real formulas: RPM, temperature, fuel trim, MAF, 4-byte odometer and compound formulas;
- blocking 19 malicious expressions;
- the OBDex layer with the seed: lookup time, code groups and root cause, normal ranges and idempotency.

> OBD-II data: obdex (https://github.com/foerbsnavi/obdex), CC0-1.0.

## The AI can ask to read the car (with your permission)

If the AI is missing a live value to decide, it asks for it. In the analysis it uses the card's `obd_requests` field; in the chat, a ```` ```vektor-obd ```` block at the end of the answer.

**Before running anything:**
- **In the app** the "The AI wants to read the car" dialog opens. It shows each command, what it is and the reason the AI gave. You tick what you allow and press "Run the ticked ones"; "Don't allow" runs nothing.
- **In the CLI** it asks command by command (`[s/N]`):

  ```bash
  .venv/bin/vektor chat --session last --obd --port /dev/ttyUSB0
  ```

**What can be read** (allowlist):
- `01PP` live data and `02PP` freeze frame;
- `03`, `07` and `0A`: confirmed, pending and permanent DTCs;
- `06MM` monitor test;
- `09PP` vehicle information;
- `ATRV` voltage;
- `22DDDD`, `19XX` and `21XX` addressed to a module by its header (`7E1`, `18DA18F1`…).

Results are decoded when a decoder exists (OBDex flags what is outside the normal range) and go back to the AI as your next message. The AI then answers again with those values.

**What never runs**, even if allowed:
- clearing DTCs (`04`, `14`);
- actuators or control (`08`, `2F`, `31`);
- session changes or resets (`10`, `11`);
- security access (`27`);
- writes and software downloads (`2E`, `3B`, `34`–`37`, `3D`);
- `AT` commands that configure the adapter;
- the VIN (`0902` and DID `F190`).

**Limits:**
- at most 8 readings per request and 3 automatic rounds per question;
- the readings run with the port reserved, so the session logger doesn't interleave them.

## Manufacturer (OEM) codes

Per SAE J2012, codes `P0xxx`, `P2xxx`, `P34xx`–`P39xx` and `B0`/`C0`/`U0` and `B3`/`C3`/`U3` are generic. `P1xxx`, `P30xx`–`P33xx` and `B1`/`B2`/`C1`/`C2`/`U1`/`U2` are manufacturer-specific.

A manufacturer code is flagged like this:
- **CLI:** `⚠ OEM` in the table and a warning in the entry.
- **App:** a line in the DTC panel and the warning in the tooltip.
- **Snapshot:** `"oem": true`, also when the code has no local entry, so the AI doesn't apply a generic definition to it.

The warning says that the exact meaning varies by make, year and module, and that it has to be cross-checked with the freeze frame, the fuel trims (STFT/LTFT) and Mode 06/readiness.

The seed includes `P1456` (Honda/Acura definition) as an example. OBDex only covers generic codes.

## NHTSA background: recalls, complaints and TSBs (leads, not causes)

| Source | How it is obtained |
|---|---|
| Recalls | `api.nhtsa.gov/recalls/recallsByVehicle` by year/make/model, cached for 7 days (`nhtsa_cache`) |
| Owner complaints | `api.nhtsa.gov/complaints/complaintsByVehicle`, cached for 7 days. A popular model has hundreds |
| TSBs / Manufacturer Communications | NHTSA has **no** per-vehicle API: it publishes bulk files per five-year period (~33 MB zip, ~880 MB TSV). `import-tsbs` streams them, filters by make and stores them in `nhtsa_tsbs` |

```bash
.venv/bin/vektor nhtsa import-tsbs --year 2016 --make HYUNDAI          # downloads the five-year files covering 2016
.venv/bin/vektor nhtsa import-tsbs --path TSBS_RECEIVED_2015-2019.zip --make HYUNDAI --model ELANTRA
.venv/bin/vektor nhtsa lookup --year 2016 --make hyundai --model elantra --dtc P0171 P0300
.venv/bin/vektor nhtsa lookup --vin KMH... --offline                    # cache only, no network
.venv/bin/vektor nhtsa stats
```

### Preloading when a new car is detected

When the app or the CLI identify a car by its VIN (year, make and model) and data is missing, they get the database ready:

1. **Full OBDex**, if only the seed was there (from `data/obdex/all.min.json`, ~2 s).
2. **NHTSA recalls and complaints** for that year, make and model. Only those three values are sent, never the VIN.
3. **The make's TSBs**, from `data/nhtsa/*.zip` (~30–45 s). With network, missing five-year files are fetched from NHTSA first.

- **In the app** it runs on a separate thread: OBD readings carry on and progress shows in the status bar.
- **In the CLI** it runs with a progress indicator and leaves a one-line summary.

Each step is skipped if already done, so it only works the first time a car or a make shows up. With `--offline` local data is imported and NHTSA is not contacted.

The simulator (`--mock`) doesn't preload. To test it with the simulator: `VEKTOR_PRELOAD_MOCK=1`. To turn preloading off: `VEKTOR_NO_PRELOAD=1`.

### Static data in `data/`

The project keeps the public files downloaded, so importing them needs no network:

| Path | Content |
|---|---|
| `data/obdex/all.min.json` (+ `meta.json`) | Full OBDex (CC0), version 2026-11-07 |
| `data/nhtsa/TSBS_RECEIVED_{1995-1999,…,2020-2024}.zip` (+ `TSBS.txt`) | NHTSA TSBs for every make, ~74 MB in total |

`vektor obdex import` and `vektor nhtsa import-tsbs` use these files by default and only download what is missing (or everything, with `--download`). The folder can be changed with `VEKTOR_STATIC_DATA_DIR`. Recalls and complaints are not stored here: they change daily, so they are requested from the API and cached in the database.

How it is narrowed down (so correlation isn't mistaken for causation and the prompt doesn't bloat):
- **Cap:** at most 5 items per category (`--limit`). Texts are trimmed to ~160 characters around the match. In recalls the boilerplate sentence "X is recalling certain … vehicles" is removed.
- **Priority:** when there are DTCs, complaints or TSBs that mention the code literally come first. Next, those matching symptoms of the same system (e.g. lean mixture → "vacuum leak", "stall"; misfire → "flashing", "rough idle"). Last, those for the same NHTSA component.
- **Noise discarded:** complaints shorter than 40 characters, duplicates, unrelated ones, and repeated revisions of the same TSB. Each item carries its `ref` (campaign, ODI or TSB ID) and the `why` it was picked.
- **Offline:** the cache is used even if expired and the summary says so (`data_age`, `unavailable`). Nothing fails for lack of a connection.

In the AI snapshot, the `safety` block weighs ~700 tokens with DTCs (a real 2019 Pilot: 4/13 recalls, 5/946 complaints, 2/89 TSBs). Recalls already stored as notes are not repeated in `knowledge`. The prompt adds a rule:
- OBDex only says what a code means.
- NHTSA is public correlation: it is cited by `ref` as a "hypothesis to verify", only if it fits what was measured, and together with the physical test that confirms or rules it out.
- A recall or TSB applies only if the VIN or the bulletin's condition matches.

To leave the block out: `vektor analyze … --no-nhtsa`.

Offline tests (httpx MockTransport and a synthetic TSV):

```bash
.venv/bin/python -m unittest discover -s tests -v
```
