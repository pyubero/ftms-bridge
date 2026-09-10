# Milestones

Progress tracker for the FTMS bridge (Phase 0). See [`SPECS.md`](./SPECS.md) for
the full design and [`README.md`](./README.md) for scope.

> **Keep this file honest.** When a milestone is finished: tick its checkbox, add
> a one-line `— done YYYY-MM-DD:` note saying what actually proved it, and move
> **Current focus** to the next milestone. A milestone counts as done only when
> its *done when* criterion is met — not when the code merely exists.

**Current focus:** M0.6 — WebSocket server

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

- [ ] **M0.6 — WebSocket server**
  Serve `ws://127.0.0.1:8765`: emit telemetry / connect / disconnect /
  reconnecting / control_result frames as JSON, and accept `set_mode_*` commands.
  *Done when:* a plain WebSocket client (e.g. a one-off script) receives telemetry
  frames and can issue a `set_mode_*` command that reaches the trainer.
  Open questions to decide before building:
  - Control safety: should the server require an explicit opt-in flag to *accept*
    control commands (telemetry-only by default), or accept `set_mode_*` on
    localhost out of the box? (Client-side capability + range gating stays either
    way.)
  - Missing fields: send `"cadence": null` when the device doesn't report it
    (proposed, device-agnostic) vs omit the key. Same question for other absent
    fields (e.g. heart_rate).

- [ ] **M0.7 — Standalone end-to-end acceptance (no Godot)**
  Exercise the whole bridge as one process.
  *Done when:* telemetry flows to a WebSocket client, control commands round-trip,
  and the bridge survives both an unplugged trainer and a killed/restarted bridge
  process — all without Godot.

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
