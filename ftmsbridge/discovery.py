"""BLE discovery + safe release — the device-plumbing every entry point shares.

Selection is device-agnostic: a device qualifies by advertising the standard FTMS
service (0x1826), never by name or model. `_safe_disconnect` guarantees the
(often single-channel) trainer is released on every exit path.

Before M0.8 these helpers lived in `main.py` and were imported as
`from main import …` by every tool, coupling all of them to the discovery CLI.
They live here now so the CLI and the library don't import each other's mains.
"""
from __future__ import annotations

import asyncio
import logging

from bleak import BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from .config import DEFAULT_CONFIG, BridgeConfig

log = logging.getLogger(__name__)

# Standard Bluetooth SIG-assigned UUID for the Fitness Machine Service (0x1826).
# A protocol constant, not a per-device assumption — it is how any FTMS-compliant
# device announces itself.
FTMS_SERVICE_UUID = "00001826-0000-1000-8000-00805f9b34fb"


async def scan_for_ftms(
    timeout: float,
) -> list[tuple[BLEDevice, AdvertisementData]]:
    """Scan and return every device advertising the FTMS service."""
    found: dict[str, tuple[BLEDevice, AdvertisementData]] = {}

    def on_detect(dev: BLEDevice, adv: AdvertisementData) -> None:
        found[dev.address] = (dev, adv)

    # service_uuids filter keeps selection device-agnostic: match the FTMS
    # service, not a name or model.
    scanner = BleakScanner(on_detect, [FTMS_SERVICE_UUID])
    await scanner.start()
    try:
        await asyncio.sleep(timeout)
    finally:
        await scanner.stop()
    return list(found.values())


def select_devices(
    devices: list[tuple[BLEDevice, AdvertisementData]],
    address: str | None,
    name: str | None,
) -> list[tuple[BLEDevice, AdvertisementData]]:
    """Optionally narrow discovered devices by exact address / name substring."""
    if address:
        devices = [d for d in devices if d[0].address.lower() == address.lower()]
    if name:
        devices = [
            d for d in devices if d[0].name and name.lower() in d[0].name.lower()
        ]
    return devices


class DeviceSelectionError(Exception):
    """Raised when scan/select can't resolve exactly one device.

    Carries the process exit code the CLI should return: 1 = none found,
    2 = ambiguous (never auto-pick — connecting to the wrong single-channel
    trainer is exactly the dangerous connection we must avoid).
    """

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


async def select_single_device(
    config: BridgeConfig, address: str | None, name: str | None
) -> tuple[BLEDevice, AdvertisementData]:
    """Scan, narrow, and resolve to exactly one device or raise.

    Shared by every entry point so the refuse-if-ambiguous safety rule lives in
    one place instead of four copy-pasted blocks.
    """
    log.info("Scanning for FTMS devices (%.0fs)…", config.scan_timeout)
    devices = select_devices(await scan_for_ftms(config.scan_timeout), address, name)
    if not devices:
        raise DeviceSelectionError(1, "No matching FTMS device found.")
    if len(devices) > 1:
        listing = "\n".join(f"  {dev.address}  {dev.name}" for dev, _ in devices)
        raise DeviceSelectionError(
            2,
            f"{len(devices)} FTMS devices found; refusing to pick one. "
            f"Select one with --address (or --name):\n{listing}",
        )
    return devices[0]


async def safe_disconnect(machine) -> None:
    """Release the trainer on every exit path.

    Bounded and error-tolerant so cleanup can neither hang nor mask the original
    cause. Duck-typed: accepts anything with `is_connected`, `disconnect()`, and
    `address` — both the pyftms `FitnessMachine` (discovery) and our `FtmsClient`.
    """
    if not machine.is_connected:
        return
    try:
        await asyncio.wait_for(
            machine.disconnect(), DEFAULT_CONFIG.disconnect_timeout
        )
        log.info("Disconnected from %s.", machine.address)
    except asyncio.CancelledError:
        log.warning("Disconnect interrupted; the next run clears stale links "
                    "before connecting.")
        raise
    except Exception as exc:  # cleanup must never raise
        log.warning("Error while disconnecting: %r — the next run clears stale "
                    "links before connecting.", exc)
