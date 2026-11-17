"""Unit tests for FtmsClient's control gating and the pure command planner.

The safety rule (CLAUDE.md): a set_mode_* call is refused *before any bytes are
sent* if the device doesn't support that mode or the value is out of the reported
range. Those reject paths return without touching the (absent) BLE client, so we
can test them on a real FtmsClient with no connection — if the gate leaked, the
call would raise trying to do I/O instead of returning a clean rejection.
"""
import asyncio
from dataclasses import replace

import pytest

from ftmsbridge import control as ctl
from ftmsbridge.client import (ControlMode, FtmsClient, SettingRange,
                               build_command_plan)
from ftmsbridge.config import DEFAULT_CONFIG


class _Dev:
    address = "AA:BB:CC:DD:EE:FF"
    name = "fake-trainer"


def _client(**caps) -> FtmsClient:
    c = FtmsClient(_Dev(), None)
    c.supports_erg = caps.get("erg", True)
    c.supports_resistance = caps.get("resistance", True)
    c.supports_sim = caps.get("sim", True)
    c.power_range = caps.get("power_range", SettingRange(50, 600, 1))
    c.resistance_range = caps.get("resistance_range", SettingRange(0, 10, 1))
    return c


async def test_erg_unsupported_rejected_without_io():
    result = await _client(erg=False).set_mode_erg(150)
    assert result.accepted is False
    assert result.result_code is ctl.ResultCode.NOT_SUPPORTED


async def test_erg_out_of_range_rejected_without_io():
    result = await _client().set_mode_erg(9999)
    assert result.accepted is False
    assert result.result_code is ctl.ResultCode.INVALID_PARAMETER


async def test_resistance_unsupported_rejected():
    result = await _client(resistance=False).set_mode_resistance(5)
    assert result.accepted is False
    assert result.result_code is ctl.ResultCode.NOT_SUPPORTED


async def test_resistance_out_of_range_rejected():
    result = await _client().set_mode_resistance(99)
    assert result.accepted is False
    assert result.result_code is ctl.ResultCode.INVALID_PARAMETER


async def test_sim_unsupported_rejected():
    result = await _client(sim=False).set_mode_sim(3.0)
    assert result.accepted is False
    assert result.result_code is ctl.ResultCode.NOT_SUPPORTED


def test_build_command_plan_leads_with_request_control():
    plan = build_command_plan(ControlMode.ERG, watts=150)
    assert [label for label, _ in plan][0] == "Request Control"
    assert plan[0][1] == ctl.encode_request_control()
    assert plan[1][1] == ctl.encode_set_target_power(150)


def test_build_command_plan_resistance_and_sim():
    res = build_command_plan(ControlMode.RESISTANCE, level=5)
    assert res[1][1] == ctl.encode_set_target_resistance(5)
    sim = build_command_plan(ControlMode.SIM, grade=3.5, wind_speed_mps=1.0,
                             crr=0.004, cw=0.51)
    assert sim[1][1] == ctl.encode_set_indoor_bike_simulation(3.5, 1.0, 0.004, 0.51)


def test_config_threads_into_client():
    # default: watchdog stale timeout comes from config
    assert FtmsClient(_Dev(), None)._stale_timeout == DEFAULT_CONFIG.telemetry_stale_timeout
    # explicit None disables the watchdog
    assert FtmsClient(_Dev(), None, stale_timeout=None)._stale_timeout is None
    # a custom config is actually used
    cfg = replace(DEFAULT_CONFIG, telemetry_stale_timeout=5.0, control_timeout=9.0,
                  reconnect_fast_attempts=3)
    c = FtmsClient(_Dev(), None, config=cfg)
    assert c._stale_timeout == 5.0
    assert c._cfg.control_timeout == 9.0
    assert c._cfg.reconnect_fast_attempts == 3


async def test_watchdog_reconnect_respects_auto_reconnect_false():
    c = FtmsClient(_Dev(), None, auto_reconnect=False)
    c._loop = asyncio.get_running_loop()
    c._launch_reconnect()
    assert c._reconnect_task is None


async def test_short_range_read_raises():
    c = FtmsClient(_Dev(), None)

    class _Short:
        async def read_gatt_char(self, _uuid):
            return bytearray(b"\x00\x00\x58\x02")  # 4 bytes, need 6
    c._client = _Short()
    with pytest.raises(ValueError, match="too short"):
        await c._read_range("00002ad8-0000-1000-8000-00805f9b34fb", 1.0)


async def test_reconnect_loop_honours_cancellation_during_sleep(monkeypatch):
    """Cancelling the reconnect task while it sleeps must stop it (C1)."""
    from ftmsbridge import client as client_mod

    async def not_found(*_a, **_k):
        return None
    monkeypatch.setattr(client_mod.BleakScanner, "find_device_by_address", not_found)
    c = FtmsClient(_Dev(), None, config=replace(DEFAULT_CONFIG, reconnect_fast_delay=60))
    task = asyncio.create_task(c._reconnect_loop())
    await asyncio.sleep(0.05)  # now parked in the 60 s sleep
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=1)  # bounded: a regression must fail, not hang
    assert task in done and task.cancelled()


async def test_apply_serializes_control_exchanges():
    c = _client()
    active = peak = 0

    async def fake_locked(mode, _cmd):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return None
    c._apply_locked = fake_locked
    await asyncio.gather(c._apply(ControlMode.ERG, b"\x05"), c._apply(ControlMode.ERG, b"\x05"))
    assert peak == 1
