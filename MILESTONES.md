# Milestones

Progress tracker for the FTMS bridge (Phase 0). See [`SPECS.md`](./SPECS.md) for
the full design and [`README.md`](./README.md) for scope.

> **Keep this file honest.** When a milestone is finished: tick its checkbox, add
> a one-line `— done YYYY-MM-DD:` note saying what actually proved it, and move
> **Current focus** to the next milestone. A milestone counts as done only when
> its *done when* criterion is met — not when the code merely exists.

**Current focus:** M0.10 — Packaging, distribution & deployment. Packaging is
implemented and locally verified (PyInstaller portable binary builds + launches;
`set-mode` dry run byte-identical); remaining to close it: a CI release build on a
clean machine + a hardware telemetry/control round-trip from the binary. (M0.7
acceptance and the bundled M0.8 BLE smoke both PASSED on hardware 2026-09-15.)

> **Device-agnostic invariant (applies to every milestone).** The bridge must work
> with any FTMS-compliant trainer. Discover capabilities, ranges, and available
> fields at runtime from the device's own FTMS characteristics — never hardcode
> assumptions from the D100 (or any model). The D100 is only our development
> device.

---

## Phase 0 — Python bridge (this folder, active)

- [x] **M0.1 — Scaffolding**
  Project skeleton: dependencies (`bleak`, `pyftms`, `websockets`) pinned in an
  env/requirements file, plus a runnable entry point.
  *Done when:* the project installs into a clean env and the entry point starts
  and exits cleanly (even as a no-op).
  — done 2026-09-10: `conda env create -f environment.yml` builds a fresh
  `ftms-bridge` env; `import bleak, pyftms, websockets` succeeds, `pip check` is
  clean, and `python main.py` prints its startup line and exits 0.

- [x] **M0.2 — Scan + connect + capability discovery**
  Scan for and connect to the trainer over BLE; read the Fitness Machine Feature
  and Supported Range characteristics.
  *Done when:* connecting to the real trainer prints the discovered capability
  flags and ranges (target power / resistance / gradient), assumed-false until
  reported.
  — done 2026-09-10: `python main.py` connected to the real trainer
  (VANRYSEL-HT-6849, Decathlon) and printed machine type, device info, and
  ERG (50–600 W) / RESISTANCE (0–10) / SIM (grade) flags + ranges read from the
  device's own FTMS characteristics. Note: SIM support surfaces as the Indoor
  Bike Simulation component settings (grade/wind/…), not a literal
  `indoor_bike_simulation` key. Known M0.3 issue observed: pyftms raises
  `AssertionError` parsing the D100's Indoor Bike Data (leftover bytes).

- [x] **M0.3 — Telemetry parse**
  Parse Indoor Bike Data (power, cadence, speed, heart rate if the device reports
  it) and print each sample.
  *Done when:* live samples stream to the console at the device's native cadence
  with a monotonic timestamp per sample.
  — done 2026-09-10: `record_ibd.py` streamed 120 live samples (~4 Hz) from the
  real trainer, each with a monotonic timestamp, parsed by our own `ftms_ibd.py`.
  Finding: the D100 sends a fixed 16-byte packet with `flags=0x0040` (speed×0.01
  km/h + power W, both standard FTMS) followed by 10 undeclared proprietary bytes
  ([6-7]=1.355×speed redundant; [8-15] constants) — pyftms asserts on those; our
  parser reads the declared fields and ignores the tail. Cadence/HR absent on this
  device (Feature declares neither); parser reports them only when the device does.

- [x] **M0.4 — Control point (mode model)**
  Implement `set_mode_erg` / `set_mode_resistance` / `set_mode_sim` as
  mutually-exclusive modes; write to the FTMS control point.
  *Done when:* each supported mode round-trips against real hardware (command →
  acknowledged → observable effect), and an unsupported mode is reported as
  rejected rather than crashing. *(Needs the trainer free — see note below.)*
  — done 2026-09-10: against the real trainer, ERG 150 W locked power to ~150 W
  (independent of cadence), RESISTANCE 5 and SIM 3.0% each acked SUCCESS with a
  mode-correct effect; out-of-range (9999 W) rejected without sending any bytes.
  Our own `ftms_control.py`/`ftms_client.py` (Request Control → setpoint → wait
  for indication); no pyftms at runtime. `set_mode.py` is dry-run unless
  `--execute`.

- [x] **M0.5 — Reconnection**
  Automatic background reconnect on unexpected disconnect (exponential backoff,
  capped attempts).
  *Done when:* pulling the trainer away mid-session triggers backoff retries and a
  clean recovery once it returns, without manual intervention.
  — done 2026-09-10: dropping the real trainer mid-session fired `disconnect`,
  retried, reconnected, re-asserted control and re-applied ERG 120 W, and resumed
  a clean single telemetry stream — no manual step. Schedule is fixed-cadence
  (30×2s then 10s forever), not exponential/capped — deliberate (see arch log).
  Fixed a BlueZ duplicate-notification-after-reconnect bug via explicit old-client
  teardown + current-client identity guard in `ftms_client.py`.

- [x] **M0.6 — WebSocket server**
  Serve `ws://127.0.0.1:8765`: emit telemetry / connect / disconnect /
  reconnecting / control_result frames as JSON, and accept `set_mode_*` commands.
  *Done when:* a plain WebSocket client (e.g. a one-off script) receives telemetry
  frames and can issue a `set_mode_*` command that reaches the trainer.
  — done 2026-09-10: `bridge_server.py` serves `ws://127.0.0.1:8765`, emitting
  `connect`(+capabilities) / `telemetry` / `disconnect` / `reconnecting` /
  `reconnected` / `mode_restored` / `control_result` frames and accepting
  `set_mode_*` commands. Verified offline (21 checks) via a fake FTMS client + a
  real `websockets` client: connect/telemetry/event fan-out, control gating, and
  command dispatch all pass. `ws_probe.py` is the plain-client verification tool.
  Confirmed on real hardware: `ws_probe.py` received the `connect` frame with the
  device's own capabilities (ERG 50–600 W, RESISTANCE 0–10, SIM), a live telemetry
  stream (cadence/heart_rate `null` as the D100 reports neither), and
  `set_mode_erg 100` round-tripped to `control_result accepted=true`
  (result_code=1). Device released cleanly on Ctrl-C.
  Resolved open questions (programmer's call):
  - Control safety: **opt-in** — telemetry-only by default; `set_mode_*` accepted
    only when the server is started with `--allow-control` (otherwise refused via a
    `control_result`, no bytes sent). Server binds 127.0.0.1 only. Client-side
    capability + range gating stays on regardless.
  - Missing fields: send them as **`null`** (never omit the key), so consumers
    always see a stable set of telemetry keys (power/cadence/speed/heart_rate).

- [x] **M0.7 — Standalone end-to-end acceptance (no Godot)**
  Exercise the whole bridge as one process.
  *Done when:* telemetry flows to a WebSocket client, control commands round-trip,
  and the bridge survives both an unplugged trainer and a killed/restarted bridge
  process — all without Godot.
  — done 2026-09-15: `accept_m07.py` exited 0 (all phases) against the real
  trainer (VANRYSEL-HT-6849, 94:05:BB:04:49:68). A: connect+capabilities (ERG
  50–600 W, RESISTANCE 0–10, SIM), telemetry streamed, `set_mode_erg` →
  `control_result accepted` (code 1). B: power-off → `disconnect`/`reconnecting`,
  power-on → `reconnected`/`mode_restored`/telemetry resumed. C: clean SIGINT
  (exit 130 + restart streamed) *and* hard SIGKILL (restart streamed). The
  SIGKILL case needed real fixes found only on hardware: (1) the WS socket opens
  only after scan+BLE connect, so `accept_m07`'s socket-open wait is now
  `scan_timeout + BLE_CONNECT_MARGIN`; (2) after a hard kill BlueZ keeps the ACL
  link (`Connected: yes`) so the trainer never re-advertises and can't self-heal
  — `select_single_device` now force-releases the stale link on an empty scan via
  `bluetoothctl disconnect <MAC>` (`_force_release_stale_link`), then re-scans
  (~22s recovery). Adds a `bluez-utils`/`bluetoothctl` runtime dep (note for M0.10).

- [x] **M0.8 — Production-readiness refactor**
  Consolidate the milestone-driven scripts into a coherent, maintainable package
  now that the design has stabilised through M0.7. Likely scope (confirm before
  starting — keep Surgical Changes in mind): a single entry point / package
  layout (`main.py` currently is still the M0.2 discovery tool; the real bridge is
  `bridge_server.py`), structured `logging` instead of `print`, typed config
  (host/port/timeouts/reconnect schedule) surfaced consistently, graceful-shutdown
  and error-path hardening, and de-duplicating the copy-pasted scan/select/CLI
  boilerplate shared across `main.py` / `set_mode.py` / `bridge_session.py` /
  `bridge_server.py`. No behaviour change to the wire protocol or safety gates.
  *Done when:* the bridge runs from one documented entry point with logging + config,
  no functional regressions vs. M0.7, and the dev/CLI tools still work.
  — done 2026-09-15: BLE smoke passed as part of the M0.7 hardware run (the
  `python -m ftmsbridge serve` package path drove all three phases green — no BLE
  regression vs. the pre-refactor scripts). Code-complete 2026-09-10:
  consolidated into an `ftmsbridge/` package with one entry point:
  `python -m ftmsbridge <serve|discover|set-mode|session>` (serve = the live
  bridge). Added typed `config.BridgeConfig` (frozen; defaults = the old
  constants) threaded into client+server; `logging` for operational messages
  (tool output — capability tables, telemetry lines, dry-run byte plans — stays on
  stdout); deduped scan/select-refuse + signal-guard + mode-dispatch into
  `discovery.py`/`cli.py`. Old root scripts (main/set_mode/bridge_session/
  bridge_server) removed; `record_ibd.py`/`ws_probe.py`/`accept_m07.py` stay as
  root dev tools (imports updated). No wire-protocol or safety-gate change.
  Offline-verified: package imports/compiles; every subcommand `--help`; set-mode
  dry-run byte plans byte-identical to pre-refactor (`059600`, `11e8035e012833`);
  non-integer watts → exit 2; config threads into `FtmsClient`; the BLE-free WS
  server logic (gating/frames/dispatch/malformed) passes. Pending on hardware: a
  `discover` + short `session` + the `accept_m07.py` run to confirm no BLE
  regression (this dev box has no Bluetooth).

- [x] **M0.9 — Test suite (unit + higher-level)**
  Turn the ad-hoc offline verification scripts into a committed, runnable test
  suite. Unit: pure modules already isolated for this — `ftms_ibd.py`,
  `ftms_control.py` (encode/decode byte-exactness), telemetry normalization,
  capability parsing, command handling / gating in `bridge_server.py`. Higher-level:
  the fake-FTMS-client + real-`websockets` integration test (already prototyped
  offline — 21 checks) covering connect/telemetry/event fan-out, control opt-in
  gating, reconnect/mode-restore, and malformed-input handling. Pick a runner
  (pytest) and wire it into the env.
  *Done when:* `pytest` runs green from a clean env, covers every pure module plus
  the WS server integration path, and needs no real hardware.
  — done 2026-09-10: `pytest` green (59 passed, no hardware) via pytest +
  pytest-asyncio (pinned in `environment.yml`; config in `pytest.ini`,
  `asyncio_mode=auto`). `tests/`: `test_ibd.py` (parser: flag inversion, scaling,
  leftover/truncation, D100 ref packet), `test_control.py` (encoder byte-exactness
  incl. `059600`/`11e8035e012833` + validation + response decode), `test_client_
  gating.py` (real FtmsClient reject-before-I/O for unsupported/out-of-range +
  build_command_plan + config threading), `test_discovery.py` (address/name filter
  + refuse-if-ambiguous → DeviceSelectionError codes 1/2), `test_cli.py`
  (mode_params/config_from_args/guard exit-code mapping/apply_mode), `test_server.py`
  (frame shaping + null normalization + command gating), and `test_ws_integration.py`
  (real `websockets` ↔ real `serve()` on an ephemeral port with a fake client:
  connect greeting, telemetry + event fan-out incl. reconnect/mode_restored,
  control opt-in gating, malformed input). Shared fake + WS harness in
  `tests/support.py`. Not unit-tested (needs BLE, not pure): the FtmsClient
  connect/reconnect I/O paths and the run_* orchestration in `commands.py`/
  `server.py` — thin wrappers over tested units. Run: `pytest`.

- [ ] **M0.10 — Packaging, distribution & deployment**
  Make the bridge installable and runnable by someone who isn't us. Scope: finalise
  packaging (pin/lock deps; decide conda-env vs. `pip install .` / `pyproject.toml`
  vs. a frozen binary via PyInstaller for a no-Python-install target), a documented
  run/launch story (CLI flags, `--allow-control` safety note, localhost-only
  reminder), an optional service/autostart recipe, and end-user README/setup +
  troubleshooting docs (BLE permissions, single-channel trainer caveat, "disconnect
  Zwift first").
  *Done when:* a clean machine can install and launch the bridge from the written
  instructions alone and reach a working telemetry + control round-trip.
  — packaging complete 2026-09-15 (acceptance pending a CI release build + hardware
  round-trip): chose **portable single-file executables** (Linux + Windows) built
  with PyInstaller, mirroring the sister `click-bluetooth-bridge` project — no
  Python/conda needed on the target. `ftms-bridge.spec` (onefile console;
  `collect_submodules` for bleak / bleak-retry-connector / pyftms, + dbus_fast on
  Linux; no bundled config — the bridge is CLI-flag configured) drives it via
  `pyinstaller_entry.py` (thin launcher → `ftmsbridge.__main__.main`).
  `.github/workflows/release.yml` = manual `workflow_dispatch`, matrix
  `ubuntu-22.04` (old glibc) + `windows-latest`, **Python 3.12** (pyftms needs
  `typing.override`), publishes both to a GitHub Release. README gained Quick
  start / Usage / Build / Troubleshooting sections (portable download, run from
  source, `--allow-control` + localhost-only safety, single-channel "disconnect
  Zwift first", Linux `bluetoothctl`/bluez-utils dep). No autostart/service recipe
  (programmer's call). Verified locally on Linux: the built 11 MB binary runs
  `--help` (exit 0) and `set-mode erg 150` dry run prints `059600` (bundled pyftms
  + control encoding intact); BLE paths behave identically to source (this dev box
  has no BT). 68 tests still green (`python -m pytest`).

---

## Later phases (tracked, deferred — not worked in this folder)

Reference only; these belong to the Godot side and follow-up specs. Do not start
them here. See [`SPECS.md §4`](./SPECS.md).

- [ ] **Phase 1** — GDScript `FTMSDevice` (WebSocket client) + `CyclingInput` +
  stub `BikeController`; prove telemetry and mode-switching round-trip end-to-end.
- [ ] **Phase 2** — `DebugKeyboardInput` alternative source; confirm
  `BikeController` is source-agnostic. *(The prototype's primary success criterion.)*
- [ ] **Phase 3** — Evaluate whether the API shape held up, before any native
  GDExtension / BLE-GATT work begins.

---

> **Hardware note:** the Van Rysel D100 (our *development* device — the bridge
> itself is device-agnostic) is single-channel BLE, so only one app can hold the
> trainer at a time. M0.4 and M0.7 require Zwift (or any other client) to be
> disconnected first.
