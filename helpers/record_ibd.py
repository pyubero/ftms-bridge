"""Diagnostic recorder for FTMS Indoor Bike Data (M0.3).

Connects directly with bleak (bypassing pyftms's parser, which raises on the
D100's packets), subscribes to the raw Indoor Bike Data characteristic (0x2AD2),
and for each notification records a monotonic timestamp, the raw hex, and this
repo's own parse result as JSON lines — while also printing a live telemetry line
so this doubles as the M0.3 "stream samples to the console" demonstration.

Run it with the trainer connected and *pedalling* so it emits live samples:

    python helpers/record_ibd.py                 # 20s, auto-picks the sole FTMS device
    python helpers/record_ibd.py --duration 30 --name D100
    python helpers/record_ibd.py --address 94:05:BB:04:49:68 --out session.jsonl

Safety (same as the bridge): strictly READ-ONLY — no control-point writes, so it
cannot change the trainer's state. The device is released on every exit path
(success, error, Ctrl-C / SIGTERM) so no stale BLE connection is left behind, and
if multiple FTMS devices are present it refuses to guess.
"""
import argparse
import asyncio
import contextlib
import json
import pathlib
import signal
import sys
import time

# This dev tool lives in helpers/ but imports the ftmsbridge package. Put the repo
# root (this file's parent's parent) on sys.path so `python helpers/record_ibd.py`
# works from anywhere, not only when the package is already importable.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from bleak_retry_connector import (
    BleakClientWithServiceCache,
    close_stale_connections,
    establish_connection,
)

from ftmsbridge.discovery import safe_disconnect, scan_for_ftms, select_devices
from ftmsbridge.ibd import parse_indoor_bike_data

# Standard Bluetooth SIG UUIDs (protocol constants, not device assumptions).
INDOOR_BIKE_DATA_UUID = "00002ad2-0000-1000-8000-00805f9b34fb"
FITNESS_MACHINE_FEATURE_UUID = "00002acc-0000-1000-8000-00805f9b34fb"

DEFAULT_SCAN_TIMEOUT = 10.0
DEFAULT_DURATION = 20.0


def _live_line(t: float, parsed: dict) -> str:
    power = parsed.get("power_instant_w")
    cadence = parsed.get("cadence_instant_rpm")
    speed = parsed.get("speed_instant_kmh")
    hr = parsed.get("heart_rate_bpm")
    leftover = parsed.get("leftover_hex")
    tail = f"  ⚠ LEFTOVER={leftover}" if leftover else ""
    return (f"[{t:6.2f}s] power={power}W cadence={cadence}rpm "
            f"speed={speed}km/h hr={hr} flags={parsed['flags']:#06x}{tail}")


async def record(
    address: str | None,
    name: str | None,
    scan_timeout: float,
    duration: float,
    out_path: str,
) -> int:
    print(f"Scanning for FTMS devices ({scan_timeout:.0f}s)…")
    devices = select_devices(await scan_for_ftms(scan_timeout), address, name)

    if not devices:
        print("No matching FTMS device found.")
        return 1
    if len(devices) > 1:
        print(f"{len(devices)} FTMS devices found; refusing to pick one. "
              "Select one with --address (or --name):")
        for dev, _ in devices:
            print(f"  {dev.address}  {dev.name}")
        return 2

    dev, adv = devices[0]

    # Clear any stale link to this device before we take it (recovery net).
    await close_stale_connections(dev)

    print(f"Connecting to {dev.name or '<unknown>'} [{dev.address}]…")
    client = await establish_connection(
        BleakClientWithServiceCache, dev, dev.name or dev.address
    )

    samples = 0
    try:
        feature = await client.read_gatt_char(FITNESS_MACHINE_FEATURE_UUID)
        print(f"Fitness Machine Feature (0x2ACC): {feature.hex()}")

        with open(out_path, "w") as fh:
            fh.write(json.dumps({
                "type": "meta",
                "device": dev.name,
                "address": dev.address,
                "feature_hex": feature.hex(),
                "wall_start": time.time(),
            }) + "\n")

            t0 = time.monotonic()

            def on_ibd(_char, data: bytearray) -> None:
                nonlocal samples
                ts = time.monotonic() - t0
                raw = bytes(data)
                try:
                    parsed = parse_indoor_bike_data(raw)
                    error = None
                except Exception as exc:  # record, never crash the callback
                    parsed, error = None, repr(exc)
                fh.write(json.dumps({
                    "type": "ibd",
                    "t": round(ts, 4),
                    "raw_hex": raw.hex(),
                    "len": len(raw),
                    "parsed": parsed,
                    "error": error,
                }) + "\n")
                samples += 1
                if parsed is not None:
                    print(_live_line(ts, parsed))
                else:
                    print(f"[{ts:6.2f}s] parse error: {error}  raw={raw.hex()}")

            await client.start_notify(INDOOR_BIKE_DATA_UUID, on_ibd)
            print(f"Recording {duration:.0f}s (pedal now) — Ctrl-C to stop early…")
            try:
                await asyncio.sleep(duration)
            except asyncio.CancelledError:
                print("\nStopping early…")

            with contextlib.suppress(Exception):
                await client.stop_notify(INDOOR_BIKE_DATA_UUID)
            fh.write(json.dumps({"type": "end", "samples": samples}) + "\n")

        print(f"Recorded {samples} sample(s) to {out_path}")
    finally:
        await safe_disconnect(client)
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Record raw FTMS Indoor Bike Data for analysis (M0.3)."
    )
    p.add_argument("--address", help="Only connect to this BLE address.")
    p.add_argument("--name", help="Only connect to devices whose name contains this.")
    p.add_argument("--scan-timeout", type=float, default=DEFAULT_SCAN_TIMEOUT)
    p.add_argument("--duration", type=float, default=DEFAULT_DURATION,
                   help=f"Seconds to record (default: {DEFAULT_DURATION:g}).")
    p.add_argument("--out", default=None,
                   help="Output JSONL path (default: ibd-<epoch>.jsonl).")
    return p.parse_args()


async def main_async(args: argparse.Namespace) -> int:
    out_path = args.out or f"ibd-{int(time.time())}.jsonl"
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, task.cancel)
    try:
        return await record(
            args.address, args.name, args.scan_timeout, args.duration, out_path
        )
    except asyncio.CancelledError:
        print("Interrupted — device released.")
        return 130


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main_async(parse_args())))
    except KeyboardInterrupt:
        raise SystemExit(130)
