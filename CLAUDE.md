## Principles (do not remove or weaken these)
1. **Think Before Coding** — surface assumptions, ambiguity, and simpler alternatives before writing anything; stop and ask if something's unclear.
2. **Simplicity First** — write the minimum code the problem needs, no speculative features or unrequested flexibility.
3. **Surgical Changes** — touch only what the task requires; don't refactor, "improve," or clean up unrelated code.
4. **Goal-Driven Execution** — turn tasks into verifiable success criteria (usually tests) and loop until they pass, rather than stopping at "looks right."

## Project Notes
*(Project-specific facts Claude has learned go here — commands, gotchas, conventions. Keep entries short, one line each.)*

- **Phase 0 is done; its full implementation detail, gotchas, findings, and the milestone log live in [`docs/phase-0-specs.md`](docs/phase-0-specs.md).** The notes below are the still-operational essentials — consult the archive before touching bridge internals (parser, control encoding, reconnect, BlueZ, packaging).
- Env: `conda env create -f environment.yml` then `conda activate ftms-bridge` (deps pinned). Gotcha: pyftms 0.2.20 imports `typing.override`, so needs Python **3.12** despite declaring `>=3.11`; env pinned to 3.12.
- Entry point: `python -m ftmsbridge <serve|discover|set-mode|session>` (`serve` = live bridge). Package: `ftmsbridge/{ibd,control,client,discovery,config,cli,commands,server,__main__}.py`. Dev tools live in `helpers/{record_ibd,ws_probe,accept_m07}.py` (run from repo root; work from any CWD).
- Tests: `python -m pytest` from repo root (bare `pytest` omits CWD → `ModuleNotFoundError: ftmsbridge`); no hardware needed. Add tests in `tests/` for any new pure logic; shared fake client + WS harness in `tests/support.py`.
- Run discovery: `python -m ftmsbridge discover [--address AA:BB..] [--name substr] [--scan-timeout N]`; device selection is by FTMS service UUID (`0x1826`), never name/model.
- Gotcha: this dev box has no running Bluetooth service (scan → DBus `ServiceUnknown`); real scan/connect must run on a BT-capable host with the trainer free (D100 is single-channel — disconnect Zwift first).
- pyftms quirk: SIM/gradient support surfaces as component settings (`grade`, `wind_speed`, …) in `supported_settings`, not a literal `indoor_bike_simulation`; detect SIM via `grade`.
- SAFETY (do not weaken): the trainer is single-channel, so always release it. Every connected lifecycle must `safe_disconnect` (in `discovery.py`) in a `finally` (bounded by `config.disconnect_timeout`); SIGINT/SIGTERM → task cancellation so cleanup still runs (`cli.guard`). Multiple FTMS devices: `--address`/`--name` always win and never prompt; else prompt on a TTY, and only when headless auto-pick strongest RSSI (logged loudly), reused for every in-run reconnect.
- SAFETY (do not weaken): control writes gate on discovered capability + range BEFORE any bytes are sent (out-of-range/unsupported → 0 bytes written); Request Control precedes setpoints; every write waits for the response indication (no fire-and-forget). `set-mode` defaults to DRY RUN — writes only with `--execute`. WS server control is opt-in (`--allow-control`, else telemetry-only) and binds 127.0.0.1 only.
- Regression check after a refactor: `set-mode erg 150` dry run must print `059600` (Request-Control `00`); missing telemetry fields go out as `null`, never omitted.
- `--verbose` shows wire traffic via the `ftmsbridge.wire` logger (BLE control-point + telemetry + WS frames at DEBUG); root stays INFO so bleak/asyncio stay quiet. `connect`-frame capabilities include `gradient_range` (inclination range `0x2AD5`, often `null`).
- Run tests via `conda run -n ftms-bridge python -m pytest` (base conda python is 3.14 without deps → collection errors).

## Architecture Decisions
*(Log of important architecture/approach discussions with the programmer. One line per decision: what was decided and why, not the full discussion.)*

Format: `YYYY-MM-DD — decision — reason`

- 2026-09-10 — deps pinned via conda `environment.yml` (not requirements.txt/pyproject) — matches existing conda workflow; clean `conda env create` is the M0.1 install check.
- 2026-09-10 — guaranteed device release (finally + bounded disconnect + signal→cancel) and refuse-on-ambiguous-device selection — single-channel trainer must never be left held or connected to the wrong device.
- 2026-09-10 — live bridge owns its own bleak + bleak-retry-connector connection and speaks FTMS directly (our `ftms_ibd.py` + hand-rolled control point); pyftms NOT used at runtime (kept only for the M0.2 discovery tool) — pyftms can't own the single shared connection without crashing on the D100's proprietary telemetry tail. Overrides SPECS §3.2's pyftms choice.
- 2026-09-10 — reconnect schedule = 30 attempts × 2s then 10s forever (never gives up while running), fixed cadence not exponential backoff — brief mid-race drops must recover ASAP and a session should keep trying. Deviates from SPECS §2.1/§6 "capped attempts" by the programmer's call.
- 2026-09-10 — M0.8: consolidated the milestone scripts into an `ftmsbridge/` package with one entry point (`python -m ftmsbridge`, subcommands serve/discover/set-mode/session), typed `BridgeConfig`, and `logging` — programmer chose the "full package" option over surgical dedupe/subcommand-only. Root diagnostics (record_ibd/ws_probe/accept_m07) stay outside the package. Defaults unchanged, so no behaviour/wire/safety change.
- 2026-09-10 — M0.7 acceptance is one guided script (`accept_m07.py`) that owns the server subprocess and asserts the frame sequence, prompting only for physical trainer power-off/on — a repeatable checked run beats manual `bridge_server`+`ws_probe` steps, esp. for the kill/restart scenario. Chose the milestone's recommended option.
- 2026-09-15 — clear stale BLE links by address BEFORE the startup scan (`select_single_device`, when `--address` given) — after SIGKILL BlueZ keeps the ACL link, the device stops advertising, so the scan finds nothing and the old post-scan `close_stale_connections` never runs. Found on the M0.7 hardware run (Phase C SIGKILL restart).
- 2026-09-15 — on multiple FTMS devices, prompt to choose on a TTY and auto-pick strongest RSSI when headless (supersedes the 2026-09-10 hard refuse) — starting without a MAC was too unfriendly; `--address`/`--name` still override and reconnect reuses the pick in-process. Programmer accepted the headless-RSSI relaxation of "never connect to the wrong trainer" (logged loudly; memory is per-run, no state file).
- 2026-09-15 — M0.10 distribution = portable single-file PyInstaller binaries (Linux + Windows), no Python/conda on target, built by a manual GitHub Actions release — mirrors the sister `click-bluetooth-bridge` project's proven strategy (programmer's steer). No autostart/service recipe (programmer's call); conda-from-source stays the dev path.
- 2026-09-10 — WS server: control is opt-in (`--allow-control`, telemetry-only default), bound to 127.0.0.1 only, and missing telemetry fields are sent as `null` not omitted — real hardware must not be network-reachable or driven by default, and a stable key set keeps the Godot consumer simple. Programmer's call on both open questions.
- 2026-09-15 — archived Phase-0 detail to [`docs/phase-0-specs.md`](docs/phase-0-specs.md) and slimmed SPECS/MILESTONES/CLAUDE — Phase 0 done; keep the working docs lean as focus moves to the Godot phases (the archive holds the full decision log + gotchas).
- 2026-09-15 — `--verbose` surfaces a dedicated `ftmsbridge.wire` logger (BLE + WebSocket messages sent/received at DEBUG), not root DEBUG — programmer wanted the actual traffic without bleak/asyncio noise.

## Self-Update Rule
Before finishing your turn:
- If you learned something project-specific that would've helped you at the start of a task (a build command, a gotcha, a convention), add a one-line entry to **Project Notes**.
- If you and the programmer discussed and settled on an architecture or approach (chose a pattern, rejected an alternative, set a constraint), add a one-line entry to **Architecture Decisions**. Log the decision, not the conversation.

Don't ask permission to do this — just do it. Never edit the Principles section. Keep each section under ~30 lines; if a section grows past that, prune the stalest or most redundant entries rather than appending forever.