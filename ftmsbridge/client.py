"""Owned-connection FTMS client for the live bridge (telemetry + control).

Per the architecture decision (CLAUDE.md), the live bridge holds its own bleak
connection and speaks FTMS directly rather than through pyftms (whose telemetry
parser crashes on this device's proprietary packet). This module ties together:

- connection (bleak + bleak-retry-connector, with stale-link cleanup),
- capability discovery read straight from the Fitness Machine Feature / range
  characteristics (so control is gated on what the device actually supports),
- telemetry via `ibd.parse_indoor_bike_data`,
- the mutually-exclusive mode model (ERG / RESISTANCE / SIM; docs/phase-1-specs.md §3) over the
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
import logging
import time
from enum import Enum
from typing import Callable, NamedTuple

from bleak import BleakScanner
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    close_stale_connections,
    establish_connection,
)

from . import control as ctl
from .config import DEFAULT_CONFIG, BridgeConfig
from .ibd import parse_indoor_bike_data

# Standard Bluetooth SIG UUIDs (protocol constants).
FEATURE_UUID = "00002acc-0000-1000-8000-00805f9b34fb"
INDOOR_BIKE_DATA_UUID = "00002ad2-0000-1000-8000-00805f9b34fb"
INCLINATION_RANGE_UUID = "00002ad5-0000-1000-8000-00805f9b34fb"
RESISTANCE_RANGE_UUID = "00002ad6-0000-1000-8000-00805f9b34fb"
POWER_RANGE_UUID = "00002ad8-0000-1000-8000-00805f9b34fb"
CONTROL_POINT_UUID = "00002ad9-0000-1000-8000-00805f9b34fb"

# Device Information Service (0x180A) characteristics — all optional. Read only
# by `discover` for its informational header (replaces pyftms's device_info).
_DEVICE_INFO_CHARS = {
    "manufacturer": "00002a29-0000-1000-8000-00805f9b34fb",
    "model": "00002a24-0000-1000-8000-00805f9b34fb",
    "serial": "00002a25-0000-1000-8000-00805f9b34fb",
    "hardware_rev": "00002a27-0000-1000-8000-00805f9b34fb",
    "firmware_rev": "00002a26-0000-1000-8000-00805f9b34fb",
    "software_rev": "00002a28-0000-1000-8000-00805f9b34fb",
}

# Wire traffic (BLE control-point + telemetry bytes) — surfaced by `--verbose`
# via the dedicated `ftmsbridge.wire` logger (see cli.setup_logging).
wire = logging.getLogger("ftmsbridge.wire")

# Target Setting Features flag bits (Feature characteristic, second uint32).
_SETTING_RESISTANCE = 1 << 2
_SETTING_POWER = 1 << 3
_SETTING_BIKE_SIMULATION = 1 << 13

# All tunables (control/disconnect timeouts, the M0.5 reconnect schedule, and the
# telemetry watchdog) now live on BridgeConfig — see config.py. Read them via
# self._cfg so one typed config surfaces every knob.

# Sentinel: distinguishes "caller didn't pass stale_timeout" (use the config
# value) from an explicit stale_timeout=None (disable the watchdog).
_USE_CONFIG = object()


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
    def __init__(self, dev, adv, *,
                 on_event: Callable[[dict], None] | None = None,
                 auto_reconnect: bool = True,
                 config: BridgeConfig = DEFAULT_CONFIG,
                 stale_timeout: float | None = _USE_CONFIG) -> None:
        self._dev = dev
        self._adv = adv
        self._cfg = config
        self._client: BleakClientWithServiceCache | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._has_control = False

        self._on_event = on_event
        self._auto_reconnect = auto_reconnect
        # None or <=0 disables the watchdog (for devices that pause telemetry idle);
        # default comes from the config unless the caller overrides it explicitly.
        st = config.telemetry_stale_timeout if stale_timeout is _USE_CONFIG else stale_timeout
        self._stale_timeout = st if (st and st > 0) else None
        self._intentional = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._reconnect_task: asyncio.Task | None = None
        self._watchdog_task: asyncio.Task | None = None
        self._last_sample_time: float | None = None
        self._caps_read = False
        self._telemetry_cb: Callable[[dict], None] | None = None
        self._last_command: tuple[ControlMode, bytes] | None = None
        # Serializes control-point exchanges (WS commands vs reconnect restore):
        # pending responses are keyed by opcode, so two in flight would collide.
        self._control_lock = asyncio.Lock()

        self.current_mode = ControlMode.NONE
        self.supports_erg = False
        self.supports_resistance = False
        self.supports_sim = False
        self.power_range: SettingRange | None = None
        self.resistance_range: SettingRange | None = None
        self.inclination_range: SettingRange | None = None

    # ── connection ────────────────────────────────────────────────────────
    @property
    def is_connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    @property
    def address(self) -> str:
        return self._dev.address

    @property
    def name(self) -> str | None:
        """The trainer's advertised Bluetooth name; None when it advertises none."""
        return self._dev.name

    def _emit(self, **event) -> None:
        if self._on_event is not None:
            with contextlib.suppress(Exception):
                self._on_event(event)

    async def connect(self) -> None:
        self._intentional = False
        self._loop = asyncio.get_running_loop()
        await self._establish()

    async def _teardown_client(self) -> None:
        """Best-effort close of the previous client before opening a new one.

        Clearing `self._client` first means the dead client's own disconnect
        callback is ignored (see `_on_ble_disconnect`), and disconnecting it drops
        any lingering notification subscription that would otherwise cause
        duplicate telemetry after a reconnect.
        """
        old = self._client
        self._client = None
        if old is None:
            return
        with contextlib.suppress(Exception):
            await asyncio.wait_for(old.disconnect(), self._cfg.disconnect_timeout)

    async def _establish(self) -> None:
        """(Re)open the connection and restore subscriptions. Used by both the
        initial connect and each reconnect attempt."""
        await self._teardown_client()
        await close_stale_connections(self._dev)
        self._client = await establish_connection(
            BleakClientWithServiceCache, self._dev,
            self._dev.name or self._dev.address,
            disconnected_callback=self._on_ble_disconnect,
        )
        if not self._caps_read:
            await self._read_capabilities()
            self._caps_read = True
        # Subscribe to control-point response indications before any write.
        await self._client.start_notify(CONTROL_POINT_UUID, self._on_control_indication)
        if self._telemetry_cb is not None:
            await self._subscribe_telemetry()

    async def disconnect(self) -> None:
        # Intentional teardown: stop auto-reconnect first so the disconnect
        # callback doesn't kick off a reconnect loop.
        self._intentional = True
        for task_attr in ("_reconnect_task", "_watchdog_task"):
            task = getattr(self, task_attr)
            if task is not None:
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task
                setattr(self, task_attr, None)
        if not self.is_connected:
            return
        assert self._client is not None
        with contextlib.suppress(Exception):
            await asyncio.wait_for(
                self._client.stop_notify(CONTROL_POINT_UUID), self._cfg.disconnect_timeout
            )
        try:
            await asyncio.wait_for(self._client.disconnect(), self._cfg.disconnect_timeout)
        finally:
            self._has_control = False

    # ── reconnection (M0.5) ───────────────────────────────────────────────
    def _on_ble_disconnect(self, client) -> None:
        # Sync callback from bleak. Ignore callbacks from a superseded client
        # (e.g. the old one we tear down while reconnecting) — only the current
        # connection's drop counts.
        if client is not self._client:
            return
        self._has_control = False
        if self._intentional or not self._auto_reconnect:
            return
        self._emit(type="disconnect", reason="unexpected")
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._launch_reconnect)

    def _launch_reconnect(self) -> None:
        if self._intentional or not self._auto_reconnect:
            return
        if self._reconnect_task is None or self._reconnect_task.done():
            assert self._loop is not None
            self._reconnect_task = self._loop.create_task(self._reconnect_loop())

    async def _reconnect_loop(self) -> None:
        attempt = 0
        while not self._intentional:
            attempt += 1
            self._emit(type="reconnecting", attempt=attempt)
            try:
                dev = await BleakScanner.find_device_by_address(
                    self._dev.address, timeout=self._cfg.reacquire_scan_timeout
                )
                if dev is not None:
                    self._dev = dev
                    await self._establish()
                    self._emit(type="reconnected", attempt=attempt)
                    await self._restore_session()
                    return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._emit(type="reconnect_error", attempt=attempt, error=repr(exc))
            delay = (self._cfg.reconnect_fast_delay
                     if attempt <= self._cfg.reconnect_fast_attempts
                     else self._cfg.reconnect_slow_delay)
            await asyncio.sleep(delay)

    async def _restore_session(self) -> None:
        # A fresh connection has no control grant; re-assert control and re-apply
        # the last active mode so ERG/SIM resume without manual intervention.
        self._has_control = False
        if self._last_command is not None:
            mode, command = self._last_command
            result = await self._apply(mode, command)
            self._emit(type="mode_restored", mode=mode.value,
                       accepted=result.accepted)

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
        if self.supports_sim:
            # The Supported Inclination Range (0x2AD5) is optional even when SIM
            # is supported (some trainers omit it), so read it defensively — stays
            # None and is reported as null when the device doesn't expose it.
            # (The Van Rysel/Decathlon HT does report it: 0.0..6.0, step 0.1.)
            with contextlib.suppress(Exception):
                self.inclination_range = await self._read_range(INCLINATION_RANGE_UUID, 0.1)

    async def read_device_info(self) -> dict[str, str]:
        """Read the Device Information Service (0x180A) fields, if present.

        Every characteristic is optional, so each read is defensive — an absent
        field is simply omitted. Values are UTF-8 strings with trailing NULs
        stripped. Informational only (used by `discover`); never gates control.
        """
        assert self._client is not None
        info: dict[str, str] = {}
        for key, uuid in _DEVICE_INFO_CHARS.items():
            with contextlib.suppress(Exception):
                raw = await self._client.read_gatt_char(uuid)
                text = bytes(raw).decode("utf-8", "replace").rstrip("\x00").strip()
                if text:
                    info[key] = text
        return info

    async def _read_range(self, uuid: str, resolution: float) -> SettingRange:
        assert self._client is not None
        data = await self._client.read_gatt_char(uuid)  # 3 x sint16 LE
        if len(data) < 6:
            raise ValueError(f"range characteristic {uuid} too short: {bytes(data).hex()}")
        vals = [
            int.from_bytes(data[i:i + 2], "little", signed=True) * resolution
            for i in (0, 2, 4)
        ]
        return SettingRange(vals[0], vals[1], vals[2])

    # ── telemetry ─────────────────────────────────────────────────────────
    async def start_telemetry(self, on_sample: Callable[[dict], None]) -> None:
        # Remember the sink so a reconnect re-subscribes automatically.
        self._telemetry_cb = on_sample
        await self._subscribe_telemetry()
        if self._stale_timeout is not None and self._watchdog_task is None:
            self._watchdog_task = asyncio.create_task(self._telemetry_watchdog())

    async def _subscribe_telemetry(self) -> None:
        assert self._client is not None
        # Fresh baseline so the watchdog gives a grace period after (re)subscribe.
        self._last_sample_time = time.monotonic()

        def _cb(_char, data: bytearray) -> None:
            self._last_sample_time = time.monotonic()
            with contextlib.suppress(Exception):
                assert self._telemetry_cb is not None
                sample = parse_indoor_bike_data(bytes(data))
                wire.debug("BLE ← telemetry %s → %r", bytes(data).hex(), sample)
                self._telemetry_cb(sample)

        await self._client.start_notify(INDOOR_BIKE_DATA_UUID, _cb)

    async def _telemetry_watchdog(self) -> None:
        """Detect a vanished device from a telemetry gap, faster than BLE's own
        link-supervision timeout, and kick off a reconnect proactively."""
        while not self._intentional:
            await asyncio.sleep(self._cfg.telemetry_watchdog_interval)
            if not self.is_connected or self._last_sample_time is None:
                continue
            silent = time.monotonic() - self._last_sample_time
            if silent > self._stale_timeout:
                self._last_sample_time = None  # prevent repeat firing
                self._emit(type="disconnect",
                           reason=f"no telemetry for {silent:.1f}s (stale)")
                await self._teardown_client()
                self._launch_reconnect()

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
        wire.debug("BLE ← control-point %s (op=%#04x result=%r)",
                   bytes(data).hex(), request_op, result)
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
            wire.debug("BLE → control-point %s", command.hex())
            await self._client.write_gatt_char(CONTROL_POINT_UUID, command, response=True)
            return await asyncio.wait_for(fut, self._cfg.control_timeout)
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
        async with self._control_lock:
            return await self._apply_locked(mode, command)

    async def _apply_locked(self, mode: ControlMode, command: bytes) -> ModeResult:
        control = await self._ensure_control()
        if control != ctl.ResultCode.SUCCESS:
            return ModeResult(False, mode,
                              f"Request Control not granted ({control!r})", control)
        result = await self._write_and_wait(command)
        if result == ctl.ResultCode.SUCCESS:
            self.current_mode = mode
            # Remember it so a reconnect can re-apply the active setpoint.
            self._last_command = (mode, command)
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
