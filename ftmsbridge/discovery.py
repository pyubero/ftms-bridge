"""BLE discovery + safe release — the device-plumbing every entry point shares.

Selection is device-agnostic: a device qualifies by advertising the standard FTMS
service (0x1826), never by name or model. `safe_disconnect` guarantees the
(often single-channel) trainer is released on every exit path.

Before M0.8 these helpers lived in `main.py` and were imported as
`from main import …` by every tool, coupling all of them to the discovery CLI.
They live here now so the CLI and the library don't import each other's mains.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import threading
import time

from bleak import BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak_retry_connector import close_stale_connections_by_address

from .config import DEFAULT_CONFIG, BridgeConfig

log = logging.getLogger(__name__)

# Standard Bluetooth SIG-assigned UUID for the Fitness Machine Service (0x1826).
# A protocol constant, not a per-device assumption — it is how any FTMS-compliant
# device announces itself.
FTMS_SERVICE_UUID = "00001826-0000-1000-8000-00805f9b34fb"

# FTMS advertisement Service Data layout (SIG "Fitness Machine" AD type):
#   byte 0    : Flags (bit 0 = Fitness Machine Available)
#   bytes 1-2 : Fitness Machine Type — a uint16 LE bitfield, one bit per type.
# We render the set bits to the SIG names (matching pyftms's MachineType.name),
# so `discover` still prints the machine type without depending on pyftms.
_MACHINE_TYPE_BITS = (
    "TREADMILL",       # bit 0
    "CROSS_TRAINER",   # bit 1
    "STEP_CLIMBER",    # bit 2
    "STAIR_CLIMBER",   # bit 3
    "ROWER",           # bit 4
    "INDOOR_BIKE",     # bit 5
)


def fitness_machine_type(adv: AdvertisementData) -> str:
    """Machine type from the FTMS advertisement service data (e.g. INDOOR_BIKE).

    Returns "UNKNOWN" when the device doesn't advertise FTMS service data or no
    type bit is set; joins multiple set bits with "|" (rare). Pure and defensive
    so a short/absent field never raises — it just yields "UNKNOWN".
    """
    data = (adv.service_data or {}).get(FTMS_SERVICE_UUID)
    if not data or len(data) < 3:
        return "UNKNOWN"
    type_bits = int.from_bytes(data[1:3], "little")
    names = [name for i, name in enumerate(_MACHINE_TYPE_BITS) if type_bits & (1 << i)]
    return "|".join(names) if names else "UNKNOWN"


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
    2 = the operator declined to pick one at the interactive menu.
    """

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _is_interactive() -> bool:
    """Whether we can prompt a human — a real TTY on stdin. Wrapped so tests
    can monkeypatch it (and so headless runs never block on input())."""
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except Exception:
        return False


def _rssi(entry: tuple[BLEDevice, AdvertisementData]) -> float:
    """Signal strength for ranking; a missing RSSI sorts as weakest."""
    adv = entry[1]
    value = getattr(adv, "rssi", None)
    return value if value is not None else float("-inf")


def _choose_by_rssi(
    devices: list[tuple[BLEDevice, AdvertisementData]],
) -> tuple[BLEDevice, AdvertisementData]:
    """Headless resolution: pick the strongest advertiser (nearest device).

    This is a deliberate relaxation of the old refuse-on-ambiguous rule for
    unattended starts (see CLAUDE.md). `--address`/`--name` still override and
    never reach here; the pick is logged loudly so a wrong grab is visible.
    """
    chosen = max(devices, key=_rssi)
    others = ", ".join(f"{d.address} ({d.name})" for d, _ in devices if d is not chosen[0])
    log.warning("No TTY and %d FTMS devices in range — auto-selected %s [%s] "
                "(strongest signal). Others: %s. Pin one with --address to override.",
                len(devices), chosen[0].name or "<unknown>", chosen[0].address, others)
    return chosen


async def _input_async(prompt: str) -> str:
    """input() off the event loop in a daemon thread (EOF → "").

    Not run_in_executor: a cancelled await there leaves the executor thread
    blocked in input(), and asyncio.run's executor shutdown waits on it — so
    Ctrl-C at the menu would hang until Enter. A daemon thread dies with us."""
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[str] = loop.create_future()

    def deliver(value: str) -> None:
        if not fut.done():
            fut.set_result(value)

    def read() -> None:
        try:
            value = input(prompt)
        except EOFError:
            value = ""
        with contextlib.suppress(RuntimeError):  # loop already closed
            loop.call_soon_threadsafe(deliver, value)

    threading.Thread(target=read, daemon=True).start()
    return await fut


async def _choose_interactively(
    devices: list[tuple[BLEDevice, AdvertisementData]],
) -> tuple[BLEDevice, AdvertisementData]:
    """Prompt the operator to choose one of several FTMS devices.

    Reads the choice off the event loop (input() in a thread) so the menu never
    stalls the loop. Re-prompts on invalid input; a blank line or EOF aborts.
    """
    print("\nMultiple FTMS devices found — choose one:")
    for i, (dev, adv) in enumerate(devices, 1):
        rssi = getattr(adv, "rssi", None)
        rssi_txt = f"RSSI {rssi} dBm" if rssi is not None else "RSSI n/a"
        print(f"  [{i}] {dev.name or '<unknown>':<24} {dev.address}  {rssi_txt}")

    while True:
        raw = (await _input_async(f"Enter 1-{len(devices)} (blank to cancel): ")).strip()
        if not raw:
            raise DeviceSelectionError(2, "No device selected.")
        if raw.isdigit() and 1 <= int(raw) <= len(devices):
            return devices[int(raw) - 1]
        print(f"  '{raw}' is not a valid choice.")


async def _resolve_multiple(
    devices: list[tuple[BLEDevice, AdvertisementData]],
) -> tuple[BLEDevice, AdvertisementData]:
    """Resolve >1 discovered devices to exactly one: ask a human when there's a
    terminal, otherwise auto-pick the strongest signal."""
    if _is_interactive():
        return await _choose_interactively(devices)
    return _choose_by_rssi(devices)


async def _bluetoothctl_disconnect(address: str) -> None:
    """Force BlueZ to drop any connection to `address` via `bluetoothctl`.

    A hard-killed prior run can leave BlueZ still holding the ACL link (the
    device shows Connected=yes). While "connected" the trainer never advertises,
    so a scan can't see it, and the library `close_stale_connections_by_address`
    proved unreliable here — its global BlueZ manager permanently no-ops for the
    process after a single D-Bus timeout, and its Disconnect is error-suppressed.
    `bluetoothctl disconnect` tears the link down reliably. Best-effort and
    bounded: no bluetoothctl / not connected / a hang are all fine — we re-scan.
    """
    proc = await asyncio.create_subprocess_exec(
        "bluetoothctl", "disconnect", address,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await asyncio.wait_for(proc.wait(), 8.0)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()


async def _force_release_stale_link(address: str) -> None:
    """Best-effort teardown of a stale BLE link a killed prior run may still hold,
    so the trainer starts advertising again. Tries the library helper first, then
    the more reliable `bluetoothctl`. Never raises — startup must proceed."""
    with contextlib.suppress(Exception):
        await close_stale_connections_by_address(address)
    with contextlib.suppress(Exception):
        await _bluetoothctl_disconnect(address)


async def select_single_device(
    config: BridgeConfig, address: str | None, name: str | None
) -> tuple[BLEDevice, AdvertisementData]:
    """Scan, narrow, and resolve to exactly one device or raise.

    Shared by every entry point so the selection rule (prompt on a TTY, else
    auto-pick strongest RSSI, logged) lives in one place.

    Retries the scan for up to `config.acquire_timeout` while nothing is found. A
    device already advertising is found on the first scan and returned at once (no
    added latency). If the first scan is empty and the address is known, force any
    stale BLE link down (a hard-killed prior run can leave the device Connected=yes
    and therefore silent) so it re-advertises, then re-scan. When more than one
    device matches, resolve to exactly one via `_resolve_multiple` (prompt on a
    TTY, else strongest RSSI) — this happens only on the first selection; the
    caller reuses the returned address for every reconnect/retry after.
    """
    deadline = time.monotonic() + config.acquire_timeout
    while True:
        log.info("Scanning for FTMS devices (%.0fs)…", config.scan_timeout)
        devices = select_devices(await scan_for_ftms(config.scan_timeout), address, name)
        if len(devices) > 1:
            return await _resolve_multiple(devices)
        if devices:
            return devices[0]
        if time.monotonic() >= deadline:
            raise DeviceSelectionError(1, "No matching FTMS device found.")
        # Not found. When we know the address, drop any stale link BlueZ may still
        # hold from a killed prior run (a "connected" device never advertises, so
        # the scan can't see it) before re-scanning.
        if address:
            await _force_release_stale_link(address)
        log.info("Target not found; freeing any stale BLE link and re-scanning…")


async def safe_disconnect(machine, config: BridgeConfig = DEFAULT_CONFIG) -> None:
    """Release the trainer on every exit path.

    Bounded and error-tolerant so cleanup can neither hang nor mask the original
    cause. Duck-typed: accepts anything with `is_connected`, `disconnect()`, and
    `address` — our `FtmsClient` and the raw bleak client the dev helpers use.

    Always calls `disconnect()`, even when not connected: a client mid-reconnect
    is "not connected" but still has a reconnect task that must be stopped, or it
    can re-grab the trainer during shutdown.
    """
    was_connected = machine.is_connected
    try:
        # 2x: FtmsClient.disconnect() makes two waits of disconnect_timeout each.
        await asyncio.wait_for(
            machine.disconnect(), 2 * config.disconnect_timeout
        )
        if was_connected:
            log.info("Disconnected from %s.", machine.address)
    except asyncio.CancelledError:
        log.warning("Disconnect interrupted; the next run clears stale links "
                    "before connecting.")
        raise
    except Exception as exc:  # cleanup must never raise
        log.warning("Error while disconnecting: %r — the next run clears stale "
                    "links before connecting.", exc)
