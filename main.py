"""FTMS bridge entry point (Phase 0).

M0.2 — scan for an FTMS trainer, connect, and print the capabilities it
actually reports: the control-mode flags (ERG / RESISTANCE / SIM) and the
parameter ranges from the Fitness Machine Feature / Supported Range
characteristics.

Device-agnostic by design: a device qualifies by advertising the standard FTMS
service, never by its name or model, and every capability is read from the
device's own characteristics — assumed unsupported until the device reports it.

Safety: this milestone is strictly READ-ONLY. It reads static characteristics and
subscribes to notifications; it never writes the FTMS control point, so it cannot
change the trainer's state or "brick" it. The connected device is always released
on every exit path — success, error, or interrupt — so no stale BLE connection is
left holding the (often single-channel) trainer. Control-point writes arrive in
M0.4 with their own safeguards.

Later milestones (M0.3+) add telemetry streaming, the control point, reconnection,
and the WebSocket server.
"""
import argparse
import asyncio
import contextlib
import signal

from bleak import BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from pyftms import FitnessMachine, NotFitnessMachineError, get_client

# Standard Bluetooth SIG-assigned UUID for the Fitness Machine Service (0x1826).
# A protocol constant, not a per-device assumption — it is how any FTMS-compliant
# device announces itself.
FTMS_SERVICE_UUID = "00001826-0000-1000-8000-00805f9b34fb"

DEFAULT_SCAN_TIMEOUT = 10.0

# Upper bound on the graceful disconnect so cleanup can never hang the process.
DISCONNECT_TIMEOUT = 5.0

# SPECS §2.1 mode model → pyftms setting name → the range key that bounds the
# mode's target. SIM (gradient) support surfaces in pyftms as the Indoor Bike
# Simulation *component* settings (grade / wind_speed / rolling_resistance /
# wind_resistance), so `grade` — the gradient parameter — is the mode indicator.
# FTMS has no dedicated "gradient range" characteristic, so its closest
# device-reported bound is the inclination range (often absent).
MODES = (
    ("ERG (target power)", "target_power", "target_power"),
    ("RESISTANCE (target level)", "target_resistance", "target_resistance"),
    ("SIM (gradient)", "grade", "target_inclination"),
)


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


def format_capabilities(machine: FitnessMachine) -> str:
    """Render the connected machine's discovered capabilities as text."""
    settings = machine.supported_settings
    ranges = machine.supported_ranges

    lines = [
        "── Discovered capabilities ─────────────────────────────",
        f"Machine type : {machine.machine_type.name}",
        f"Name         : {machine.name}",
        f"Address      : {machine.address}",
        f"Device info  : {dict(machine.device_info)}",
        "Control modes (assumed unsupported until reported):",
    ]
    for label, setting_key, range_key in MODES:
        supported = setting_key in settings
        rng = ranges.get(range_key)
        if rng is None:
            rng_txt = "no range reported"
        else:
            rng_txt = f"{rng.min_value}..{rng.max_value} (step {rng.step})"
        mark = "x" if supported else " "
        lines.append(f"  [{mark}] {label:<26} range: {rng_txt}")

    lines.append(f"Raw supported settings : {list(settings)}")
    lines.append(
        "Raw supported ranges   : "
        f"{ {k: tuple(v) for k, v in ranges.items()} }"
    )
    lines.append("────────────────────────────────────────────────────────")
    return "\n".join(lines)


async def _safe_disconnect(machine: FitnessMachine) -> None:
    """Release the trainer on every exit path.

    Bounded and error-tolerant so cleanup can neither hang nor mask the original
    cause. If it can't disconnect cleanly, pyftms clears the stale link on the
    next connect anyway.
    """
    if not machine.is_connected:
        return
    try:
        await asyncio.wait_for(machine.disconnect(), DISCONNECT_TIMEOUT)
        print(f"Disconnected from {machine.address}.")
    except asyncio.CancelledError:
        print("Warning: disconnect interrupted; the next run clears stale links "
              "before connecting.")
        raise
    except Exception as exc:  # cleanup must never raise
        print(f"Warning: error while disconnecting: {exc!r} — the next run "
              "clears stale links before connecting.")


async def run(address: str | None, name: str | None, scan_timeout: float) -> int:
    print(f"Scanning for FTMS devices ({scan_timeout:.0f}s)…")
    devices = select_devices(await scan_for_ftms(scan_timeout), address, name)

    if not devices:
        print("No matching FTMS device found.")
        return 1

    if len(devices) > 1:
        # Never guess which trainer to hold — connecting to an unintended device
        # is exactly the dangerous connection we must avoid. Make the operator
        # disambiguate.
        print(f"{len(devices)} FTMS devices found; refusing to pick one. "
              "Select one with --address (or --name):")
        for dev, _ in devices:
            print(f"  {dev.address}  {dev.name}")
        return 2

    dev, adv = devices[0]

    try:
        machine = get_client(dev, adv)
    except NotFitnessMachineError:
        print(f"{dev.address} advertises FTMS but did not report a machine type "
              "in its advertisement; cannot open an FTMS client for it.")
        return 1

    print(f"Connecting to {dev.name or '<unknown>'} [{dev.address}]…")
    # Read-only: connect() reads static characteristics and subscribes to
    # notifications — no control-point writes. Whatever happens next, the finally
    # releases the device so no stale connection is left behind.
    try:
        await machine.connect()
        print(format_capabilities(machine))
    finally:
        await _safe_disconnect(machine)
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="FTMS bridge — scan, connect, and print capabilities (M0.2)."
    )
    p.add_argument("--address", help="Only connect to this BLE address.")
    p.add_argument(
        "--name", help="Only connect to devices whose name contains this substring."
    )
    p.add_argument(
        "--scan-timeout",
        type=float,
        default=DEFAULT_SCAN_TIMEOUT,
        help=f"BLE scan duration in seconds (default: {DEFAULT_SCAN_TIMEOUT:g}).",
    )
    return p.parse_args()


async def main_async(args: argparse.Namespace) -> int:
    # Turn SIGINT/SIGTERM into task cancellation so run()'s finally still runs and
    # the trainer is released before we exit. add_signal_handler is unavailable on
    # Windows (NotImplementedError) — there, asyncio.run's own KeyboardInterrupt
    # handling cancels the task and triggers the same cleanup.
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, task.cancel)
    try:
        return await run(args.address, args.name, args.scan_timeout)
    except asyncio.CancelledError:
        print("Interrupted — device released.")
        return 130


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main_async(parse_args())))
    except KeyboardInterrupt:
        raise SystemExit(130)
