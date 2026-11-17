"""Unit tests for ftmsbridge.discovery — device filtering + resolving several
FTMS trainers to one (prompt on a TTY, else strongest RSSI)."""
import dataclasses

import pytest

from ftmsbridge import discovery
from ftmsbridge.config import DEFAULT_CONFIG
from ftmsbridge.discovery import (DeviceSelectionError, select_devices,
                                  select_single_device)

# Most tests want the first scan to be decisive; only the retry test overrides.
NO_RETRY = dataclasses.replace(DEFAULT_CONFIG, acquire_timeout=0.0)


class _Dev:
    def __init__(self, address, name):
        self.address = address
        self.name = name


class _Adv:
    def __init__(self, rssi=None):
        self.rssi = rssi


def _devs(*specs):
    """Build (device, adv) tuples. Each spec is (address, name) or
    (address, name, rssi) — rssi defaults to None."""
    out = []
    for spec in specs:
        addr, name = spec[0], spec[1]
        rssi = spec[2] if len(spec) > 2 else None
        out.append((_Dev(addr, name), _Adv(rssi)))
    return out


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
        await select_single_device(NO_RETRY, None, None)
    assert ei.value.code == 1


async def test_select_single_retries_until_device_appears(monkeypatch):
    """A device not advertising on the first scan (e.g. a restart while the link
    is being freed) is found on a later scan."""
    scans = [[], []]  # empty twice, then the device shows up

    async def fake_scan(_timeout):
        return scans.pop(0) if scans else _devs(("AA:11", "D100"))

    async def fake_release(_address):  # don't shell out to bluetoothctl in tests
        pass

    monkeypatch.setattr(discovery, "_force_release_stale_link", fake_release)
    monkeypatch.setattr(discovery, "scan_for_ftms", fake_scan)
    # Generous window; the fake scan is instant, so it returns as soon as the
    # device appears (3rd scan) rather than actually waiting.
    cfg = dataclasses.replace(DEFAULT_CONFIG, acquire_timeout=60.0)
    dev, _adv = await select_single_device(cfg, "AA:11", None)
    assert dev.address == "AA:11"
    assert scans == []  # all three scans consumed


async def test_select_single_headless_picks_strongest_rssi(monkeypatch):
    """No TTY: several devices resolve to the strongest advertiser, on the first
    scan (no re-scan, no prompt)."""
    calls = []

    async def fake_scan(_timeout):
        calls.append(1)
        return _devs(("AA:11", "D100", -70), ("BB:22", "Kickr", -55),
                     ("CC:33", "Tacx", -90))

    monkeypatch.setattr(discovery, "_is_interactive", lambda: False)
    monkeypatch.setattr(discovery, "scan_for_ftms", fake_scan)
    cfg = dataclasses.replace(DEFAULT_CONFIG, acquire_timeout=60.0)
    dev, _adv = await select_single_device(cfg, None, None)
    assert dev.address == "BB:22"        # -55 dBm is strongest
    assert len(calls) == 1               # resolved without re-scanning


async def test_select_single_headless_missing_rssi_sorts_lowest(monkeypatch):
    """A device with no RSSI never wins over one that reports a value."""
    async def fake_scan(_timeout):
        return _devs(("AA:11", "D100", None), ("BB:22", "Kickr", -80))
    monkeypatch.setattr(discovery, "_is_interactive", lambda: False)
    monkeypatch.setattr(discovery, "scan_for_ftms", fake_scan)
    dev, _adv = await select_single_device(NO_RETRY, None, None)
    assert dev.address == "BB:22"


async def test_select_single_interactive_prompts_and_returns_choice(monkeypatch):
    """On a TTY, the operator's menu choice is used."""
    async def fake_scan(_timeout):
        return _devs(("AA:11", "D100"), ("BB:22", "Kickr"))
    monkeypatch.setattr(discovery, "_is_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "2")
    monkeypatch.setattr(discovery, "scan_for_ftms", fake_scan)
    dev, _adv = await select_single_device(DEFAULT_CONFIG, None, None)
    assert dev.address == "BB:22"


async def test_choose_interactively_reprompts_then_selects(monkeypatch):
    """Invalid entries re-prompt; the first valid index wins."""
    answers = iter(["x", "0", "9", "1"])  # only "1" is in range
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    devs = _devs(("AA:11", "D100"), ("BB:22", "Kickr"))
    dev, _adv = await discovery._choose_interactively(devs)
    assert dev.address == "AA:11"


async def test_choose_interactively_blank_aborts_code_2(monkeypatch):
    """A blank line cancels selection with exit code 2."""
    monkeypatch.setattr("builtins.input", lambda _prompt="": "")
    devs = _devs(("AA:11", "D100"), ("BB:22", "Kickr"))
    with pytest.raises(DeviceSelectionError) as ei:
        await discovery._choose_interactively(devs)
    assert ei.value.code == 2


async def test_select_single_exactly_one_returns_it(monkeypatch):
    async def fake_scan(_timeout):
        return _devs(("AA:11", "D100"))
    monkeypatch.setattr(discovery, "scan_for_ftms", fake_scan)
    dev, _adv = await select_single_device(DEFAULT_CONFIG, None, None)
    assert dev.address == "AA:11"


async def test_select_single_force_releases_link_on_retry(monkeypatch):
    """Address known + first scan empty (a hard-killed run may still hold the
    link): force-release the link, then the re-scan finds the freed device.
    The release happens only AFTER a failed scan, never before the first."""
    scans = [[]]  # empty once, then found
    order = []

    async def fake_scan(_timeout):
        order.append("scan")
        return scans.pop(0) if scans else _devs(("AA:11", "D100"))

    async def fake_release(address):
        order.append(f"release:{address}")

    monkeypatch.setattr(discovery, "_force_release_stale_link", fake_release)
    monkeypatch.setattr(discovery, "scan_for_ftms", fake_scan)
    cfg = dataclasses.replace(DEFAULT_CONFIG, acquire_timeout=60.0)
    dev, _adv = await select_single_device(cfg, "AA:11", None)
    assert dev.address == "AA:11"
    assert order == ["scan", "release:AA:11", "scan"]


async def test_select_single_no_force_release_when_found_first(monkeypatch):
    """The normal path (device advertising, found on the first scan) never
    touches the link."""
    released = []

    async def fake_scan(_timeout):
        return _devs(("AA:11", "D100"))

    async def fake_release(address):
        released.append(address)

    monkeypatch.setattr(discovery, "_force_release_stale_link", fake_release)
    monkeypatch.setattr(discovery, "scan_for_ftms", fake_scan)
    dev, _adv = await select_single_device(DEFAULT_CONFIG, "AA:11", None)
    assert dev.address == "AA:11"
    assert released == []


async def test_select_single_no_address_skips_force_release(monkeypatch):
    """Without an address we can't release by MAC; only re-scanning happens."""
    scans = [[]]
    released = []

    async def fake_scan(_timeout):
        return scans.pop(0) if scans else _devs(("AA:11", "D100"))

    async def fake_release(address):
        released.append(address)

    monkeypatch.setattr(discovery, "_force_release_stale_link", fake_release)
    monkeypatch.setattr(discovery, "scan_for_ftms", fake_scan)
    cfg = dataclasses.replace(DEFAULT_CONFIG, acquire_timeout=60.0)
    await select_single_device(cfg, None, None)
    assert released == []


async def test_force_release_is_best_effort(monkeypatch):
    """A missing bluetoothctl (or a raising library helper) must not propagate —
    startup has to proceed and just re-scan."""
    async def boom_close(*_a, **_kw):
        raise RuntimeError("library helper failed")

    async def boom_exec(*_a, **_kw):
        raise FileNotFoundError("bluetoothctl not installed")

    monkeypatch.setattr(discovery, "close_stale_connections_by_address", boom_close)
    monkeypatch.setattr(discovery.asyncio, "create_subprocess_exec", boom_exec)
    await discovery._force_release_stale_link("AA:11")  # must not raise


async def test_safe_disconnect_stops_reconnect_when_not_connected():
    """Mid-reconnect the client is 'not connected' but its reconnect task must
    still be cancelled, or it can re-grab the trainer during shutdown (C1)."""
    import asyncio

    from ftmsbridge.client import FtmsClient

    class _Dev:
        address = "AA:BB"
        name = "fake"
    c = FtmsClient(_Dev(), None)
    task = asyncio.create_task(asyncio.sleep(3600))
    c._reconnect_task = task
    assert not c.is_connected
    await discovery.safe_disconnect(c)
    assert task.cancelled()
    assert c._intentional
