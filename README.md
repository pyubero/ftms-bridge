# FTMS Bridge (prototype)

A localhost **bridge** between a real FTMS smart trainer and Godot.

This folder is **Phase 0** of the prototype described in [`SPECS.md`](./SPECS.md):
a standalone Python process that connects to the trainer over Bluetooth (BLE /
FTMS) and re-publishes its telemetry — and accepts its control commands — as
JSON over a local WebSocket. Godot is **not** built here yet; only the Python
side and the wire contract it speaks.

## Motivation

The end goal is a Godot cycling simulator driven by a physical FTMS trainer.
Before committing to a native GDExtension (Rust + BLE GATT), we want to
validate the *interface shape* — how telemetry, capabilities, control modes,
and connection events feel to build a game against — using a fast, low-risk
stack.

Two facts make a direct "Python-inside-Godot" approach a bad first bet:

- **BLE is async and flaky.** It needs its own asyncio event loop (`bleak`'s
  requirement) and can drop mid-session. That instability must not leak into
  Godot's main thread.
- **The Python-in-Godot bindings are immature.** Both `py4godot` and the
  Godot-4 branch of `godot-python` are marked unstable/WIP, and are a poor
  foundation for latency-sensitive control-point writes.

So we run BLE/FTMS as a **separate OS process** and cross the boundary with a
localhost WebSocket. The process can be killed and restarted independently
while iterating, and — importantly — the JSON-over-WebSocket contract *is*
already the normalized-input boundary the design needs, so this is not
throwaway work.

## Goals (this folder, for now)

- Scan for and connect to the FTMS trainer using `bleak` + `pyftms`.
- Parse **Indoor Bike Data** (power, cadence, speed, HR if reported) and the
  **Fitness Machine Feature / Supported Range** characteristics (capability
  discovery).
- Translate FTMS control-point operations to/from the explicit **mode model**
  (`ERG` / `RESISTANCE` / `SIM`) from `SPECS.md §2.1`.
- Own reconnection (exponential backoff) so the future Godot client never has
  to drive the retry loop.
- Serve a WebSocket endpoint (e.g. `ws://127.0.0.1:8765`) that emits telemetry
  frames and accepts control commands as JSON.
- Be fully exercisable **without Godot** — connect, print telemetry, round-trip
  `set_mode_*` commands against real hardware, and survive an unplug/kill.

## Approach

```
  Trainer  ──BLE/FTMS──▶  Python bridge (this repo)  ──WebSocket/JSON──▶  Godot (later)
             (central)      bleak + pyftms + websockets      ws://127.0.0.1:8765
```

The bridge wears two hats at once:

- **BLE central / FTMS client** toward the trainer (it connects *out*).
- **WebSocket server** toward Godot (it listens *in*).

That dual role is why "server" alone is ambiguous — hence "bridge."

**Wire format** (draft, per `SPECS.md §3.1`; finalized as the bridge is built):

```jsonc
// bridge → Godot
{"type": "telemetry", "power": 210, "cadence": 88, "timestamp": 1234.56}
{"type": "connect", "capabilities": {"target_power": true, "target_gradient": true}}
{"type": "disconnect", "reason": "..."}
{"type": "reconnecting", "attempt": 2}
{"type": "control_result", "mode": "erg", "accepted": true}

// Godot → bridge
{"cmd": "set_mode_erg", "watts": 220}
{"cmd": "set_mode_sim", "grade": 3.5}
```

**Device-agnostic by design.** The bridge must work with **any** FTMS-compliant
trainer — not just our development hardware. It never assumes anything from a
device's name or model: every capability, range, and reported field is discovered
at runtime from the device's own FTMS characteristics, and the bridge adapts to
whatever the connected device actually supports. The *Van Rysel D100 (Zwift
Edition)* is only the device we happen to develop against; its specific quirks must
never be baked in as assumptions.

**Libraries:** `bleak` (cross-platform BLE), `pyftms` (FTMS protocol parsing —
Indoor Bike, control point, feature/range), `websockets` (transport).

## Limitations

- **Prototype only.** The wire contract and behavior may change until it feels
  right to build a game against; nothing here is a stable API.
- **Development hardware ≠ target hardware.** We develop against the *Van Rysel
  D100 (Zwift Edition)* — BLE only (no ANT+), **single-channel** (one app connects
  at a time, so Zwift and this bridge can't both hold the trainer), max ~600 W,
  simulated grade capped around **~6%**, power accuracy ±5%, no built-in cadence
  sensor. These are the *D100's* limits, not the bridge's: they're discovered at
  runtime and will differ on every other device. The bridge itself targets any
  FTMS trainer (see "Device-agnostic by design" above).
- **Platforms:** Windows + Linux only for the prototype.
- **Heart rate** is read opportunistically *only* if the FTMS device reports it;
  no separate HR strap.
- **No physics.** This folder produces raw normalized input; gearing and the
  ride model live on the Godot side, later.

## Future directions (explicitly NOT explored here yet)

These are deferred — do not build them in this folder:

- **The Godot / GDScript side** — `FTMSDevice`, `CyclingInput`,
  `BikeController`, `DebugKeyboardInput` (`SPECS.md` Phases 1–2).
- **Native GDExtension** speaking BLE GATT directly (Rust + `gdext`, possibly
  atop the `btleplug`-based GDBLE extension) — the eventual replacement for
  this whole bridge, tracked as a separate spec.
- **Physics / virtual-gearing fidelity** — placeholder only in the prototype.
- **macOS / Android** support.
- **Multi-device sessions** (e.g. a separate ANT+/BLE HR strap).

See [`SPECS.md`](./SPECS.md) for the full design, the mode model, signal list,
and open questions.
