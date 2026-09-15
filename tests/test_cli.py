"""Unit tests for ftmsbridge.cli — the shared CLI plumbing (params, config,
the signal guard's exit-code mapping, and mode dispatch)."""
import argparse
import asyncio
import logging

import pytest

from ftmsbridge import cli
from ftmsbridge.client import ControlMode
from ftmsbridge.config import DEFAULT_CONFIG
from ftmsbridge.discovery import DeviceSelectionError
from support import FakeFtmsClient


def test_mode_params_erg_requires_whole_watts():
    assert cli.mode_params("erg", 150) == {"watts": 150}
    assert cli.mode_params("erg", 150.0) == {"watts": 150}
    with pytest.raises(ValueError):
        cli.mode_params("erg", 150.5)


def test_mode_params_resistance_and_sim_keys():
    assert cli.mode_params("resistance", 5.0) == {"level": 5.0}
    assert cli.mode_params("sim", 3.5, wind=1.0, crr=0.004, cw=0.51) == {
        "grade": 3.5, "wind_speed_mps": 1.0, "crr": 0.004, "cw": 0.51,
    }


def test_config_from_args_overrides_only_exposed_fields():
    cf = cli.config_from_args(argparse.Namespace(host="0.0.0.0", port=9000,
                                                 scan_timeout=3.0))
    assert (cf.host, cf.port, cf.scan_timeout) == ("0.0.0.0", 9000, 3.0)
    # a field the subcommand doesn't expose keeps its default
    assert cf.control_timeout == DEFAULT_CONFIG.control_timeout


def test_config_from_args_missing_attrs_fall_back_to_defaults():
    cf = cli.config_from_args(argparse.Namespace())
    assert cf.host == DEFAULT_CONFIG.host
    assert cf.port == DEFAULT_CONFIG.port
    assert cf.scan_timeout == DEFAULT_CONFIG.scan_timeout


async def test_guard_returns_coroutine_result():
    async def ok():
        return 0
    assert await cli.guard(ok()) == 0


async def test_guard_maps_cancel_to_130():
    async def cancelled():
        raise asyncio.CancelledError
    assert await cli.guard(cancelled()) == 130


async def test_guard_maps_device_selection_error_to_its_code():
    async def ambiguous():
        raise DeviceSelectionError(2, "refusing to pick one")
    assert await cli.guard(ambiguous()) == 2


async def test_guard_maps_value_error_to_2():
    async def bad():
        raise ValueError("bad watts")
    assert await cli.guard(bad()) == 2


def test_setup_logging_verbose_enables_wire_logger():
    # --verbose surfaces the dedicated wire logger at DEBUG (BLE + WS traffic)…
    wire = logging.getLogger("ftmsbridge.wire")
    wire.setLevel(logging.NOTSET)
    try:
        cli.setup_logging(verbose=True)
        assert wire.level == logging.DEBUG
    finally:
        wire.setLevel(logging.NOTSET)


def test_setup_logging_quiet_leaves_wire_logger_unset():
    # …and without --verbose the wire logger inherits INFO, so DEBUG stays hidden.
    wire = logging.getLogger("ftmsbridge.wire")
    wire.setLevel(logging.NOTSET)
    try:
        cli.setup_logging(verbose=False)
        assert wire.level == logging.NOTSET
    finally:
        wire.setLevel(logging.NOTSET)


async def test_apply_mode_dispatches_to_client():
    fake = FakeFtmsClient()
    r = await cli.apply_mode(fake, ControlMode.ERG, {"watts": 150})
    assert r.accepted is True and fake.calls == [("erg", 150)]
    await cli.apply_mode(fake, ControlMode.RESISTANCE, {"level": 5})
    await cli.apply_mode(fake, ControlMode.SIM, {"grade": 3.0})
    assert fake.calls == [("erg", 150), ("resistance", 5), ("sim", 3.0, 0.0, 0.0, 0.0)]
