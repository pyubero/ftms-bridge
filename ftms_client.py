"""Owned-connection FTMS client for the live bridge (telemetry + control).

Per the architecture decision (CLAUDE.md), the live bridge holds its own bleak
connection and speaks FTMS directly rather than through pyftms (whose telemetry
parser crashes on this device's proprietary packet). This module ties together:

- connection (bleak + bleak-retry-connector, with stale-link cleanup),
- capability discovery read straight from the Fitness Machine Feature / range
  characteristics (so control is gated on what the device actually supports),
- telemetry via `ftms_ibd.parse_indoor_bike_data`,
- the SPECS §2.1 mutually-exclusive mode model (ERG / RESISTANCE / SIM) over the
  control point, with Request-Control, range gating, and acknowledgement.

Safety: a `set_mode_*` call is refused *before any bytes are sent* if the device
doesn't support that mode or the value is out of the device's reported range, and
every command waits for the machine's response indication — nothing is
fire-and-forget. Callers that only want to preview bytes use
`build_command_plan()` (pure, no I/O) instead of connecting.
"""
from __future__ import annotations

import asyncio
import contextlib
from enum import Enum
from typing import Callable, NamedTuple

from bleak_retry_connector import (
    BleakClientWithServiceCache,
    close_stale_connections,
    establish_connection,
)

import ftms_control as ctl
from ftms_ibd import parse_indoor_bike_data

# Standard Bluetooth SIG UUIDs (protocol constants).
FEATURE_UUID = "00002acc-0000-1000-8000-00805f9b34fb"
INDOOR_BIKE_DATA_UUID = "00002ad2-0000-1000-8000-00805f9b34fb"
INCLINATION_RANGE_UUID = "00002ad5-0000-1000-8000-00805f9b34fb"
RESISTANCE_RANGE_UUID = "00002ad6-0000-1000-8000-00805f9b34fb"
POWER_RANGE_UUID = "00002ad8-0000-1000-8000-00805f9b34fb"
CONTROL_POINT_UUID = "00002ad9-0000-1000-8000-00805f9b34fb"

# Target Setting Features flag bits (Feature characteristic, second uint32).
_SETTING_RESISTANCE = 1 << 2
_SETTING_POWER = 1 << 3
_SETTING_BIKE_SIMULATION = 1 << 13

CONTROL_TIMEOUT = 5.0
DISCONNECT_TIMEOUT = 5.0


class ControlMode(Enum):
    NONE = "none"
    ERG = "erg"
    RESISTANCE = "resistance"
    SIM = "sim"


class SettingRange(NamedTuple):
    min_value: float
    max_value: float
    step: float


class ModeResult(NamedTuple):
    accepted: bool
    mode: ControlMode
    reason: str
    result_code: ctl.ResultCode | int | None = None


def build_command_plan(mode: ControlMode, **params) -> list[tuple[str, bytes]]:
    """Pure preview of the exact bytes a mode change would send (no I/O).

    Always leads with Request Control, then the mode setpoint. Raises ValueError
    (via the encoders) on unencodable values, so a dry run catches bad input.
    """
    plan: list[tuple[str, bytes]] = [
        ("Request Control", ctl.encode_request_control()),
    ]
    if mode is ControlMode.ERG:
        watts = params["watts"]
        plan.append((f"Set Target Power {watts} W",
                     ctl.encode_set_target_power(watts)))
    elif mode is ControlMode.RESISTANCE:
        level = params["level"]
        plan.append((f"Set Target Resistance {level}",
                     ctl.encode_set_target_resistance(level)))
    elif mode is ControlMode.SIM:
        grade = params["grade"]
        wind = params.get("wind_speed_mps", 0.0)
        crr = params.get("crr", 0.0)
        cw = params.get("cw", 0.0)
        plan.append((
            f"Set Indoor Bike Simulation grade={grade}% "
            f"wind={wind}m/s crr={crr} cw={cw}",
            ctl.encode_set_indoor_bike_simulation(grade, wind, crr, cw),
        ))
    else:
        raise ValueError(f"cannot plan for mode {mode}")
    return plan


class FtmsClient:
    def __init__(self, dev, adv) -> None:
        self._dev = dev
        self._adv = adv
        self._client: BleakClientWithServiceCache | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._has_control = False

        self.current_mode = ControlMode.NONE
        self.supports_erg = False
        self.supports_resistance = False
        self.supports_sim = False
        self.power_range: SettingRange | None = None
        self.resistance_range: SettingRange | None = None

    # ── connection ────────────────────────────────────────────────────────
    @property
    def is_connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    @property
    def address(self) -> str:
        return self._dev.address

    async def connect(self) -> None:
        await close_stale_connections(self._dev)
        self._client = await establish_connection(
            BleakClientWithServiceCache, self._dev, self._dev.name or self._dev.address
        )
        await self._read_capabilities()
        # Subscribe to control-point response indications before any write.
        await self._client.start_notify(CONTROL_POINT_UUID, self._on_control_indication)

    async def disconnect(self) -> None:
        if not self.is_connected:
            return
        assert self._client is not None
        with contextlib.suppress(Exception):
            await asyncio.wait_for(
                self._client.stop_notify(CONTROL_POINT_UUID), DISCONNECT_TIMEOUT
            )
        try:
            await asyncio.wait_for(self._client.disconnect(), DISCONNECT_TIMEOUT)
        finally:
            self._has_control = False

    # ── capabilities ──────────────────────────────────────────────────────
    async def _read_capabilities(self) -> None:
        assert self._client is not None
        feature = await self._client.read_gatt_char(FEATURE_UUID)
        settings = int.from_bytes(feature[4:8], "little")
        self.supports_resistance = bool(settings & _SETTING_RESISTANCE)
        self.supports_erg = bool(settings & _SETTING_POWER)
        self.supports_sim = bool(settings & _SETTING_BIKE_SIMULATION)
        if self.supports_erg:
            self.power_range = await self._read_range(POWER_RANGE_UUID, 1.0)
        if self.supports_resistance:
            self.resistance_range = await self._read_range(RESISTANCE_RANGE_UUID, 0.1)

    async def _read_range(self, uuid: str, resolution: float) -> SettingRange:
        assert self._client is not None
        data = await self._client.read_gatt_char(uuid)  # 3 x sint16 LE
        vals = [
            int.from_bytes(data[i:i + 2], "little", signed=True) * resolution
            for i in (0, 2, 4)
        ]
        return SettingRange(vals[0], vals[1], vals[2])

    # ── telemetry ─────────────────────────────────────────────────────────
    async def start_telemetry(self, on_sample: Callable[[dict], None]) -> None:
        assert self._client is not None

        def _cb(_char, data: bytearray) -> None:
            with contextlib.suppress(Exception):
                on_sample(parse_indoor_bike_data(bytes(data)))

        await self._client.start_notify(INDOOR_BIKE_DATA_UUID, _cb)

    async def stop_telemetry(self) -> None:
        if self.is_connected:
            assert self._client is not None
            with contextlib.suppress(Exception):
                await self._client.stop_notify(INDOOR_BIKE_DATA_UUID)

    # ── control point ─────────────────────────────────────────────────────
    def _on_control_indication(self, _char, data: bytearray) -> None:
        try:
            request_op, result = ctl.parse_control_response(bytes(data))
        except ValueError:
            return
        fut = self._pending.get(request_op)
        if fut is not None and not fut.done():
            fut.set_result(result)

    async def _write_and_wait(self, command: bytes) -> ctl.ResultCode | int:
        assert self._client is not None
        expect_op = command[0]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[expect_op] = fut
        try:
            await self._client.write_gatt_char(CONTROL_POINT_UUID, command, response=True)
            return await asyncio.wait_for(fut, CONTROL_TIMEOUT)
        finally:
            self._pending.pop(expect_op, None)

    async def _ensure_control(self) -> ctl.ResultCode | int:
        if self._has_control:
            return ctl.ResultCode.SUCCESS
        result = await self._write_and_wait(ctl.encode_request_control())
        if result == ctl.ResultCode.SUCCESS:
            self._has_control = True
        return result

    async def _apply(self, mode: ControlMode, command: bytes) -> ModeResult:
        control = await self._ensure_control()
        if control != ctl.ResultCode.SUCCESS:
            return ModeResult(False, mode,
                              f"Request Control not granted ({control!r})", control)
        result = await self._write_and_wait(command)
        if result == ctl.ResultCode.SUCCESS:
            self.current_mode = mode
            return ModeResult(True, mode, "accepted", result)
        return ModeResult(False, mode, f"rejected by device ({result!r})", result)

    async def set_mode_erg(self, watts: int) -> ModeResult:
        if not self.supports_erg:
            return ModeResult(False, ControlMode.ERG,
                              "device does not support target power (ERG)",
                              ctl.ResultCode.NOT_SUPPORTED)
        if self.power_range and not (
            self.power_range.min_value <= watts <= self.power_range.max_value
        ):
            return ModeResult(False, ControlMode.ERG,
                              f"{watts} W outside device range "
                              f"{self.power_range.min_value:g}..{self.power_range.max_value:g}",
                              ctl.ResultCode.INVALID_PARAMETER)
        return await self._apply(ControlMode.ERG, ctl.encode_set_target_power(watts))

    async def set_mode_resistance(self, level: float) -> ModeResult:
        if not self.supports_resistance:
            return ModeResult(False, ControlMode.RESISTANCE,
                              "device does not support target resistance",
                              ctl.ResultCode.NOT_SUPPORTED)
        if self.resistance_range and not (
            self.resistance_range.min_value <= level <= self.resistance_range.max_value
        ):
            return ModeResult(False, ControlMode.RESISTANCE,
                              f"{level} outside device range "
                              f"{self.resistance_range.min_value:g}..{self.resistance_range.max_value:g}",
                              ctl.ResultCode.INVALID_PARAMETER)
        return await self._apply(ControlMode.RESISTANCE,
                                 ctl.encode_set_target_resistance(level))

    async def set_mode_sim(self, grade_percent: float, wind_speed_mps: float = 0.0,
                           crr: float = 0.0, cw: float = 0.0) -> ModeResult:
        if not self.supports_sim:
            return ModeResult(False, ControlMode.SIM,
                              "device does not support indoor bike simulation (SIM)",
                              ctl.ResultCode.NOT_SUPPORTED)
        command = ctl.encode_set_indoor_bike_simulation(
            grade_percent, wind_speed_mps, crr, cw
        )
        return await self._apply(ControlMode.SIM, command)
