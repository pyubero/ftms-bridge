"""M0.5 session runner — a long-lived bridge session with auto-reconnect.

Connects to the trainer, optionally sets a control mode, streams telemetry, and
automatically recovers from unexpected disconnects (30 fast retries at 2 s, then
every 10 s for as long as it runs). Runs until Ctrl-C. Use it to test M0.5: start
it, then physically drop the trainer (power it off or walk it out of range) and
bring it back — the session should recover on its own and, if a mode was set,
re-apply it.

    python bridge_session.py                       # telemetry only
    python bridge_session.py --mode erg --value 120
    python bridge_session.py --mode sim --value 2.0 --name D100

Safety: releases the device on exit (which also stops auto-reconnect first, so it
won't fight an intentional shutdown). Setting a mode is a control write and needs
the trainer free (Zwift disconnected).
"""
import argparse
import asyncio
import contextlib
import signal
import time

from ftms_client import ControlMode, FtmsClient
from main import _safe_disconnect, scan_for_ftms, select_devices

DEFAULT_SCAN_TIMEOUT = 10.0
_MODES = {"erg": ControlMode.ERG, "resistance": ControlMode.RESISTANCE,
          "sim": ControlMode.SIM}


def _make_event_printer():
    def on_event(ev: dict) -> None:
        t = ev.get("type")
        if t == "disconnect":
            print(f"  ⚠ DISCONNECT ({ev.get('reason')}) — reconnecting…")
        elif t == "reconnecting":
            print(f"  … reconnect attempt {ev['attempt']}")
        elif t == "reconnected":
            print(f"  ✓ RECONNECTED (after {ev['attempt']} attempt(s))")
        elif t == "mode_restored":
            print(f"  ↻ mode restored: {ev['mode']} accepted={ev['accepted']}")
        elif t == "reconnect_error":
            print(f"  · attempt {ev['attempt']} failed: {ev['error']}")
    return on_event


async def _apply_mode(client: FtmsClient, mode: ControlMode, value: float):
    if mode is ControlMode.ERG:
        return await client.set_mode_erg(int(value))
    if mode is ControlMode.RESISTANCE:
        return await client.set_mode_resistance(value)
    return await client.set_mode_sim(value)


async def run(args) -> int:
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
    client = FtmsClient(dev, adv, on_event=_make_event_printer())
    print(f"Connecting to {dev.name or '<unknown>'} [{dev.address}]…")
    try:
        await client.connect()
        print(f"Connected. Supported: erg={client.supports_erg} "
              f"resistance={client.supports_resistance} sim={client.supports_sim}")

        if args.mode:
            mode = _MODES[args.mode]
            result = await _apply_mode(client, mode, args.value)
            print(f"Set {mode.value} -> "
                  f"{'ACCEPTED' if result.accepted else 'REJECTED: ' + result.reason}")

        t0 = time.monotonic()

        def show(sample: dict) -> None:
            p = sample.get("power_instant_w")
            s = sample.get("speed_instant_kmh")
            print(f"[{time.monotonic()-t0:6.1f}s] power={p}W speed={s}km/h")

        await client.start_telemetry(show)
        print("Streaming telemetry. Drop the trainer to test reconnect; "
              "Ctrl-C to stop.")
        with contextlib.suppress(asyncio.CancelledError):
            while True:
                await asyncio.sleep(3600)
    finally:
        await _safe_disconnect(client)
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Long-lived FTMS bridge session (M0.5).")
    p.add_argument("--mode", choices=list(_MODES),
                   help="Optionally set a control mode on connect.")
    p.add_argument("--value", type=float, default=0.0,
                   help="Mode value (ERG watts | RESISTANCE level | SIM grade %%).")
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
        print("\nInterrupted — releasing device.")
        return 130


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main_async(parse_args())))
    except KeyboardInterrupt:
        raise SystemExit(130)
