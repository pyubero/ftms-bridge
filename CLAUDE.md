## Principles (do not remove or weaken these)
1. **Think Before Coding** — surface assumptions, ambiguity, and simpler alternatives before writing anything; stop and ask if something's unclear.
2. **Simplicity First** — write the minimum code the problem needs, no speculative features or unrequested flexibility.
3. **Surgical Changes** — touch only what the task requires; don't refactor, "improve," or clean up unrelated code.
4. **Goal-Driven Execution** — turn tasks into verifiable success criteria (usually tests) and loop until they pass, rather than stopping at "looks right."

## Project Notes
*(Project-specific facts Claude has learned go here — commands, gotchas, conventions. Keep entries short, one line each.)*

- Env: `conda env create -f environment.yml` then `conda activate ftms-bridge` (deps pinned in environment.yml).
- Entry point: `python main.py` (Phase 0 bridge; still a no-op scaffold after M0.1).
- Gotcha: pyftms 0.2.20 imports `typing.override`, so it needs Python **3.12** despite declaring `>=3.11`; env is pinned to 3.12.
- Run M0.2 discovery: `python main.py [--address AA:BB..] [--name substr] [--scan-timeout N]`; device selection is by FTMS service UUID (`0x1826`), never name/model.
- Gotcha: this dev box has no running Bluetooth service (scan → DBus `ServiceUnknown`); real scan/connect must run on a BT-capable host with the trainer free (D100 is single-channel — disconnect Zwift first).
- pyftms quirk: SIM/gradient support surfaces as component settings (`grade`, `wind_speed`, `rolling_resistance`, `wind_resistance`) in `supported_settings`, not a literal `indoor_bike_simulation`; detect SIM via `grade`.
- SAFETY (do not weaken): the trainer is single-channel, so always release it. Every connected lifecycle must `_safe_disconnect` in a `finally` (bounded by `DISCONNECT_TIMEOUT`); SIGINT/SIGTERM are turned into task cancellation so cleanup still runs. Never auto-pick among multiple FTMS devices — refuse and require `--address`/`--name`.
- SAFETY (M0.4, do not weaken): control writes gate on discovered capability + range BEFORE any bytes are sent (out-of-range/unsupported → 0 bytes written); Request Control precedes setpoints; every write waits for the response indication (no fire-and-forget). `set_mode.py` defaults to DRY RUN — writes only with `--execute`.
- M0.4 files: `ftms_control.py` = pure control-point encode/decode (byte-verified vs pyftms); `ftms_client.py` = owned-connection client (caps + telemetry + mode model ERG/RESISTANCE/SIM); `set_mode.py` CLI. Live test: `python set_mode.py erg 150 --execute` (trainer free, Zwift off).
- M0.3 files: `ftms_ibd.py` = in-house Indoor Bike Data (0x2AD2) parser (pyftms's crashes on the D100); `record_ibd.py` = bleak-direct recorder that streams live samples + writes `ibd-<epoch>.jsonl` for analysis. Run: `python record_ibd.py --duration 30` while pedalling.
- pyftms IBD parse order is spec-correct (handles inverted bit-0 More Data via `mask ^= 1`); the D100 crash is unparsed trailing bytes — our parser records them as `leftover_hex` instead of asserting.
- D100 IBD packet (reference; DO NOT hardcode — parser stays generic): 16 bytes, `flags=0x0040` = speed[2-3]×0.01 km/h + power[4-5] W (both standard FTMS); trailing 10 bytes proprietary (Zwift Ed.): [6-7]≈1.355×speed (redundant), [8-15] constants. Feature `014000000ca00000` = AVG_SPEED+POWER only → no cadence/HR on this device.
- pyftms telemetry is UNUSABLE for the D100 (asserts on the proprietary tail). Bridge telemetry must not rely on pyftms's IBD subscription — use our `ftms_ibd.py`. Capability discovery + control-point encoding via pyftms are unaffected.

## Architecture Decisions
*(Log of important architecture/approach discussions with the programmer. One line per decision: what was decided and why, not the full discussion.)*

Format: `YYYY-MM-DD — decision — reason`

- 2026-09-10 — deps pinned via conda `environment.yml` (not requirements.txt/pyproject) — matches existing conda workflow; clean `conda env create` is the M0.1 install check.
- 2026-09-10 — guaranteed device release (finally + bounded disconnect + signal→cancel) and refuse-on-ambiguous-device selection — single-channel trainer must never be left held or connected to the wrong device.
- 2026-09-10 — live bridge owns its own bleak + bleak-retry-connector connection and speaks FTMS directly (our `ftms_ibd.py` + hand-rolled control point); pyftms NOT used at runtime (kept only for the M0.2 discovery tool) — pyftms can't own the single shared connection without crashing on the D100's proprietary telemetry tail. Overrides SPECS §3.2's pyftms choice.

## Self-Update Rule
Before finishing your turn:
- If you learned something project-specific that would've helped you at the start of a task (a build command, a gotcha, a convention), add a one-line entry to **Project Notes**.
- If you and the programmer discussed and settled on an architecture or approach (chose a pattern, rejected an alternative, set a constraint), add a one-line entry to **Architecture Decisions**. Log the decision, not the conversation.

Don't ask permission to do this — just do it. Never edit the Principles section. Keep each section under ~30 lines; if a section grows past that, prune the stalest or most redundant entries rather than appending forever.