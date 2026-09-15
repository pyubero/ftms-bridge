# FTMS Bridge (prototype)

A localhost **bridge** between a real FTMS smart trainer and Godot.

This folder is **Phase 0** of the prototype described in [`SPECS.md`](./SPECS.md):
a standalone Python process that connects to the trainer over Bluetooth (BLE /
FTMS) and re-publishes its telemetry — and accepts its control commands — as
JSON over a local WebSocket. Godot is **not** built here yet; only the Python
side and the wire contract it speaks.

## Quick start

### Portable build (no Python, no install)

The easiest way to run the bridge. Grab the executable for your OS from the
[**Releases**](../../releases) page, put it in a folder, and run it from a
terminal — there is nothing to install and no config file to edit (everything is
set with command-line flags).

**Linux**
```bash
chmod +x ftms-bridge-linux-portable
./ftms-bridge-linux-portable serve --allow-control
```
Needs BlueZ running plus the `bluetoothctl` tool (the `bluez` / `bluez-utils`
package) — the bridge shells out to it to recover a stuck Bluetooth link.

**Windows**
```
ftms-bridge-windows-portable.exe serve --allow-control
```
Windows may warn about an "unknown publisher" (the app is unsigned) — choose
**More info → Run anyway**.

### From source

```bash
conda env create -f environment.yml        # pins Python 3.12 + all deps
conda activate ftms-bridge
python -m ftmsbridge serve --allow-control
```

## Usage

One entry point with four subcommands (`ftms-bridge <cmd>` for the portable
build, `python -m ftmsbridge <cmd>` from source):

| Subcommand | What it does |
|------------|--------------|
| `serve`    | **The live bridge.** Connects to the trainer and serves telemetry + control on `ws://127.0.0.1:8765`. |
| `discover` | Scan, connect, print the device's reported capabilities and ranges, then exit. |
| `set-mode` | Set one control mode once. **Dry run** (prints the byte plan) unless you pass `--execute`. |
| `session`  | Long-lived auto-reconnecting session that streams telemetry to the console. |

**Safety defaults (do not skip):**

- **Control is opt-in.** `serve` is telemetry-only unless started with
  `--allow-control`; without it, `set_mode_*` commands are refused (no bytes ever
  reach the trainer).
- **Localhost only.** The WebSocket server binds `127.0.0.1` — it is never exposed
  on the network.
- **Single-channel trainer.** Most trainers let only one app hold the connection
  at a time, so **disconnect Zwift (or any other app) from the trainer first.**

Pick a specific trainer with `--address AA:BB:CC:DD:EE:FF` or `--name <substr>`;
otherwise the bridge selects by FTMS service and, with several present, prompts on
a terminal (or auto-picks the strongest signal when headless). Add `-v` for debug
logging. Full flags: `ftms-bridge <cmd> --help`.

## Build the portable binary yourself

The published binaries are produced by [PyInstaller](https://pyinstaller.org)
from `ftms-bridge.spec`. To build locally (from an activated env, in this folder):

```bash
pip install pyinstaller
pyinstaller ftms-bridge.spec --clean --noconfirm
# -> dist/ftms-bridge  (or dist\ftms-bridge.exe on Windows)
```

CI runs the *same* spec on Linux + Windows on demand:
`.github/workflows/release.yml` (Actions → **Build portable release** → Run
workflow) builds both and publishes them to a GitHub Release. It builds with
Python **3.12** for parity with `environment.yml`.

## Troubleshooting

- **`ServiceUnknown` / DBus error on Linux at startup.** The Bluetooth service
  isn't running. Start it (`sudo systemctl start bluetooth`) and make sure your
  user can use BLE.
- **Trainer never shows up in a scan.** It's single-channel — another app (often
  Zwift) is holding it; disconnect that first. On Linux, after a hard kill BlueZ
  can keep a stale link so the trainer stops advertising; the bridge auto-recovers
  by running `bluetoothctl disconnect <MAC>` and re-scanning (needs `bluetoothctl`
  installed), taking ~20 s.
- **`set_mode_*` refused (`control_result`, no effect).** Start `serve` with
  `--allow-control`. Client-side capability/range gating also refuses modes the
  device doesn't support or values out of its reported range.
- **Port `8765` already in use.** Another `serve` is running, or pick a different
  `--port`.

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

- Scan for and connect to the FTMS trainer over BLE with `bleak`, then speak
  FTMS directly (the parsing is in-house — see **Libraries** below).
- Parse **Indoor Bike Data** (power, cadence, speed, HR if reported) and the
  **Fitness Machine Feature / Supported Range** characteristics (capability
  discovery).
- Translate FTMS control-point operations to/from the explicit **mode model**
  (`ERG` / `RESISTANCE` / `SIM`) from `SPECS.md §2.1`.
- Own reconnection (automatic, fixed-cadence retries) so the future Godot client
  never has to drive the retry loop.
- Serve a WebSocket endpoint (e.g. `ws://127.0.0.1:8765`) that emits telemetry
  frames and accepts control commands as JSON.
- Be fully exercisable **without Godot** — connect, print telemetry, round-trip
  `set_mode_*` commands against real hardware, and survive an unplug/kill.

## Approach

```
  Trainer  ──BLE/FTMS──▶  Python bridge (this repo)  ──WebSocket/JSON──▶  Godot (later)
             (central)      bleak + in-house FTMS + websockets   ws://127.0.0.1:8765
```

The bridge wears two hats at once:

- **BLE central / FTMS client** toward the trainer (it connects *out*).
- **WebSocket server** toward Godot (it listens *in*).

That dual role is why "server" alone is ambiguous — hence "bridge."

**Wire format** (the implemented contract, per `SPECS.md §3.1`):

```jsonc
// bridge → Godot
{"type": "telemetry", "power": 210, "cadence": 88, "timestamp": 1234.56}
{"type": "connect", "capabilities": {"target_power": true, "target_gradient": true}}
{"type": "disconnect", "reason": "..."}
{"type": "reconnecting", "attempt": 2}
{"type": "reconnected"}
{"type": "mode_restored", "mode": "erg"}
{"type": "control_result", "mode": "erg", "accepted": true, "result_code": 1}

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

**Libraries:** `bleak` (cross-platform BLE) + `bleak-retry-connector`, and
`websockets` (transport). FTMS handling is entirely **in-house**: the bridge
reads the Feature/Range characteristics over GATT directly, parses Indoor Bike
Data with its own parser, and hand-rolls the control point — because `pyftms`
0.2.20's Indoor Bike Data parser asserts on the non-standard trailing bytes some
trainers send (e.g. our dev D100). `pyftms` is no longer a dependency (`discover`
now formats capabilities from the same GATT reads the live bridge uses).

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
