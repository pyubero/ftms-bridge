# Cycling Simulator — FTMS Interface Prototype

## 1. Motivation

Build a Godot-based cycling simulator controlled by a real FTMS-compatible
smart trainer. Before investing in a native GDExtension, validate the core
architecture — device abstraction, normalized input, and controller — using
a fast, low-risk prototyping stack. The prototype's job is to answer: *does
this node/signal/API shape feel right to build a game against?* — not to
ship a finished simulator.

Two hard constraints shape the design:

- **FTMS notification cadence is device-dependent (~1–4 Hz) and decoupled
  from Godot's physics tick (60 Hz).** The architecture must not assume a
  fresh sample every physics frame.
- **BLE I/O is inherently async and can fail mid-session.** The architecture
  must isolate BLE/transport instability from gameplay code, and must not
  block or stall Godot's main thread.

## 2. Feature Overview

### 2.1 `FTMSDevice` (Node)

Wraps a single FTMS trainer connection. Prototype implementation is a thin
GDScript client over a local WebSocket bridge (see §4); production
implementation (out of scope for this doc, tracked separately) will be a
native GDExtension speaking BLE GATT directly.

**Telemetry (read):**
- `power: int` (watts)
- `cadence: float` (rpm)
- `speed: float` (km/h, if reported by device)
- `heart_rate: int` (bpm, if a HR source is bonded — see open question §6)
- `last_update_time: float` — engine time of the most recent sample, so
  consumers can detect staleness independent of `CyclingInput`'s smoothing

**Capabilities (read-only, populated after first connection):**
- `supports_target_power: bool`, `supports_target_resistance: bool`,
  `supports_target_gradient: bool` (aka simulation/SIM mode)
- `power_range: Vector2` (min/max watts), `resistance_range: Vector2`,
  `incline_range: Vector2` — from the Fitness Machine Feature /
  Supported Ranges characteristics
- Capabilities are considered **unknown/false until reported by the
  device**; nothing is assumed from device name or model.

**Control (write) — explicit mode model:**

FTMS control point operations are mutually exclusive on real hardware — a
trainer is either in ERG (target power), resistance, or SIM (gradient)
mode at any given time. `FTMSDevice` models this explicitly rather than
exposing three independent setters:

```
enum ControlMode { NONE, ERG, RESISTANCE, SIM }

set_mode_erg(target_watts: int)
set_mode_resistance(target_level: float)
set_mode_sim(grade_percent: float, wind_speed: float = 0.0, crr: float = null, cw: float = null)
current_mode: ControlMode  # read-only, reflects last mode successfully set
```

Calling a `set_mode_*` method attempts to switch mode and update the
target in one logical operation. `FTMSDevice` does not silently allow two
modes to be "active" at once. Rejection (e.g. device doesn't support SIM)
surfaces as a signal (`on_control_rejected`), not a runtime crash.

**Signals:**
- `on_connect()` — capability discovery complete, device ready
- `on_disconnect(reason: String)`
- `on_reconnecting(attempt: int)`
- `on_reconnected()`
- `on_telemetry_updated()` — fired on each new sample (device-cadence, not
  per-frame)
- `on_control_accepted(mode: ControlMode)`
- `on_control_rejected(mode: ControlMode, reason: String)`

**Reconnection behavior:** on unexpected disconnect, `FTMSDevice` emits
`on_disconnect` immediately and begins automatic background reconnection
without requiring the game to drive the retry loop. The Phase-0 bridge uses a
**fixed-cadence** schedule — 30 attempts at 2 s, then every 10 s indefinitely —
deliberately *not* exponential-backoff-with-a-cap, so a brief mid-ride drop
recovers fast and a long session never gives up (see §6). The game is free to
react to `on_disconnect`/`on_reconnecting` for UI purposes (e.g. "trainer
disconnected" overlay) but doesn't have to.

### 2.2 `CyclingInput` (Resource / lightweight class)

A plain-data, transport-agnostic snapshot of rider input, updated by
whatever source is active:

```
class_name CyclingInput
var power: int
var cadence: float
var timestamp: float
var source: String  # "ftms" | "keyboard" | "synthetic"
```

Two providers implement "produces a `CyclingInput` each tick":
- `FTMSDevice` → real trainer data
- A `DebugKeyboardInput` (or similar) node → keyboard/gamepad-driven
  power/cadence for development without hardware

`BikeController` only ever consumes `CyclingInput`; it has no knowledge of
FTMS, BLE, or the bridge. This is the swap boundary requested in the
original design.

**Sample-hold / smoothing contract (resolves the 1–4 Hz vs 60 Hz mismatch):**
`CyclingInput` always reflects the *last known* power/cadence sample.
`BikeController` is responsible for any smoothing/interpolation between
updates — `CyclingInput` itself does not extrapolate or invent data. This
keeps the normalized-input layer simple and puts smoothing policy in one
place (§2.3), where it can be tuned or swapped without touching the input
contract.

### 2.3 `BikeController` (Node)

Consumes a `CyclingInput` each `_physics_process` tick and:
- Applies smoothing/interpolation on top of the held `CyclingInput` sample
  (method TBD at implementation time — candidates: exponential moving
  average, linear extrapolation with decay; needs a short experimentation
  pass, not a spec decision)
- Owns virtual gearing and physics simulation

**Explicitly placeholder for this spec:** the physics/gearing model itself
(mass, drag, rolling resistance, drivetrain ratios, drafting, etc.) is
**out of scope**. `BikeController` in the prototype only needs to prove
that it can consume `CyclingInput` and produce *some* forward-motion
signal (even a stub `velocity = power / constant`). Physics fidelity is a
separate design pass once the interface layer is validated.

## 3. Architecture

```
┌─────────────────────────────┐        WebSocket (localhost)       ┌──────────────────────────┐
│         Godot (GDScript)     │ <---------------------------------> │   Python bridge process   │
│                               │        JSON messages                │                          │
│  FTMSDevice (Node)            │                                     │  bleak + in-house FTMS    │
│   - telemetry properties      │                                     │  - BLE scan/connect        │
│   - capability flags          │                                     │  - FTMS parsing            │
│   - set_mode_erg/resistance/  │                                     │  - control point writes    │
│     sim()                     │                                     │  - reconnect handling       │
│   - on_connect/on_disconnect/ │                                     │                            │
│     on_telemetry_updated/...  │                                     │                            │
│         │                     │                                     └──────────────────────────┘
│         ▼                     │
│   CyclingInput (data)         │        ┌───────────────────────┐
│         ▲                     │        │ DebugKeyboardInput     │
│         │                     │◄───────┤ (dev-only alt. source) │
│         ▼                     │        └───────────────────────┘
│   BikeController (Node)       │
│   - smoothing                 │
│   - physics (placeholder)     │
│   - virtual gearing           │
└─────────────────────────────┘
```

### 3.1 Transport: local WebSocket bridge (prototype only)

Rather than embedding a Python runtime inside Godot (`py4godot`,
`godot-python`), the prototype runs FTMS/BLE handling as a **separate OS
process**, communicating with Godot over a localhost WebSocket using
Godot 4's built-in `WebSocketPeer` (no addon required).

**Why not embed Python in Godot for the prototype:**
- Both `py4godot` and the Godot-4 branch of `godot-python` are explicitly
  marked unstable/WIP by their maintainers as of 2026; neither is a good
  foundation for something latency-sensitive like BLE control-point writes.
- BLE I/O needs its own asyncio event loop (`bleak`'s requirement). Running
  that loop *inside* an embedded interpreter inside Godot's own thread
  model is a second source of instability layered on top of the thing
  actually being validated.
- A separate process can be killed/restarted independently while iterating
  on Godot-side code, and the JSON-over-WebSocket contract *is* effectively
  the `CyclingInput` normalization boundary already, so this isn't wasted
  throwaway work.

**Bridge responsibilities:**
- Scan/connect to the FTMS device over BLE (`bleak`)
- Parse Indoor Bike Data + Fitness Machine Feature / Supported Range
  characteristics — **in-house** (see §3.2 for why not `pyftms`)
- Translate FTMS control-point operations to/from the mode-based API in
  §2.1
- Own reconnection logic (fixed-cadence, see §2.1), re-exposed to Godot via
  `on_disconnect` / `on_reconnecting` / `on_reconnected`
- Serve a local WebSocket endpoint (e.g. `ws://127.0.0.1:8765`) emitting
  telemetry frames and accepting control commands as JSON

**Wire format (implemented):**
```json
// bridge → Godot
{"type": "telemetry", "power": 210, "cadence": 88, "timestamp": 1234.56}
{"type": "connect", "capabilities": {"target_power": true, "target_gradient": true, ...}}
{"type": "disconnect", "reason": "..."}
{"type": "reconnecting", "attempt": 2}
{"type": "reconnected"}
{"type": "mode_restored", "mode": "erg"}
{"type": "control_result", "mode": "erg", "accepted": true, "result_code": 1}

// Godot → bridge
{"cmd": "set_mode_erg", "watts": 220}
{"cmd": "set_mode_sim", "grade": 3.5}
```

### 3.2 Libraries

- **BLE:** `bleak` (cross-platform, actively maintained)
- **FTMS protocol parsing:** **in-house.** `pyftms` was the initial choice, but
  its 0.2.20 Indoor Bike Data parser asserts on the non-standard proprietary
  trailing bytes some trainers append (our dev D100 does), which would crash the
  telemetry path. The bridge instead reads the Feature/Range characteristics over
  GATT directly, parses Indoor Bike Data with its own tolerant parser, and
  hand-rolls the control point (byte-verified against `pyftms`). `pyftms` is
  retained only for the `discover` diagnostic's capability formatting.
- **Bridge transport:** Python `websockets` package
- **Godot side:** built-in `WebSocketPeer`, no third-party addon

## 4. Build Approach

### Phase 0 — Bridge in isolation
Build and test the Python bridge standalone (no Godot): connect to the
real trainer, print parsed telemetry, exercise `set_mode_*` equivalents
against real hardware, confirm capability discovery and reconnect
behavior. De-risk the trainer/FTMS side before touching Godot at all.

### Phase 1 — FTMSDevice + CyclingInput + stub BikeController
Implement `FTMSDevice` as a GDScript `WebSocketPeer` client against the
Phase 0 bridge. Implement `CyclingInput` and a trivial `BikeController`
stub (e.g. moves a sprite/cube at a speed proportional to power) purely to
prove telemetry flows end-to-end and mode-switching commands round-trip
correctly, including on artificial disconnect/reconnect (unplug the
trainer, kill the bridge process, etc.).

### Phase 2 — DebugKeyboardInput swap
Implement the keyboard/gamepad alternative `CyclingInput` source and
confirm `BikeController` is genuinely agnostic to which source feeds it —
this is the actual validation of the design's core premise and should be
treated as the prototype's primary success criterion.

### Phase 3 — Evaluate
Decide whether the API shape (signals, mode enum, capability flags) held
up under real use, before any GDExtension/native-BLE work begins. That
native path (Rust + `gdext`, possibly building on the existing
`btleplug`-based GDBLE extension) is tracked as a separate follow-up spec.

## 5. Explicit Non-Goals (this spec)

- Physics/gearing model fidelity — placeholder only, per §2.3
- Native GDExtension implementation — deferred to a follow-up spec
- macOS and Android support — targeted for the eventual production
  version, not the prototype (prototype targets Windows + Linux)
- Multi-device sessions (e.g. simultaneous separate HR strap) — heart rate
  is read opportunistically if the FTMS device itself reports it; a
  separate ANT+/BLE HR device is out of scope for the prototype

## 6. Open Questions Carried Forward (not blocking, but worth revisiting)

- Exact smoothing/interpolation algorithm for `BikeController` (EMA vs.
  extrapolation) — needs a short hands-on experimentation pass with real
  device notification jitter before settling.
- ~~Reconnection backoff schedule (attempt count, delay curve)~~ — **resolved
  in Phase 0:** fixed cadence, 30 attempts at 2 s then every 10 s indefinitely
  (not exponential/capped), so brief mid-ride drops recover fast and a session
  never gives up. Revisit only if real-world behavior warrants.
- Whether `heart_rate` belongs on `FTMSDevice` at all, or should be a
  separate `HRDevice` node once a real HR strap is in the loop — currently
  left as an FTMS-reported-only field to avoid scope creep.
