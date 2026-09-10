"""M0.6 WebSocket server — expose the live FTMS bridge over ws://127.0.0.1:8765.

Connects to the trainer (owned bleak connection, auto-reconnect), then serves a
localhost WebSocket that emits telemetry / connect / disconnect / reconnecting /
reconnected / mode_restored frames as JSON and (optionally) accepts `set_mode_*`
control commands.

    python bridge_server.py                    # telemetry only (safe default)
    python bridge_server.py --allow-control    # also accept set_mode_* commands
    python bridge_server.py --name D100 --port 8765

Safety:
- Bound to 127.0.0.1 only — the trainer is real hardware; control must never be
  reachable off-box.
- Control is OFF by default. Commands are refused with a `control_result`
  (accepted=false) unless the server was started with `--allow-control`.
- Even with control enabled, every command still passes the client-side
  capability + range gating (nothing out-of-range/unsupported reaches the wire),
  and the device is released on exit.

Wire format (SPECS §3.1). Bridge → client:
    {"type":"connect","capabilities":{...}}
    {"type":"telemetry","power":210,"cadence":null,"speed":31.2,"heart_rate":null,"timestamp":1234.56}
    {"type":"disconnect","reason":"..."}   {"type":"reconnecting","attempt":2}
    {"type":"reconnected","attempt":2}     {"type":"mode_restored","mode":"erg","accepted":true}
    {"type":"control_result","mode":"erg","accepted":true,"reason":"accepted","result_code":1}
Client → bridge:
    {"cmd":"set_mode_erg","watts":220}
    {"cmd":"set_mode_resistance","level":5}
    {"cmd":"set_mode_sim","grade":3.5,"wind":0.0,"crr":0.0,"cw":0.0}

Missing telemetry fields are sent as null (device-agnostic: consumers always see
the same keys and learn from the value what the device reports).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import signal
import time

import websockets

from ftms_client import FtmsClient
from main import _safe_disconnect, scan_for_ftms, select_devices

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_SCAN_TIMEOUT = 10.0

# Command name → the mode label reported back in control_result frames.
_COMMAND_MODES = {
    "set_mode_erg": "erg",
    "set_mode_resistance": "resistance",
    "set_mode_sim": "sim",
}


def capabilities_dict(client: FtmsClient) -> dict:
    """Capabilities as discovered from the device's own FTMS characteristics.

    Ranges are [min, max, step] or null when the device doesn't report that
    setting; nothing is assumed from the model name (device-agnostic invariant).
    """
    def rng(r):
        return None if r is None else [r.min_value, r.max_value, r.step]

    return {
        "supports_target_power": client.supports_erg,
        "supports_target_resistance": client.supports_resistance,
        "supports_target_gradient": client.supports_sim,
        "power_range": rng(client.power_range),
        "resistance_range": rng(client.resistance_range),
    }


def connect_frame(client: FtmsClient) -> dict:
    return {"type": "connect", "capabilities": capabilities_dict(client)}


def telemetry_frame(sample: dict, timestamp: float) -> dict:
    """Normalize a parsed Indoor Bike Data sample to the stable wire shape.

    Every key is always present; a field the device didn't report is null (per
    the M0.6 decision) so consumers never have to distinguish "absent" from
    "missing key".
    """
    return {
        "type": "telemetry",
        "power": sample.get("power_instant_w"),
        "cadence": sample.get("cadence_instant_rpm"),
        "speed": sample.get("speed_instant_kmh"),
        "heart_rate": sample.get("heart_rate_bpm"),
        "timestamp": timestamp,
    }


def control_result_frame(mode: str, result) -> dict:
    code = None if result.result_code is None else int(result.result_code)
    return {
        "type": "control_result",
        "mode": mode,
        "accepted": result.accepted,
        "reason": result.reason,
        "result_code": code,
    }


class Broadcaster:
    """Fan-out of bridge events/telemetry to every connected WebSocket client.

    Client-lib callbacks (telemetry notifications, the BLE disconnect callback)
    can fire off the event loop's thread, so they only enqueue via
    `call_soon_threadsafe`; a single async task drains the queue and sends. This
    keeps all `ws.send` awaits on the loop and off the callback threads.
    """

    def __init__(self) -> None:
        self.clients: set = set()
        self._queue: asyncio.Queue[dict] = asyncio.Queue()

    def event_handler(self, loop):
        def on_event(event: dict) -> None:
            loop.call_soon_threadsafe(self._queue.put_nowait, event)
        return on_event

    def telemetry_handler(self, loop):
        def on_sample(sample: dict) -> None:
            frame = telemetry_frame(sample, time.monotonic())
            loop.call_soon_threadsafe(self._queue.put_nowait, frame)
        return on_sample

    async def run(self) -> None:
        while True:
            frame = await self._queue.get()
            text = json.dumps(frame)
            for ws in list(self.clients):
                try:
                    await ws.send(text)
                except Exception:
                    # Dead/closing socket; its handler's finally will remove it.
                    self.clients.discard(ws)


def _to_int_watts(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"watts must be a number, got {value!r}")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"watts must be a whole number, got {value}")
    return int(value)


async def _dispatch(client: FtmsClient, cmd: str, msg: dict):
    if cmd == "set_mode_erg":
        return await client.set_mode_erg(_to_int_watts(msg.get("watts")))
    if cmd == "set_mode_resistance":
        return await client.set_mode_resistance(float(msg.get("level")))
    # set_mode_sim
    return await client.set_mode_sim(
        float(msg.get("grade")),
        float(msg.get("wind", 0.0)),
        float(msg.get("crr", 0.0)),
        float(msg.get("cw", 0.0)),
    )


async def handle_command(client: FtmsClient, message: str, *,
                         allow_control: bool, lock: asyncio.Lock) -> dict:
    """Parse and (if permitted) execute one client → bridge command.

    Always returns a frame to send back to the requesting client. Refuses
    unknown commands and, when control is disabled, refuses every command
    without touching the hardware.
    """
    try:
        msg = json.loads(message)
    except (ValueError, TypeError):
        return {"type": "error", "reason": "invalid JSON"}
    if not isinstance(msg, dict):
        return {"type": "error", "reason": "expected a JSON object"}

    cmd = msg.get("cmd")
    mode = _COMMAND_MODES.get(cmd)
    if mode is None:
        return {"type": "error", "reason": f"unknown command: {cmd!r}"}

    if not allow_control:
        return {
            "type": "control_result", "mode": mode, "accepted": False,
            "reason": "control disabled (start the server with --allow-control)",
            "result_code": None,
        }

    # Serialize control writes so two clients can't interleave control-point
    # request/response exchanges on the single shared connection.
    async with lock:
        try:
            result = await _dispatch(client, cmd, msg)
        except (ValueError, TypeError) as exc:
            return {"type": "control_result", "mode": mode, "accepted": False,
                    "reason": f"bad parameters: {exc}", "result_code": None}
    return control_result_frame(mode, result)


async def serve(client: FtmsClient, broadcaster: Broadcaster, *,
                host: str, port: int, allow_control: bool) -> None:
    """Run the WebSocket server until cancelled. `client` must be connected."""
    loop = asyncio.get_running_loop()
    lock = asyncio.Lock()
    bc_task = asyncio.create_task(broadcaster.run())
    await client.start_telemetry(broadcaster.telemetry_handler(loop))

    async def handler(ws) -> None:
        broadcaster.clients.add(ws)
        try:
            # Greet a (re)joining client with current capabilities so late
            # joiners don't have to wait for the next connect event.
            if client.is_connected:
                await ws.send(json.dumps(connect_frame(client)))
            async for message in ws:
                reply = await handle_command(
                    client, message, allow_control=allow_control, lock=lock)
                await ws.send(json.dumps(reply))
        except websockets.ConnectionClosed:
            pass
        finally:
            broadcaster.clients.discard(ws)

    try:
        async with websockets.serve(handler, host, port):
            mode = "ENABLED" if allow_control else "disabled (telemetry only)"
            print(f"WebSocket bridge on ws://{host}:{port} — control {mode}")
            print("Ctrl-C to stop (releases the trainer).")
            await asyncio.Future()  # run until cancelled
    finally:
        bc_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await bc_task


async def run(args) -> int:
    print(f"Scanning for FTMS devices ({args.scan_timeout:.0f}s)…")
    devices = select_devices(await scan_for_ftms(args.scan_timeout),
                             args.address, args.name)
    if not devices:
        print("No matching FTMS device found.")
        return 1
    if len(devices) > 1:
        print(f"{len(devices)} FTMS devices found; refusing to pick one. "
              "Select one with --address (or --name):")
        for dev, _ in devices:
            print(f"  {dev.address}  {dev.name}")
        return 2

    dev, adv = devices[0]
    broadcaster = Broadcaster()
    loop = asyncio.get_running_loop()
    client = FtmsClient(dev, adv, on_event=broadcaster.event_handler(loop))
    print(f"Connecting to {dev.name or '<unknown>'} [{dev.address}]…")
    try:
        await client.connect()
        print(f"Connected. Supported: erg={client.supports_erg} "
              f"resistance={client.supports_resistance} sim={client.supports_sim}")
        await serve(client, broadcaster, host=args.host, port=args.port,
                    allow_control=args.allow_control)
    finally:
        await _safe_disconnect(client)
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="FTMS bridge WebSocket server (M0.6).")
    p.add_argument("--host", default=DEFAULT_HOST,
                   help=f"Bind host (default {DEFAULT_HOST}; localhost-only for safety).")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--allow-control", action="store_true",
                   help="Accept set_mode_* commands (default: telemetry only).")
    p.add_argument("--address")
    p.add_argument("--name")
    p.add_argument("--scan-timeout", type=float, default=DEFAULT_SCAN_TIMEOUT)
    return p.parse_args()


async def main_async(args) -> int:
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, task.cancel)
    try:
        return await run(args)
    except asyncio.CancelledError:
        print("\nInterrupted — releasing device.")
        return 130


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main_async(parse_args())))
    except KeyboardInterrupt:
        raise SystemExit(130)
