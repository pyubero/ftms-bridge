# Phase 1 — Godot client core (Reference)

> **Status: code-complete, hardware/Godot acceptance pending (all 🔧).** The
> GDScript client for the Phase-0 bridge is written and statically consistent, but
> the dev box has **no Godot and no Bluetooth**, so every *done when* flips to ✅
> only after the guided run in [`../godot/README.md`](../godot/README.md). This
> file is the consolidated reference + API design for the Phase-1 implementation so
> the living docs stay lean. Current status: the milestone table in §8 below and
> the [README roadmap](../README.md#status--roadmap); Phase-0 bridge archive:
> [`phase-0-specs.md`](phase-0-specs.md).

---

## 1. Overview & scope

Phase 1 = **the Godot side of the prototype** (`godot/`, Godot 4.7): a thin
GDScript `WebSocketPeer` client of the Phase-0 bridge that proves telemetry →
on-screen motion and that mode-switching commands round-trip, including under
artificial disconnect/reconnect. It has three reusable classes plus a demo
harness:

- `FTMSDevice` — the bridge connection (telemetry, capabilities, control, signals)
- `CyclingInput` — the normalized rider-input snapshot
- `BikeController` — a stub that turns input into motion, knowing nothing about FTMS

**Device-agnostic invariant.** Nothing is assumed from the trainer's name/model.
Capabilities, ranges, and which telemetry fields exist all come from the device's
own FTMS characteristics, forwarded by the bridge. The Van Rysel D100 is only the
dev device.

---

## 2. Architecture (client side)

```
Python bridge  ──ws://127.0.0.1:8765──►  FTMSDevice ──► CyclingInput ──► BikeController ──► moves Cyclist
 (Phase 0)         JSON text frames        (WS client)   (report card)    (effort → motion)
```

The WebSocket JSON contract *is* the normalization boundary: the bridge does all
BLE/FTMS work and emits stable JSON; `FTMSDevice` mirrors that state and re-exposes
it as Godot properties + signals. `BikeController` consumes only `CyclingInput` and
has zero knowledge of the bridge — the swap boundary that Phase 2 then validates.

Files (`godot/`):
- `scripts/ftms_device.gd`, `scripts/cycling_input.gd`, `scripts/bike_controller.gd`
- `scripts/main.gd` + `scenes/main.tscn` — demo harness (HUD + keys), not part of
  the reusable API
- `project.godot` (main scene = `scenes/main.tscn`), `.gitignore` (`.godot/` etc.)

---

## 3. `FTMSDevice` (scripts/ftms_device.gd)

A single-trainer connection wrapper. `@export url` (`ws://127.0.0.1:8765`),
`@export reconnect_interval` (2.0 s).

**Telemetry (read-only props):** `power:int`, `cadence:float`, `speed:float`,
`heart_rate:int`, `last_update_time:float` (engine time of the last sample, for
staleness). Missing fields arrive as `null` and keep their prior value (so a device
that never reports cadence doesn't get zeroed every frame).

**Capabilities (populated on the `connect` frame):**
`supports_target_power/resistance/gradient:bool`; `power_range`,
`resistance_range`, `incline_range` as `Vector2(min,max)` (`ZERO` when the device
reports no range). The incline range's **wire key is `gradient_range`**; the
GDScript var uses the API name `incline_range`. It comes from the *optional*
Supported Inclination Range characteristic (`0x2AD5`), which is **not** the SIM
support flag (that is Feature bit 13 → `supports_target_gradient`) — a trainer can
support SIM yet omit the range, so test SIM support with `supports_target_gradient`,
never with `incline_range != ZERO`. The client reads all six capability keys the
bridge sends.

**Control API (mode model):** `enum ControlMode { NONE, ERG, RESISTANCE, SIM }`;
`set_mode_erg(watts)`, `set_mode_resistance(level)`,
`set_mode_sim(grade, wind=0, crr=0, cw=0)`. Each sends one JSON command; the bridge
gates it against discovered capability + range before any BLE bytes are written.
`current_mode` reflects the last mode the bridge accepted, the `mode` key of each
`connect` frame (so it is right after a WS rejoin or bridge restart), and
`mode_restored` (a failed restore → `NONE`). Trainer link state is
`trainer_connected` — not `is_connected`, which would shadow `Object.is_connected()`.

**Signals:** `on_connect`, `on_disconnect(reason)`, `on_reconnecting(attempt)`,
`on_reconnected`, `on_telemetry_updated`, `on_control_accepted(mode)`,
`on_control_rejected(mode, reason)`.

**Provider:** `get_cycling_input() -> CyclingInput` returns a single reused
snapshot with `source="ftms"`, updated with `power`/`cadence`/`timestamp` on each
telemetry frame (HR/speed deliberately excluded — see §4).

---

## 4. `CyclingInput` (scripts/cycling_input.gd)

A plain-data `Resource`: `power:int`, `cadence:float`, `timestamp:float`,
`source:String` (`"ftms" | "keyboard" | "synthetic"`). It always holds the
**last-known** sample and never extrapolates — smoothing is `BikeController`'s job.

**Why no `heart_rate`/`speed` here (intentional design choice).** `CyclingInput` is
the *rider input that drives motion*, not full telemetry. HR and speed live on
`FTMSDevice` as telemetry props (and on the HUD); they are not part of the snapshot
that feeds the physics. Keeping the snapshot minimal keeps the swap boundary tight.

The header also documents the **source-provider contract** (`get_cycling_input()
-> CyclingInput`) that Phase 2 formalizes.

---

## 5. `BikeController` (scripts/bike_controller.gd)

`extends Node2D`. Consumes a `CyclingInput` each `_physics_process` and moves a
target node forward ∝ power. It resolves its provider by **duck-typing**: it reads
`@export provider_path`, and accepts any node with a `get_cycling_input()` method
(no source-specific types). `@export target_path` is the moved node.

- Placeholder physics: `_target.position.x += smoothed_power * speed_per_watt *
  delta` (`@export speed_per_watt=1.5`), wrapping across the viewport so motion
  stays visible. Physics fidelity is explicitly out of scope (placeholder only).
- Smoothing: an EMA (`@export smoothing=0.12`) applied on top of the held sample,
  because device cadence (~1–4 Hz) is far below the 60 Hz physics tick.
- `get_speed()` exposes the smoothed speed for the HUD.

**Key structural fact (drives Phase 2):** `_provider` is resolved **once in
`_ready()`** and never re-read. Switching sources at runtime therefore cannot be
done by re-pointing `provider_path`; Phase 2's `InputRouter` exists for this reason.

---

## 6. Frame handling & the two-layer reconnect

`_process` polls the `WebSocketPeer`; on `STATE_OPEN` it drains packets and
dispatches JSON text frames; on `STATE_CLOSED` it runs the reconnect countdown.
`_dispatch` handles `connect` (capabilities → ready), `telemetry`, `disconnect`,
`reconnecting`, `reconnected`, `mode_restored`, `control_result` (→ accepted/rejected
signal) and `error`. The bridge's `reconnect_error` frame (per-attempt failure
detail) is intentionally ignored — `reconnecting` already signals the state.

Two independent connection layers converge on the same signals:
- **Trainer ↔ bridge (BLE):** the bridge owns reconnection and sends
  `disconnect`/`reconnecting`/`reconnected`; `FTMSDevice` maps them 1:1.
- **Bridge ↔ Godot (WebSocket):** if the bridge *process* dies, the socket closes;
  `FTMSDevice` auto-redials on a fixed cadence (`reconnect_interval`), tracking
  `_link_down` / `_connected_once` / `_ws_attempt` so the first dial is silent and
  only a real prior connection emits `on_disconnect`. `_link_down` clears when the
  socket reaches `STATE_OPEN` (not on a `connect` frame), so joining while the
  trainer is down can't leave it stuck.

Timestamps use **engine time** (`Time.get_ticks_msec()`), not the bridge clock, so
staleness is measured on Godot's own timeline.

---

## 7. Demo harness (scripts/main.gd + scenes/main.tscn)

Scaffolding, not reusable API. Wires `FTMSDevice` + `BikeController` (via the
Phase-2 `InputRouter`) to a HUD (connection, telemetry, capabilities, mode, active
source, a rolling log) and keys. Control keys: `E`=ERG, `R`=RESISTANCE, `S`=SIM,
`X`=deliberately out-of-range ERG (expect `on_control_rejected`). Source/keyboard
keys are documented in the Phase-2 reference and `godot/README.md`.

---

## 8. Milestone status (M1.1 – M1.7)

All **🔧 code-complete, hardware/Godot run pending** (this box has neither).

| # | What it delivers | Proven when the runbook is executed |
|---|---|---|
| M1.1 | Project scaffold (`project.godot`, `main.tscn`, `.godot/` gitignored) | project opens & runs in Godot 4.7 with no errors |
| M1.2 | `FTMSDevice` — poll loop, full frame dispatch, caps/ranges, signals | caps populate on `connect`; telemetry props update at device cadence |
| M1.3 | `CyclingInput` + FTMSDevice as a source (`source="ftms"`) | snapshot reflects the latest sample |
| M1.4 | stub `BikeController` (moves `Cyclist` ∝ power, zero FTMS/WS knowledge) | pedalling moves the on-screen marker |
| M1.5 | Control round-trip (mode model) | `set_mode_*` changes the trainer / rejects out-of-range without crashing |
| M1.6 | Two-layer disconnect/reconnect | unplugging the trainer **and** killing the bridge both recover without restarting Godot |
| M1.7 | Guided manual acceptance | one documented run of telemetry→motion + a mode round-trip + a reconnect ([`../godot/README.md`](../godot/README.md)) |

---

## 9. Architecture decisions (Phase 1)

Format: `YYYY-MM-DD — decision — reason`

- 2026-09-15 — Godot side is a thin `WebSocketPeer` client mirroring the bridge's
  JSON, not a re-implementation of FTMS — the bridge is authoritative for
  capability discovery and control gating; the JSON contract is the `CyclingInput`
  normalization boundary.
- 2026-09-15 — `FTMSDevice` maps the bridge's BLE reconnect frames 1:1 **and**
  separately auto-redials the WebSocket on a fixed cadence — two failure layers
  (trainer drop vs. bridge-process death) must both recover without restarting
  Godot (M1.6).
- 2026-09-15 — `CyclingInput` stays `power/cadence/timestamp/source`; HR/speed are
  telemetry on `FTMSDevice`, not in the snapshot — the snapshot is rider-input that
  drives motion, keeping the swap boundary minimal (§4).
- 2026-09-15 — `BikeController` selects its provider by duck-typing
  (`has_method("get_cycling_input")`), not a shared base type — keeps the consumer
  free of any source-specific type and sets up the Phase-2 swap.
- 2026-09-15 — added `incline_range` (wire key `gradient_range`) so the client
  reads every capability the bridge advertises; corrected a stale comment that
  claimed the bridge didn't send it.
