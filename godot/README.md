# Godot prototype — manual runbook (Phases 1 & 2)

The GDScript client for the FTMS bridge. It proves telemetry → motion, the
control round-trip, disconnect/reconnect resilience (Phase 1), and that
`BikeController` is **source-agnostic** — the same controller driven by either the
real trainer or the keyboard (Phase 2, the prototype's primary success criterion).

This is the acceptance runbook referenced by **M1.7** and **M2.5**. The dev box
where the code was written has no Bluetooth and no Godot, so these steps are the
gate that flips those milestones from 🔧 to ✅.

## How it fits together (plain-language tour)

```
FTMSDevice ────────┐
                   ├─► InputRouter ──► BikeController ──► moves the Cyclist
DebugKeyboardInput ┘   (pick one)      (turns effort into motion)
```

There are four small parts. Read left to right:

- **`FTMSDevice`** — talks to the real trainer (through the Python bridge) and
  reports how hard you're pedalling: power, cadence, speed, heart rate.
- **`DebugKeyboardInput`** — a stand-in for the trainer so you can develop with no
  hardware: the arrow keys pretend to be your legs, producing the same kind of
  power/cadence numbers.
- **`BikeController`** — takes "how hard is the rider working?" and turns it into
  movement on screen. Crucially, **it does not care where those numbers come
  from.** It never mentions Bluetooth, the trainer, or the keyboard — it just asks
  its input for the latest effort and moves the cyclist accordingly. That
  independence is the whole point of the prototype: tomorrow we could add a
  smart-watch source and `BikeController` wouldn't change a line.
- **`CyclingInput`** — the tiny shared "report card" every source fills in (power,
  cadence, a timestamp, and which source it came from). Because every source
  produces the *same* report card, they're interchangeable. (Defined in
  `scripts/cycling_input.gd`.)

### Why `InputRouter` exists

We want to flip between the real trainer and the keyboard *while the app is
running*, without touching `BikeController`. But there's a catch: `BikeController`
looks up its input source **once, when it starts**, and then holds onto it. If we
just told it "now use the keyboard instead," it wouldn't notice.

`InputRouter` solves this the way a **switchboard** or a TV remote's input button
does. `BikeController` is permanently plugged into the router and never has to
change. The router holds both sources and simply passes along whichever one is
currently selected (keys `1` and `2` flip the switch). So the trainer and keyboard
can be swapped live, and `BikeController` is none the wiser — it thinks it's always
talking to the same thing.

(A neat bonus: the router looks *exactly* like a source to `BikeController` and
looks like a consumer to the two real sources, so it slots in without any special
casing.)

## Prerequisites

- **Godot 4.7** (the project targets 4.7; `.godot/` is regenerated on first open).
- A **BT-capable host** with the trainer free. The Van Rysel D100 is
  single-channel — **disconnect Zwift / any other app first**.
- The Python bridge available (`conda activate ftms-bridge`, or a packaged
  binary). Control requires `--allow-control` (telemetry-only otherwise).

## Start the bridge

```sh
# From the repo root, on the BT-capable host:
python -m ftmsbridge serve --allow-control          # add --address AA:BB.. to pin the trainer
# telemetry-only (no mode writes): drop --allow-control
```

Leave it running; it binds `ws://127.0.0.1:8765`. Then open `godot/` in Godot and
press **Play** (F5). The HUD shows trainer state, telemetry, capabilities, mode,
and the active input source; the on-screen key legend is at the bottom.

## Keys

| Key | Action |
|-----|--------|
| `1` / `2` | select input source: FTMS / keyboard |
| `↑` / `↓` | keyboard source: ramp power up / down |
| `←` / `→` | keyboard source: ramp cadence down / up |
| `E` / `R` / `S` | request ERG / RESISTANCE / SIM (mid-range target) |
| `X` | ERG target out-of-range — expect `on_control_rejected`, no crash |

## Acceptance checklist

### Phase 1 — real trainer (source = FTMS, press `1`)
1. **Telemetry → motion:** pedal. `on_telemetry_updated` fires; power/cadence
   update on the HUD at device cadence and the Cyclist marker moves ∝ power.
2. **Capabilities:** on connect, the caps line shows the device's real
   ERG/RESISTANCE/SIM support and ranges (incline range `n/a` if the device
   doesn't report one).
3. **Control round-trip:** press `E` (or `R`/`S`) → the trainer changes and the
   log shows `control accepted`. Press `X` → `control REJECTED` with a reason, no
   crash.
4. **Disconnect/reconnect (both layers):**
   - Power-cycle the trainer → `disconnect` then `reconnecting #n` then
     `reconnected`; telemetry resumes without restarting Godot.
   - Kill and restart the bridge process → the WS auto-redials and telemetry
     resumes without restarting Godot.

### Phase 2 — source-agnostic swap
5. **Keyboard → motion:** press `2` (keyboard source). Use `↑`/`↓` to raise
   power; the marker moves from keyboard input alone — with **no trainer and no
   changes to `bike_controller.gd`**.
6. **Live swap both ways:** while pedaling, toggle `1` ↔ `2`. The marker follows
   whichever source is active; the "input source" HUD line tracks the switch. The
   *same* `BikeController` is driven by both — the design's core premise.

Record one run through steps 1–6 (or note any that couldn't be exercised) to
close M1.7 and M2.5.

## Notes

- **Gamepad** input is a deferred/optional extension of the same `CyclingInput`
  contract, not part of Phase 2.
- The client is device-agnostic: capabilities, ranges, and available telemetry
  fields all come from the device's own FTMS characteristics via the bridge —
  nothing is assumed from the D100.
