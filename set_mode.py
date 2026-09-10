"""M0.4 control-point tool — set an FTMS mode (ERG / RESISTANCE / SIM).

DEFAULT IS A DRY RUN: it only prints the exact bytes it *would* send; nothing
touches the trainer. Add --execute to actually connect and write.

    python set_mode.py erg 150                  # dry run: preview the bytes
    python set_mode.py erg 150 --execute        # live: set ERG 150 W, then observe
    python set_mode.py resistance 5 --execute
    python set_mode.py sim 3.5 --execute
    python set_mode.py sim 3.5 --wind 1.0 --crr 0.004 --cw 0.51 --execute

Live mode (--execute) needs the trainer free — the D100 is single-channel, so
disconnect Zwift first. It requests control, sends the setpoint, waits for the
machine's acknowledgement, streams telemetry briefly so the effect is
observable, then releases the device. Unsupported modes / out-of-range values are
reported as rejected without sending anything.
"""
import argparse
import asyncio
import contextlib
import signal
import time

from ftms_client import ControlMode, FtmsClient, build_command_plan
from main import _safe_disconnect, scan_for_ftms, select_devices

DEFAULT_SCAN_TIMEOUT = 10.0
DEFAULT_OBSERVE = 8.0

_MODES = {"erg": ControlMode.ERG, "resistance": ControlMode.RESISTANCE,
          "sim": ControlMode.SIM}


def _params_from_args(args) -> dict:
    if args.mode == "erg":
        if args.value != int(args.value):
            raise ValueError(f"ERG watts must be a whole number, got {args.value}")
        return {"watts": int(args.value)}
    if args.mode == "resistance":
        return {"level": args.value}
    return {"grade": args.value, "wind_speed_mps": args.wind,
            "crr": args.crr, "cw": args.cw}


def print_plan(mode: ControlMode, params: dict) -> None:
    print("Command plan (opcode + little-endian params):")
    for label, cmd in build_command_plan(mode, **params):
        print(f"  {cmd.hex():<20} {label}")


async def _apply_mode(client: FtmsClient, mode: ControlMode, params: dict):
    if mode is ControlMode.ERG:
        return await client.set_mode_erg(params["watts"])
    if mode is ControlMode.RESISTANCE:
        return await client.set_mode_resistance(params["level"])
    return await client.set_mode_sim(params["grade"], params["wind_speed_mps"],
                                     params["crr"], params["cw"])


async def run(args) -> int:
    mode = _MODES[args.mode]
    params = _params_from_args(args)

    if not args.execute:
        print("DRY RUN — nothing will be sent to the trainer "
              "(add --execute to go live).\n")
        print_plan(mode, params)
        return 0

    print(f"Scanning for FTMS devices ({args.scan_timeout:.0f}s)…")
    devices = select_devices(await scan_for_ftms(args.scan_timeout),
                             args.address, args.name)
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
    client = FtmsClient(dev, adv)
    print(f"Connecting to {dev.name or '<unknown>'} [{dev.address}]…")
    try:
        await client.connect()
        print(f"Supported: erg={client.supports_erg} "
              f"resistance={client.supports_resistance} sim={client.supports_sim}")
        print(f"Ranges: power={client.power_range} "
              f"resistance={client.resistance_range}")
        print()
        print(f"ABOUT TO SEND (live) — mode={mode.value} {params}")
        print_plan(mode, params)
        print()

        result = await _apply_mode(client, mode, params)
        verdict = "ACCEPTED" if result.accepted else "REJECTED"
        print(f"→ {verdict}: {result.reason} (result_code={result.result_code!r}); "
              f"current_mode={client.current_mode.value}")

        if result.accepted and args.observe > 0:
            print(f"\nObserving telemetry for {args.observe:.0f}s "
                  "(pedal to see the effect)…")
            t0 = time.monotonic()

            def show(sample: dict) -> None:
                p = sample.get("power_instant_w")
                s = sample.get("speed_instant_kmh")
                print(f"  [{time.monotonic()-t0:5.1f}s] power={p}W speed={s}km/h")

            await client.start_telemetry(show)
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.sleep(args.observe)
            await client.stop_telemetry()
    finally:
        await _safe_disconnect(client)
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Set an FTMS control mode (M0.4).")
    p.add_argument("mode", choices=list(_MODES))
    p.add_argument("value", type=float,
                   help="ERG: watts | RESISTANCE: level | SIM: grade %%")
    p.add_argument("--wind", type=float, default=0.0, help="SIM wind speed m/s")
    p.add_argument("--crr", type=float, default=0.0, help="SIM rolling coeff")
    p.add_argument("--cw", type=float, default=0.0, help="SIM wind coeff")
    p.add_argument("--execute", action="store_true",
                   help="Actually connect and write (default: dry run).")
    p.add_argument("--observe", type=float, default=DEFAULT_OBSERVE,
                   help=f"Seconds of telemetry after a live set (default {DEFAULT_OBSERVE:g}).")
    p.add_argument("--address")
    p.add_argument("--name")
    p.add_argument("--scan-timeout", type=float, default=DEFAULT_SCAN_TIMEOUT)
    return p.parse_args()


async def main_async(args) -> int:
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, task.cancel)
    try:
        return await run(args)
    except asyncio.CancelledError:
        print("\nInterrupted — device released.")
        return 130
    except ValueError as exc:
        print(f"Error: {exc}")
        return 2


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main_async(parse_args())))
    except KeyboardInterrupt:
        raise SystemExit(130)
