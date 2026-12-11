"""M0.6 WebSocket server — expose the live FTMS bridge over ws://127.0.0.1:8765.

Connects to the trainer (owned bleak connection, auto-reconnect), then serves a
localhost WebSocket that emits telemetry / connect / disconnect / reconnecting /
reconnected / mode_restored frames as JSON and (optionally) accepts `set_mode_*`
control commands.

    python -m ftmsbridge serve                    # telemetry only (safe default)
    python -m ftmsbridge serve --allow-control    # also accept set_mode_* commands
    python -m ftmsbridge serve --name D100 --port 8765

Safety:
- Bound to 127.0.0.1 only — the trainer is real hardware; control must never be
  reachable off-box.
- Control is OFF by default. Commands are refused with a `control_result`
  (accepted=false) unless the server was started with `--allow-control`.
- Even with control enabled, every command still passes the client-side
  capability + range gating (nothing out-of-range/unsupported reaches the wire),
  and the device is released on exit.

Wire format (docs/phase-0-specs.md §3). Bridge → client:
    {"type":"connect","capabilities":{...},"mode":"none"}   (+ disconnect if the trainer is down)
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

import asyncio
import contextlib
import json
import logging
import time

import websockets

from .client import FtmsClient, ModeResult
from .config import DEFAULT_CONFIG, BridgeConfig
from .discovery import safe_disconnect, select_single_device

log = logging.getLogger(__name__)
# Wire traffic (WebSocket frames sent/received) — surfaced by `--verbose` via the
# dedicated `ftmsbridge.wire` logger (see cli.setup_logging).
wire = logging.getLogger("ftmsbridge.wire")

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
        "gradient_range": rng(client.inclination_range),
    }


def connect_frame(client: FtmsClient) -> dict:
    # `mode` lets a (re)joining client learn the active mode: still set after a WS
    # blip, "none" after a bridge restart. `name` is the trainer's advertised name
    # (null when it has none), for display only.
    return {"type": "connect", "name": client.name,
            "capabilities": capabilities_dict(client),
            "mode": client.current_mode.value}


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


def control_result_frame(mode: str, result: ModeResult) -> dict:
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
            wire.debug("WS → %s", text)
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
                         allow_control: bool) -> dict:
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

    def refused(reason: str) -> dict:
        return {"type": "control_result", "mode": mode, "accepted": False,
                "reason": reason, "result_code": None}

    if not client.is_connected:
        return refused("not connected to the trainer (reconnecting?)")
    # Control-point exchanges are serialized inside FtmsClient (shared with the
    # reconnect restore). Any failure becomes a refusal, never a dropped socket.
    try:
        result = await _dispatch(client, cmd, msg)
    except (ValueError, TypeError, OverflowError) as exc:
        return refused(f"bad parameters: {exc}")
    except Exception as exc:
        log.warning("control command %s failed: %r", cmd, exc)
        return refused(f"control failed: {exc!r}")
    return control_result_frame(mode, result)


async def serve(client: FtmsClient, broadcaster: Broadcaster, *,
                allow_control: bool, config: BridgeConfig = DEFAULT_CONFIG) -> None:
    """Run the WebSocket server until cancelled. `client` must be connected."""
    host, port = config.host, config.port
    loop = asyncio.get_running_loop()
    bc_task = asyncio.create_task(broadcaster.run())
    await client.start_telemetry(broadcaster.telemetry_handler(loop))

    async def handler(ws) -> None:
        broadcaster.clients.add(ws)
        try:
            # Always greet a (re)joining client with capabilities + mode (read at
            # the initial connect, before serve() starts). If the trainer is down
            # right now, say so at once, so a mid-reconnect joiner still has caps
            # and the right state when the later `reconnected` arrives.
            greetings = [connect_frame(client)]
            if not client.is_connected:
                greetings.append({"type": "disconnect", "reason": "trainer reconnecting"})
            for frame in greetings:
                text = json.dumps(frame)
                wire.debug("WS → %s", text)
                await ws.send(text)
            async for message in ws:
                wire.debug("WS ← %s", message)
                reply = await handle_command(
                    client, message, allow_control=allow_control)
                reply_text = json.dumps(reply)
                wire.debug("WS → %s", reply_text)
                await ws.send(reply_text)
        except websockets.ConnectionClosed:
            pass
        finally:
            broadcaster.clients.discard(ws)

    try:
        # origins=[None]: refuse any handshake carrying an Origin header. Browsers
        # always send one and ignore CORS for WebSockets, so without this any web
        # page could drive the trainer; Godot/ws_probe send none.
        async with websockets.serve(handler, host, port, origins=[None]):
            mode = "ENABLED" if allow_control else "disabled (telemetry only)"
            log.info("WebSocket bridge on ws://%s:%s — control %s", host, port, mode)
            log.info("Ctrl-C to stop (releases the trainer).")
            await asyncio.Future()  # run until cancelled
    finally:
        bc_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await bc_task


async def run_server(config: BridgeConfig, *, allow_control: bool,
                     address: str | None = None, name: str | None = None) -> int:
    """Select the trainer, connect, and serve the WebSocket until cancelled.

    Device selection (scan; prompt on a TTY, else strongest RSSI) is delegated to
    `select_single_device`, which raises `DeviceSelectionError` — the CLI guard
    turns that into the right exit code. The `finally` always releases the device.
    """
    dev, adv = await select_single_device(config, address, name)
    broadcaster = Broadcaster()
    loop = asyncio.get_running_loop()
    client = FtmsClient(dev, adv, on_event=broadcaster.event_handler(loop),
                        config=config)
    log.info("Connecting to %s [%s]…", dev.name or "<unknown>", dev.address)
    try:
        await client.connect()
        log.info("Connected. Supported: erg=%s resistance=%s sim=%s",
                 client.supports_erg, client.supports_resistance, client.supports_sim)
        await serve(client, broadcaster, config=config, allow_control=allow_control)
    finally:
        await safe_disconnect(client, config)
    return 0
