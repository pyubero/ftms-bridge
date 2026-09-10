"""Unit tests for ftmsbridge.discovery — device filtering + the refuse-to-guess
safety rule (never auto-pick among multiple FTMS trainers)."""
import pytest

from ftmsbridge import discovery
from ftmsbridge.config import DEFAULT_CONFIG
from ftmsbridge.discovery import (DeviceSelectionError, select_devices,
                                  select_single_device)


class _Dev:
    def __init__(self, address, name):
        self.address = address
        self.name = name


def _devs(*specs):
    return [(_Dev(a, n), None) for a, n in specs]


def test_select_devices_no_filter_returns_all():
    devs = _devs(("AA:11", "D100"), ("BB:22", "Kickr"))
    assert select_devices(devs, None, None) == devs


def test_select_devices_by_address_case_insensitive():
    devs = _devs(("AA:BB:CC", "D100"), ("DD:EE:FF", "Kickr"))
    picked = select_devices(devs, "aa:bb:cc", None)
    assert len(picked) == 1 and picked[0][0].name == "D100"


def test_select_devices_by_name_substring():
    devs = _devs(("AA:11", "VANRYSEL-HT-6849"), ("BB:22", "Wahoo Kickr"))
    picked = select_devices(devs, None, "rysel")
    assert len(picked) == 1 and picked[0][0].address == "AA:11"


def test_select_devices_name_filter_skips_unnamed():
    devs = _devs(("AA:11", None), ("BB:22", "D100"))
    assert select_devices(devs, None, "d100") == [devs[1]]


async def test_select_single_none_found_raises_code_1(monkeypatch):
    async def fake_scan(_timeout):
        return []
    monkeypatch.setattr(discovery, "scan_for_ftms", fake_scan)
    with pytest.raises(DeviceSelectionError) as ei:
        await select_single_device(DEFAULT_CONFIG, None, None)
    assert ei.value.code == 1


async def test_select_single_ambiguous_refuses_code_2(monkeypatch):
    async def fake_scan(_timeout):
        return _devs(("AA:11", "D100"), ("BB:22", "Kickr"))
    monkeypatch.setattr(discovery, "scan_for_ftms", fake_scan)
    with pytest.raises(DeviceSelectionError) as ei:
        await select_single_device(DEFAULT_CONFIG, None, None)
    assert ei.value.code == 2
    assert "refusing to pick" in str(ei.value)


async def test_select_single_exactly_one_returns_it(monkeypatch):
    async def fake_scan(_timeout):
        return _devs(("AA:11", "D100"))
    monkeypatch.setattr(discovery, "scan_for_ftms", fake_scan)
    dev, _adv = await select_single_device(DEFAULT_CONFIG, None, None)
    assert dev.address == "AA:11"
