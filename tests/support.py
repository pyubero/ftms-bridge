"""Shared test doubles + helpers (no real hardware, no BLE).

`FakeFtmsClient` implements just the surface `server.serve` / `handle_command`
use, and mirrors the real client's capability + range gating so the WS path can
be exercised end-to-end. `running_bridge` starts the real `serve()` on an
ephemeral localhost port with a real `websockets` server, so integration tests
talk to it over an actual socket.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import socket

import websockets

from ftmsbridge import control as ctl
from ftmsbridge.client import ControlMode, ModeResult, SettingRange
from ftmsbridge.config import BridgeConfig
from ftmsbridge.server import Broadcaster, serve


class FakeFtmsClient:
    """Minimal stand-in for FtmsClient — capabilities, telemetry sink, events,
    and mode setters that replicate the real reject-before-I/O gating."""

    def __init__(self, *, erg=True, resistance=True, sim=True,
                 power_range=SettingRange(50, 600, 1),
                 resistance_range=SettingRange(0, 10, 1),
                 inclination_range=None) -> None:
        self.supports_erg = erg
        self.supports_resistance = resistance
        self.supports_sim = sim
        self.power_range = power_range if erg else None
        self.resistance_range = resistance_range if resistance else None
        # Optional even when SIM is supported (often absent on real trainers).
        self.inclination_range = inclination_range if sim else None
        self.is_connected = True
        self.name = "Fake Trainer"
        self.current_mode = ControlMode.NONE
        self._on_event = None
        self._telemetry_cb = None
        self.calls: list[tuple] = []  # records every set_mode_* invocation

    # ── telemetry / events ────────────────────────────────────────────────
    async def start_telemetry(self, on_sample) -> None:
        self._telemetry_cb = on_sample

    def push_telemetry(self, sample: dict) -> None:
        assert self._telemetry_cb is not None, "start_telemetry not called yet"
        self._telemetry_cb(sample)

    def emit(self, **event) -> None:
        if self._on_event is not None:
            self._on_event(event)

    # ── mode setters (mirror the real gating: reject without I/O) ──────────
    async def set_mode_erg(self, watts: int) -> ModeResult:
        self.calls.append(("erg", watts))
        if not self.supports_erg:
            return ModeResult(False, ControlMode.ERG, "unsupported",
                              ctl.ResultCode.NOT_SUPPORTED)
        r = self.power_range
        if r and not (r.min_value <= watts <= r.max_value):
            return ModeResult(False, ControlMode.ERG, "out of range",
                              ctl.ResultCode.INVALID_PARAMETER)
        return ModeResult(True, ControlMode.ERG, "accepted", ctl.ResultCode.SUCCESS)

    async def set_mode_resistance(self, level: float) -> ModeResult:
        self.calls.append(("resistance", level))
        if not self.supports_resistance:
            return ModeResult(False, ControlMode.RESISTANCE, "unsupported",
                              ctl.ResultCode.NOT_SUPPORTED)
        return ModeResult(True, ControlMode.RESISTANCE, "accepted",
                          ctl.ResultCode.SUCCESS)

    async def set_mode_sim(self, grade, wind=0.0, crr=0.0, cw=0.0) -> ModeResult:
        self.calls.append(("sim", grade, wind, crr, cw))
        if not self.supports_sim:
            return ModeResult(False, ControlMode.SIM, "unsupported",
                              ctl.ResultCode.NOT_SUPPORTED)
        return ModeResult(True, ControlMode.SIM, "accepted", ctl.ResultCode.SUCCESS)


def free_port() -> int:
    """Grab an ephemeral free localhost port (tiny race, fine for tests)."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def _wait_listening(url: str, attempts: int = 100) -> None:
    for _ in range(attempts):
        try:
            async with websockets.connect(url):
                return
        except OSError:
            await asyncio.sleep(0.02)
    raise RuntimeError(f"bridge server never started at {url}")


@contextlib.asynccontextmanager
async def running_bridge(fake: FakeFtmsClient, *, allow_control: bool):
    """Start the real serve() on an ephemeral port with `fake` as the client.
    Yields the ws:// URL; tears the server down on exit."""
    cfg = BridgeConfig(port=free_port())
    broadcaster = Broadcaster()
    loop = asyncio.get_running_loop()
    fake._on_event = broadcaster.event_handler(loop)  # wire events → fan-out
    task = asyncio.create_task(
        serve(fake, broadcaster, config=cfg, allow_control=allow_control))
    url = f"ws://{cfg.host}:{cfg.port}"
    try:
        await _wait_listening(url)
        yield url
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def recv_until(ws, type_: str, timeout: float = 2.0) -> dict:
    """Read frames until one of the given `type` arrives, or time out."""
    async def _loop():
        while True:
            frame = json.loads(await ws.recv())
            if frame.get("type") == type_:
                return frame
    return await asyncio.wait_for(_loop(), timeout)
