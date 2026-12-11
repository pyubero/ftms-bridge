# Phase 0 — Consolidated Reference (Archive)

> **Status: Phase 0 complete.** This file is the lossless archive of all Phase-0
> implementation detail, decisions, and milestone-completion notes, consolidated
> from the original design spec, the original milestone tracker, and `CLAUDE.md`
> so those living docs can stay lean as work moves to the Godot phases (Phase
> 1–3). Nothing here was discarded — it was moved out of the working docs. For the
> forward-looking Godot-side API design see [`phase-1-specs.md`](phase-1-specs.md)
> / [`phase-2-specs.md`](phase-2-specs.md); for current status see §9 below and the
> [README roadmap](../README.md#status--roadmap).

---

## 1. Overview & scope

Phase 0 = **the Python FTMS bridge in isolation** (no Godot). Build and test the
bridge standalone: connect to the real trainer, print parsed telemetry, exercise
`set_mode_*` against real hardware, confirm capability discovery and reconnect
behaviour. De-risk the trainer/FTMS side before touching Godot at all.

**Device-agnostic invariant (applies to every milestone).** The bridge must work
with any FTMS-compliant trainer. Discover capabilities, ranges, and available
fields at runtime from the device's own FTMS characteristics — never hardcode
assumptions from the D100 (or any model). The **Van Rysel D100** is only our
development device; it is single-channel BLE, so only one app can hold the trainer
at a time — Zwift (or any other client) must be disconnected first (matters for
M0.4, M0.7, and any live control run). Reported as `VANRYSEL-HT-6849`, Decathlon
(MAC elided; examples use `AA:BB:CC:DD:EE:FF`).

---

## 2. Architecture & transport

The prototype runs FTMS/BLE handling as a **separate OS process**, communicating
with Godot over a localhost WebSocket using Godot 4's built-in `WebSocketPeer`
(no addon required), endpoint `ws://127.0.0.1:8765`.

```
┌──────────────────────────────┐        WebSocket (localhost)       ┌───────────────────────────┐
│      Godot (GDScript)        │ <--------------------------------->│   Python bridge process   │
│  FTMSDevice                  │                                    │                           │
│  CyclingInput                │                                    │  bleak + in-house FTMS    │
│  JSON messages               │                                    │  scan/connect/parse/write │
│  BikeController              │                                    │                           │
└──────────────────────────────┘                                    └───────────────────────────┘
```

**Why not embed Python in Godot for the prototype:**
- Both `py4godot` and the Godot-4 branch of `godot-python` are explicitly marked
  unstable/WIP by their maintainers as of 2026; neither is a good foundation for
  something latency-sensitive like BLE control-point writes.
- BLE I/O needs its own asyncio event loop (`bleak`'s requirement). Running that
  loop *inside* an embedded interpreter inside Godot's own thread model is a second
  source of instability layered on top of the thing actually being validated.
- A separate process can be killed/restarted independently while iterating on
  Godot-side code, and the JSON-over-WebSocket contract *is* effectively the
  `CyclingInput` normalization boundary already, so this isn't wasted throwaway work.

**Bridge responsibilities:**
- Scan/connect to the FTMS device over BLE (`bleak`).
  — If several devices are found, the user should choose one. 
- Parse Supported characteristics + Fitness Machine Feature (FTMS) + Indoor Bike Data (telemetry)
  — **in-house** (see §4 for why not `pyftms`).
- Translate FTMS control-point operations to/from the mode-based API.
  — These allow to set any of ERG / RES / SIM modes. 
- Own reconnection logic (fixed-cadence, see §6), re-exposed to Godot via
  `disconnect` / `reconnecting` / `reconnected` JSON messages.
- Serve the local WebSocket endpoint emitting telemetry frames and accepting
  control commands as JSON.

---

## 3. Wire format (implemented)

```json
// bridge → Godot
{"type": "telemetry", "power": 210, "cadence": null, "speed": 31.2, "heart_rate": null, "timestamp": 1234.56}
{
  "type": "connect", 
  "name": "Fake Trainer",
  "capabilities": {
    "supports_target_power": true, 
    "supports_target_resistance": true, 
    "supports_target_gradient": true, 
    "power_range": [50, 600, 1], 
    "resistance_range": [0, 10, 1], 
    "gradient_range": null
  },
  "mode": "none"
}
{"type": "disconnect", "reason": "..."}
{"type": "reconnecting", "attempt": 2}
{"type": "reconnected", "attempt": 2}
{"type": "reconnect_error", "attempt": 2, "error": "..."}
{"type": "mode_restored", "mode": "erg", "accepted": true}
{"type": "control_result", "mode": "erg", "accepted": true, "reason": "accepted", "result_code": 1}
{"type": "error", "reason": "..."}

// Godot → bridge
{"cmd": "set_mode_erg", "watts": 220}
{"cmd": "set_mode_resistance", "level": 5}
{"cmd": "set_mode_sim", "grade": 3.5, "wind": 0.0, "crr": 0.0, "cw": 0.0}
```

Missing telemetry fields are sent as **`null`** (the key is never omitted), so
consumers always see a stable key set (`power`/`cadence`/`speed`/`heart_rate`).

- **`connect`** is sent to each client on WebSocket join, always — capabilities
  plus `mode` (the bridge's active mode: `none`/`erg`/`resistance`/`sim`; still set
  after a WS blip, `none` after a bridge restart) and `name` (the trainer's
  advertised Bluetooth name, `null` when it has none; for display only). If the trainer is down at that
  moment, it is followed immediately by `{"type":"disconnect","reason":"trainer
  reconnecting"}`, so a mid-reconnect joiner still has capabilities. A later
  drop/recovery emits `reconnecting` → `reconnected` (or `reconnect_error` per
  failed attempt), not a fresh `connect`.
- **`control_result.result_code`** is the FTMS control-point result code
  (1 = success, 2 = not-supported, 3 = invalid-param, 4 = failed,
  5 = not-permitted), or `null` when there is no device result code: the bridge
  refused the command (`control disabled …`, `not connected to the trainer
  (reconnecting?)`, `bad parameters: …`) or the exchange failed (`control
  failed: …`, e.g. no acknowledgement within `control_timeout` — bytes may already
  have been written). `reason` is a human-readable explanation. A failing command
  always yields an `accepted: false` frame; it never drops the socket. **`error`**
  is returned for a malformed/unknown command.
- **`set_mode_sim`** `wind`/`crr`/`cw` are optional (default `0.0`). Control
  commands are only accepted when the server runs with `--allow-control`;
  otherwise every command comes back as `control_result` with `accepted: false`.

---

## 4. Libraries & the pyftms decision

- **BLE:** `bleak` (cross-platform, actively maintained) + `bleak-retry-connector`.
- **FTMS protocol parsing:** **in-house.** `pyftms` was the initial choice, but its
  0.2.20 Indoor Bike Data parser asserts on the non-standard proprietary trailing
  bytes some trainers append (our dev D100 does), which would crash the telemetry
  path. The bridge instead reads the Feature/Range characteristics over GATT
  directly, parses Indoor Bike Data with its own tolerant parser (`ftmsbridge/ibd.py`),
  and hand-rolls the control point (`ftmsbridge/control.py`, byte-verified against
  `pyftms`). *Superseded 2026-09-15:* `pyftms` was then **removed entirely** —
  `discover` now builds its output from `FtmsClient`'s own GATT reads +
  `discovery.fitness_machine_type` (advertisement) + `client.read_device_info` (DIS).
- **Bridge transport:** Python `websockets` package.
- **Godot side:** built-in `WebSocketPeer`, no third-party addon.

**Decision (2026-09-10):** the live bridge owns its own bleak + bleak-retry-connector
connection and speaks FTMS directly (our `ibd.py` + hand-rolled control point);
pyftms NOT used at runtime — pyftms can't own the single shared connection without
crashing on the D100's proprietary telemetry tail. Overrides the original design's
pyftms choice (§4 above).

**Python version:** env and CI are pinned to **3.12**. Originally forced by pyftms
0.2.20 (imports `typing.override`); with pyftms gone 3.12 is kept only for
release/CI parity (3.11 would now work).

---

## 5. FTMS protocol findings

- **pyftms IBD parse order is spec-correct** (handles inverted bit-0 More Data via
  `mask ^= 1`); the D100 crash is unparsed trailing bytes — our parser records them
  as `leftover_hex` instead of asserting.
- **pyftms telemetry is UNUSABLE for the D100** (asserts on the proprietary tail).
  Bridge telemetry must not rely on pyftms's IBD subscription — use `ftmsbridge/ibd.py`.
  (pyftms has since been removed entirely — see §4.)
- **D100 IBD packet (reference; DO NOT hardcode — parser stays generic):** 16 bytes,
  `flags=0x0040` = speed[2-3]×0.01 km/h + power[4-5] W (both standard FTMS); trailing
  10 bytes proprietary (Zwift Ed.): [6-7]≈1.355×speed (redundant), [8-15] constants.
  Feature `014000000ca00000` = AVG_SPEED+POWER only → no cadence/HR on this device;
  the parser reports cadence/HR only when the device declares them.
- **Capability discovery:** connecting reads the Fitness Machine Feature and Supported
  Range characteristics, printing capability flags + ranges (target power / resistance
  / gradient), assumed-false until reported. Live example (D100): ERG 50–600 W,
  RESISTANCE 0–10, SIM (grade).
- **SIM detection:** read in-house from the Fitness Machine Feature characteristic's
  Indoor Bike Simulation target-setting bit (bit 13, `client._SETTING_BIKE_SIMULATION`).
  The Supported Inclination Range (`0x2AD5`) is optional even when SIM is supported,
  so `gradient_range` may be `null`. *(Historical: pyftms surfaced SIM as component
  settings — `grade`, `wind_speed`, … — not an `indoor_bike_simulation` key.)*

---

## 6. Control & safety model

**Mode model:** FTMS control-point operations are mutually exclusive on real
hardware — a trainer is either in ERG (target power), RESISTANCE, or SIM (gradient)
mode at any time. Modeled explicitly (`enum ControlMode { NONE, ERG, RESISTANCE, SIM }`)
rather than three independent setters; `current_mode` reflects the last mode
successfully set. Rejection surfaces as a signal/`control_result`, not a crash.

**SAFETY invariants (do not weaken):**
- The trainer is single-channel, so **always release it.** Every connected lifecycle
  must `safe_disconnect` (in `discovery.py`) in a `finally` (bounded by
  2× `config.disconnect_timeout`, since `FtmsClient.disconnect()` makes two bounded
  waits); SIGINT/SIGTERM are turned into task cancellation so cleanup still runs
  (`cli.guard`). `safe_disconnect` **always** calls `disconnect()`, even when not
  connected: a client mid-reconnect is "not connected" but its reconnect task must
  still be stopped, or it can re-grab the trainer during shutdown. Never re-add an
  `is_connected` early return, and never swallow `CancelledError` in the reconnect
  loop.
- Multiple FTMS devices: `--address`/`--name` always win and never prompt; otherwise
  prompt on a TTY (`_choose_interactively`), and only when headless auto-pick the
  strongest RSSI (`_choose_by_rssi`, logged loudly). The chosen address is then reused
  for every in-run reconnect. (Supersedes an earlier hard-refuse-on-ambiguous design.)
- **Control writes gate on discovered capability + range BEFORE any bytes are sent**
  (out-of-range/unsupported → 0 bytes written); Request Control precedes setpoints;
  every write waits for the response indication (no fire-and-forget). The `set-mode`
  subcommand defaults to DRY RUN — writes only with `--execute`.
- **Control is opt-in at the WS server:** telemetry-only by default; `set_mode_*`
  accepted only when the server is started with `--allow-control` (otherwise refused
  via a `control_result`, no bytes sent). Server binds **127.0.0.1 only** — real
  hardware must not be network-reachable or driven by default — and refuses any
  handshake carrying an `Origin` header (`origins=[None]`): browsers ignore CORS for
  WebSockets, so otherwise any web page could reach the localhost bridge; Godot and
  `ws_probe` send no Origin. Client-side capability + range gating stays on
  regardless, and control-point exchanges are serialized inside `FtmsClient._apply`
  (shared by WS commands and the post-reconnect mode restore).

**M0.4 modules:** `ftmsbridge/control.py` = pure control-point encode/decode
(byte-verified vs pyftms); `ftmsbridge/client.py` = owned-connection client (caps +
telemetry + mode model ERG/RESISTANCE/SIM). Live test:
`python -m ftmsbridge set-mode erg 150 --execute` (trainer free, Zwift off).
Dry-run byte plans (verify a refactor didn't regress): `set-mode erg 150` prints
`059600` (and Request-Control `00`); another reference plan is `11e8035e012833`.

---

## 7. Reconnection & BLE gotchas

**Reconnect schedule (decision 2026-09-10):** fixed cadence — **30 attempts at 2 s,
then every 10 s indefinitely** (never gives up while running) — deliberately *not*
exponential-backoff-with-a-cap, so a brief mid-ride drop recovers fast and a long
session never gives up. Deviates from the original design's "capped attempts" by the
programmer's call.

**M0.5 client:** `FtmsClient(on_event=…, auto_reconnect=True)` auto-reconnects on
unexpected drops (schedule above), re-subscribes telemetry+control, re-requests
control, re-applies last mode; emits `disconnect`/`reconnecting`/`reconnected`/
`mode_restored` events (→ WS frames). The `session` subcommand = long-lived test
runner. Intentional `disconnect()` sets `_intentional` first so it won't
self-reconnect.

**BlueZ duplicate-notification gotcha (keep the fix):** reconnecting without tearing
down the old BleakClient causes DUPLICATE telemetry (each notification delivered
twice). Fix: `_establish` calls `_teardown_client` first, and `_on_ble_disconnect`
ignores callbacks where `client is not self._client`.

**Stale-telemetry watchdog:** BLE link-supervision timeout (~10–12 s) is why a
vanished device is reported slowly; not tunable via bleak. `FtmsClient` telemetry
watchdog (`stale_timeout`, default 2 s) detects the gap and reconnects proactively.
Assumes continuous telemetry (true for FTMS/D100); pass `stale_timeout=None` for
devices that pause notifications when idle.

**Post-SIGKILL stale ACL link (keep the fix):** after a hard SIGKILL, BlueZ keeps the
ACL link (verified: `bluetoothctl info <MAC>` shows `Connected: yes`), so the trainer
is "connected" → never advertises → a scan can't find it, and it won't self-recover
(its supervision timer never fires while BlueZ maintains the link).
`close_stale_connections_by_address` is unreliable here (its global BlueZ manager
permanently no-ops after one D-Bus timeout; its Disconnect is error-suppressed). Fix:
when a scan comes up empty and `--address` is known, `select_single_device` calls
`_force_release_stale_link` → `bluetoothctl disconnect <MAC>` (proven to free it;
best-effort, bounded 8 s, no-ops if bluetoothctl absent), then re-scans and finds the
freed device (~22 s recovery). Only fires AFTER a failed scan, so the normal path is
untouched. `acquire_timeout`=45 s; `accept_m07` socket budget = `scan_timeout +
BLE_CONNECT_MARGIN`(75) cover the retry + the D100's slow 14–17 s connect. Needs
`bluez-utils` (bluetoothctl) as a Linux runtime dep. Decision 2026-09-15: when the
startup scan comes up empty and `--address` is given, force-release the stale link,
then re-scan (the normal path is untouched) — found on the M0.7 Phase C SIGKILL
restart.

**Dev-box gotcha:** this dev box has no running Bluetooth service (scan → DBus
`ServiceUnknown`); real scan/connect must run on a BT-capable host with the trainer
free.

---

## 8. Package layout & tooling (M0.8 + M0.10)

**Package (M0.8 refactor):** consolidated the milestone scripts into an `ftmsbridge/`
package with one entry point — `python -m ftmsbridge <serve|discover|set-mode|session>`
(`serve` = the live bridge). Modules:
`ftmsbridge/{ibd,control,client,discovery,config,cli,commands,server,__main__}.py`.
Tunables live in `config.BridgeConfig` (frozen dataclass; defaults = the old
constants) threaded into client+server; operational messages use `logging` (tool
output — capability tables, telemetry lines, dry-run byte plans — stays on `print`/
stdout); scan/select + signal-guard + mode-dispatch deduped into
`discovery.py`/`cli.py`. No wire-protocol/safety-gate change.

**Dev tools** (not in the package) live in `helpers/`:
`helpers/{record_ibd,ws_probe,accept_m07}.py`, run from repo root as
`python helpers/<tool>.py`. `record_ibd.py` has a `sys.path` bootstrap (imports the
package) and `accept_m07.py` launches the serve subprocess with `cwd`=repo root, so
both work from any CWD. Sample capture: `helpers/samples/`.

*Why they exist (history).* Each was built to prove one milestone and stayed outside
the package at the M0.8 refactor, because none of them is part of the bridge itself:
- `record_ibd.py` + `samples/` come from **M0.3**. pyftms crashed on the D100's
  telemetry, so we needed the raw packets: the recorder bypasses the bridge, reads
  Indoor Bike Data with bleak directly, and saves each packet to `.jsonl`. That
  capture is how we found the 10 proprietary trailing bytes (§5), which drove the
  in-house parser. Use it again only if a new trainer sends packets the parser misreads.
- `ws_probe.py` comes from **M0.6**. Its *done when* needed "a plain WebSocket
  client" to receive telemetry and send `set_mode_*` before Godot existed. It is
  still the quickest way to poke at `serve` without Godot.
- `accept_m07.py` comes from **M0.7**. Running the server and probe by hand could not
  reliably reproduce the kill/restart scenario, so acceptance became one scripted run
  (decision in §10). It is the only check that exercises real BLE; rerun it after
  changing the reconnect, release or selection code.
- `helpers/record_ibd.py` = bleak-direct recorder that streams live samples + writes
  `ibd-<epoch>.jsonl`. Run: `python helpers/record_ibd.py --duration 30` while pedalling.
- `helpers/ws_probe.py` = plain WS client for testing. Run:
  `python -m ftmsbridge serve --allow-control` then
  `python helpers/ws_probe.py --cmd set_mode_erg --watts 150`.
- `helpers/accept_m07.py` = single guided end-to-end acceptance run; owns the
  `serve --allow-control` subprocess + a WS probe; checks frames for Phase A
  (telemetry+control round-trip), B (unplug → disconnect/reconnecting/reconnected/
  mode_restored + resume), C (clean SIGINT exit 130 & hard SIGKILL, each restart must
  stream again). Prompts only for physical power-off/on. Setpoint chosen from the
  device's *reported* range (device-agnostic). `--phase {a,b,c}` (repeatable) reruns
  only chosen phases (B/C bootstrap the bridge automatically when A is skipped).
  Socket-open wait = `scan_timeout + BLE_CONNECT_MARGIN` (WS port opens only after
  scan+BLE connect; a flat 20 s was too tight on real HW). Run:
  `python helpers/accept_m07.py --address AA:BB:..` (exit 0 = pass); trainer free, Zwift off.

**Commands:** run discovery as
`python -m ftmsbridge discover [--address AA:BB..] [--name substr] [--scan-timeout N]`;
device selection is by FTMS service UUID (`0x1826`), never name/model.

**Env:** `conda env create -f environment.yml` then `conda activate ftms-bridge`
(deps pinned in environment.yml). conda-from-source stays the dev path.

**Packaging (M0.10):** portable single-file binaries via PyInstaller —
`ftms-bridge.spec` (onefile console; `collect_submodules` bleak/bleak_retry_connector
+ dbus_fast on Linux; no bundled data — CLI-flag configured) built from
`pyinstaller_entry.py` (→ `ftmsbridge.__main__.main`). Build:
`pip install pyinstaller && pyinstaller ftms-bridge.spec --clean --noconfirm` →
`dist/ftms-bridge`. CI `.github/workflows/release.yml` = manual `workflow_dispatch`,
matrix `ubuntu-22.04` (old glibc) + `windows-latest`, **Python 3.12** (parity with
`environment.yml`), → GitHub Release. `.gitignore` un-ignores `ftms-bridge.spec`
(`!ftms-bridge.spec`). No autostart/service recipe (programmer's call). Mirrors the
sister `click-bluetooth-bridge` project's proven strategy (programmer's steer).

**Tests (M0.9):** `python -m pytest` (from repo root; bare `pytest` console script
omits CWD → `ModuleNotFoundError: ftmsbridge`), no hardware; run it for the current
count (historically 59 at M0.9, 68 at M0.10). Runner = pytest + pytest-asyncio (pinned in environment.yml; `pytest.ini`
sets `asyncio_mode=auto`). Suite in `tests/` (unit per pure module + a real-`websockets`
↔ `serve()` integration test on an ephemeral port); shared fake client + WS harness in
`tests/support.py` (imported as `import support`, works via pytest's default prepend
import mode). Add tests here for any new pure logic. Reconnect-loop cancellation, the
watchdog's `auto_reconnect` guard, control serialization and `safe_disconnect` on a
mid-reconnect client are unit-tested; not unit-tested (needs BLE): the real
connect/reconnect I/O against a device and the `run_*` orchestration in
`commands.py`/`server.py` — thin wrappers over tested units.

---

## 9. Milestone completion log (M0.1 – M0.10)

Detailed proof notes, moved verbatim from the original milestone tracker. A
milestone counted as done only when its *done when* criterion was met — not when
the code merely existed.

**M0.1 — Scaffolding.** *Done when:* the project installs into a clean env and the
entry point starts and exits cleanly (even as a no-op).
— done 2026-09-10: `conda env create -f environment.yml` builds a fresh `ftms-bridge`
env; `import bleak, pyftms, websockets` succeeds, `pip check` is clean, and
`python main.py` prints its startup line and exits 0.

**M0.2 — Scan + connect + capability discovery.** Read the Fitness Machine Feature
and Supported Range characteristics. *Done when:* connecting to the real trainer
prints the discovered capability flags and ranges (target power / resistance /
gradient), assumed-false until reported.
— done 2026-09-10: `python main.py` connected to the real trainer (VANRYSEL-HT-6849,
Decathlon) and printed machine type, device info, and ERG (50–600 W) / RESISTANCE
(0–10) / SIM (grade) flags + ranges read from the device's own FTMS characteristics.
Note: SIM support surfaces as the Indoor Bike Simulation component settings
(grade/wind/…), not a literal `indoor_bike_simulation` key. Known M0.3 issue observed:
pyftms raises `AssertionError` parsing the D100's Indoor Bike Data (leftover bytes).

**M0.3 — Telemetry parse.** Parse Indoor Bike Data (power, cadence, speed, heart rate
if reported) and print each sample. *Done when:* live samples stream to the console
at the device's native cadence with a monotonic timestamp per sample.
— done 2026-09-10: `record_ibd.py` streamed 120 live samples (~4 Hz) from the real
trainer, each with a monotonic timestamp, parsed by our own `ftms_ibd.py`. Finding:
the D100 sends a fixed 16-byte packet with `flags=0x0040` (speed×0.01 km/h + power W,
both standard FTMS) followed by 10 undeclared proprietary bytes ([6-7]=1.355×speed
redundant; [8-15] constants) — pyftms asserts on those; our parser reads the declared
fields and ignores the tail. Cadence/HR absent on this device (Feature declares
neither); parser reports them only when the device does.

**M0.4 — Control point (mode model).** `set_mode_erg`/`set_mode_resistance`/
`set_mode_sim` as mutually-exclusive modes; write to the FTMS control point. *Done
when:* each supported mode round-trips against real hardware (command → acknowledged →
observable effect), and an unsupported mode is reported as rejected rather than
crashing. *(Needs the trainer free.)*
— done 2026-09-10: against the real trainer, ERG 150 W locked power to ~150 W
(independent of cadence), RESISTANCE 5 and SIM 3.0% each acked SUCCESS with a
mode-correct effect; out-of-range (9999 W) rejected without sending any bytes. Our own
`ftms_control.py`/`ftms_client.py` (Request Control → setpoint → wait for indication);
no pyftms at runtime. `set_mode.py` is dry-run unless `--execute`.

**M0.5 — Reconnection.** Automatic background reconnect on unexpected disconnect.
*Done when:* pulling the trainer away mid-session triggers retries and a clean recovery
once it returns, without manual intervention.
— done 2026-09-10: dropping the real trainer mid-session fired `disconnect`, retried,
reconnected, re-asserted control and re-applied ERG 120 W, and resumed a clean single
telemetry stream — no manual step. Schedule is fixed-cadence (30×2s then 10s forever),
not exponential/capped — deliberate (see §7). Fixed a BlueZ duplicate-notification-
after-reconnect bug via explicit old-client teardown + current-client identity guard
in `ftms_client.py`.

**M0.6 — WebSocket server.** Serve `ws://127.0.0.1:8765`: emit telemetry / connect /
disconnect / reconnecting / control_result frames as JSON, accept `set_mode_*`. *Done
when:* a plain WebSocket client receives telemetry frames and can issue a `set_mode_*`
command that reaches the trainer.
— done 2026-09-10: `bridge_server.py` serves `ws://127.0.0.1:8765`, emitting
`connect`(+capabilities) / `telemetry` / `disconnect` / `reconnecting` / `reconnected` /
`mode_restored` / `control_result` frames and accepting `set_mode_*` commands. Verified
offline (21 checks) via a fake FTMS client + a real `websockets` client:
connect/telemetry/event fan-out, control gating, and command dispatch all pass.
`ws_probe.py` is the plain-client verification tool. Confirmed on real hardware:
`ws_probe.py` received the `connect` frame with the device's own capabilities (ERG
50–600 W, RESISTANCE 0–10, SIM), a live telemetry stream (cadence/heart_rate `null` as
the D100 reports neither), and `set_mode_erg 100` round-tripped to `control_result
accepted=true` (result_code=1). Device released cleanly on Ctrl-C.
Resolved open questions (programmer's call): control is **opt-in** (`--allow-control`,
telemetry-only default, refusal still emits a `control_result`; binds 127.0.0.1 only;
client-side gating stays on); missing fields sent as **`null`** (never omitted).

**M0.7 — Standalone end-to-end acceptance (no Godot).** Exercise the whole bridge as
one process. *Done when:* telemetry flows to a WS client, control commands round-trip,
and the bridge survives both an unplugged trainer and a killed/restarted bridge process
— all without Godot.
— done 2026-09-15: `accept_m07.py` exited 0 (all phases) against the real trainer
(VANRYSEL-HT-6849). A: connect+capabilities (ERG 50–600 W,
RESISTANCE 0–10, SIM), telemetry streamed, `set_mode_erg` → `control_result accepted`
(code 1). B: power-off → `disconnect`/`reconnecting`, power-on → `reconnected`/
`mode_restored`/telemetry resumed. C: clean SIGINT (exit 130 + restart streamed) *and*
hard SIGKILL (restart streamed). The SIGKILL case needed real fixes found only on
hardware: (1) the WS socket opens only after scan+BLE connect, so `accept_m07`'s
socket-open wait is now `scan_timeout + BLE_CONNECT_MARGIN`; (2) after a hard kill
BlueZ keeps the ACL link (`Connected: yes`) so the trainer never re-advertises and
can't self-heal — `select_single_device` now force-releases the stale link on an empty
scan via `bluetoothctl disconnect <MAC>` (`_force_release_stale_link`), then re-scans
(~22 s recovery). Adds a `bluez-utils`/`bluetoothctl` runtime dep.
Decision: M0.7 acceptance is one guided script that owns the server subprocess and
asserts the frame sequence, prompting only for physical trainer power-off/on — a
repeatable checked run beats manual `bridge_server`+`ws_probe` steps, esp. for the
kill/restart scenario.

**M0.8 — Production-readiness refactor.** Consolidate the milestone scripts into a
coherent package. *Done when:* the bridge runs from one documented entry point with
logging + config, no functional regressions vs. M0.7, and the dev/CLI tools still work.
— done 2026-09-15: BLE smoke passed as part of the M0.7 hardware run (the
`python -m ftmsbridge serve` package path drove all three phases green — no BLE
regression vs. the pre-refactor scripts). Code-complete 2026-09-10: consolidated into
an `ftmsbridge/` package with one entry point:
`python -m ftmsbridge <serve|discover|set-mode|session>` (serve = the live bridge).
Added typed `config.BridgeConfig` (frozen; defaults = the old constants) threaded into
client+server; `logging` for operational messages (tool output stays on stdout);
deduped scan/select-refuse + signal-guard + mode-dispatch into `discovery.py`/`cli.py`.
Old root scripts (main/set_mode/bridge_session/bridge_server) removed;
`record_ibd.py`/`ws_probe.py`/`accept_m07.py` stay as root dev tools (imports updated).
No wire-protocol or safety-gate change. Offline-verified: package imports/compiles;
every subcommand `--help`; set-mode dry-run byte plans byte-identical to pre-refactor
(`059600`, `11e8035e012833`); non-integer watts → exit 2; config threads into
`FtmsClient`; the BLE-free WS server logic (gating/frames/dispatch/malformed) passes.
Decision: programmer chose the "full package" option over surgical dedupe/subcommand-
only; root diagnostics stay outside the package; defaults unchanged, no behaviour/wire/
safety change.

**M0.9 — Test suite (unit + higher-level).** *Done when:* `pytest` runs green from a
clean env, covers every pure module plus the WS server integration path, and needs no
real hardware.
— done 2026-09-10: `pytest` green (59 passed, no hardware) via pytest + pytest-asyncio
(pinned in `environment.yml`; config in `pytest.ini`, `asyncio_mode=auto`). `tests/`:
`test_ibd.py` (parser: flag inversion, scaling, leftover/truncation, D100 ref packet),
`test_control.py` (encoder byte-exactness incl. `059600`/`11e8035e012833` + validation
+ response decode), `test_client_gating.py` (real FtmsClient reject-before-I/O for
unsupported/out-of-range + build_command_plan + config threading), `test_discovery.py`
(address/name filter + refuse-if-ambiguous → DeviceSelectionError codes 1/2),
`test_cli.py` (mode_params/config_from_args/guard exit-code mapping/apply_mode),
`test_server.py` (frame shaping + null normalization + command gating), and
`test_ws_integration.py` (real `websockets` ↔ real `serve()` on an ephemeral port with
a fake client: connect greeting, telemetry + event fan-out incl. reconnect/mode_restored,
control opt-in gating, malformed input). Shared fake + WS harness in `tests/support.py`.

**M0.10 — Packaging, distribution & deployment.** Make the bridge installable and
runnable by someone who isn't us. *Done when:* a clean machine can install and launch
the bridge from the written instructions alone and reach a working telemetry + control
round-trip.
— packaging complete 2026-09-15 (acceptance pending a CI release build + hardware
round-trip): chose **portable single-file executables** (Linux + Windows) built with
PyInstaller, mirroring the sister `click-bluetooth-bridge` project — no Python/conda
needed on the target. `ftms-bridge.spec` (onefile console; `collect_submodules` for
bleak / bleak-retry-connector / pyftms, + dbus_fast on Linux; no bundled config — the
bridge is CLI-flag configured) drives it via `pyinstaller_entry.py` (thin launcher →
`ftmsbridge.__main__.main`). `.github/workflows/release.yml` = manual `workflow_dispatch`,
matrix `ubuntu-22.04` (old glibc) + `windows-latest`, **Python 3.12** (pyftms needs
`typing.override`), publishes both to a GitHub Release. README gained Quick start /
Usage / Build / Troubleshooting sections (portable download, run from source,
`--allow-control` + localhost-only safety, single-channel "disconnect Zwift first",
Linux `bluetoothctl`/bluez-utils dep). No autostart/service recipe (programmer's call).
Verified locally on Linux: the built 11 MB binary runs `--help` (exit 0) and
`set-mode erg 150` dry run prints `059600` (bundled pyftms + control encoding intact);
BLE paths behave identically to source (this dev box has no BT). 68 tests still green
(`python -m pytest`).

---

## 10. Phase-0 architecture decisions (log)

- 2026-09-10 — deps pinned via conda `environment.yml` (not requirements.txt/pyproject)
  — matches existing conda workflow; clean `conda env create` is the M0.1 install check.
- 2026-09-10 — guaranteed device release (finally + bounded disconnect + signal→cancel)
  and refuse-on-ambiguous-device selection — single-channel trainer must never be left
  held or connected to the wrong device.
- 2026-09-10 — the live bridge owns its own bleak + bleak-retry-connector connection and
  speaks FTMS directly (our IBD parser + hand-rolled control point); pyftms NOT used at
  runtime (kept only for the discovery tool; later removed entirely — see §4) — pyftms can't own the single shared
  connection without crashing on the D100's proprietary telemetry tail. Overrides the
  original design's pyftms choice.
- 2026-09-10 — reconnect schedule = 30 attempts × 2s then 10s forever (never gives up
  while running), fixed cadence not exponential backoff — brief mid-race drops must
  recover ASAP and a session should keep trying. Deviates from the original design's
  "capped attempts" by the programmer's call.
- 2026-09-10 — WS server: control is opt-in (`--allow-control`, telemetry-only default),
  bound to 127.0.0.1 only, and missing telemetry fields sent as `null` not omitted —
  real hardware must not be network-reachable or driven by default, and a stable key set
  keeps the Godot consumer simple.
- 2026-09-10 — M0.7 acceptance is one guided script (`accept_m07.py`) that owns the
  server subprocess and asserts the frame sequence, prompting only for physical trainer
  power-off/on — a repeatable checked run beats manual `bridge_server`+`ws_probe` steps.
- 2026-09-10 — M0.8: consolidated the milestone scripts into an `ftmsbridge/` package
  with one entry point, typed `BridgeConfig`, and `logging` — programmer chose the "full
  package" option over surgical dedupe. Root diagnostics stay outside the package.
  Defaults unchanged, so no behaviour/wire/safety change.
- 2026-09-15 — when the startup scan comes up empty and `--address` is given,
  force-release the stale BLE link (`select_single_device` → `bluetoothctl disconnect`)
  and re-scan — after SIGKILL BlueZ keeps the ACL link, the device stops advertising, so
  the scan finds nothing and the old post-scan `close_stale_connections` never runs.
  Found on the M0.7 hardware run (Phase C SIGKILL).
- 2026-09-15 — on multiple FTMS devices, prompt to choose on a TTY and auto-pick
  strongest RSSI when headless (supersedes the 2026-09-10 hard refuse) — starting without
  a MAC was too unfriendly; `--address`/`--name` still override and reconnect reuses the
  pick in-process (logged loudly; memory is per-run, no state file).
- 2026-09-15 — M0.10 distribution = portable single-file PyInstaller binaries (Linux +
  Windows), no Python/conda on target, built by a manual GitHub Actions release — mirrors
  the sister `click-bluetooth-bridge` project's proven strategy. No autostart/service
  recipe; conda-from-source stays the dev path.
- 2026-11-17 — audit fixes: the WS server refuses any handshake with an `Origin` header
  (`origins=[None]`) — browsers ignore CORS for WebSockets, so any web page could
  otherwise drive the trainer via localhost; control-point serialization moved from a
  server-side lock into `FtmsClient._apply` so the reconnect mode-restore and WS commands
  can't collide; any control failure becomes an `accepted:false` frame; `safe_disconnect`
  always calls `disconnect()` so a mid-reconnect client is stopped (see §3, §6).
