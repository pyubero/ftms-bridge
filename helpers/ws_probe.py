"""M0.6 probe — a plain WebSocket client for the bridge (verification helper).

Connects to the bridge, prints every frame it receives, and can optionally issue
one control command so you can confirm it reaches the trainer.

    python helpers/ws_probe.py                              # just watch telemetry/events
    python helpers/ws_probe.py --cmd set_mode_erg --watts 150
    python helpers/ws_probe.py --cmd set_mode_sim --grade 3.0
    python helpers/ws_probe.py --cmd set_mode_resistance --level 5

A control command needs the bridge started with --allow-control; otherwise the
bridge replies with a control_result rejection (which this prints). Ctrl-C to
stop.
"""
from __future__ import annotations

import argparse
import asyncio
import json

import websockets


def build_command(args) -> dict | None:
    if not args.cmd:
        return None
    if args.cmd == "set_mode_erg":
        return {"cmd": "set_mode_erg", "watts": args.watts}
    if args.cmd == "set_mode_resistance":
        return {"cmd": "set_mode_resistance", "level": args.level}
    return {"cmd": "set_mode_sim", "grade": args.grade,
            "wind": args.wind, "crr": args.crr, "cw": args.cw}


async def run(args) -> int:
    url = f"ws://{args.host}:{args.port}"
    print(f"Connecting to {url}…")
    async with websockets.connect(url) as ws:
        print("Connected. Printing frames (Ctrl-C to stop).")
        command = build_command(args)
        if command is not None:
            await ws.send(json.dumps(command))
            print(f"→ sent {command}")
        async for message in ws:
            print(f"← {message}")
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Probe the FTMS bridge WebSocket (M0.6).")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--cmd", choices=["set_mode_erg", "set_mode_resistance",
                                     "set_mode_sim"])
    p.add_argument("--watts", type=int, default=150)
    p.add_argument("--level", type=float, default=5.0)
    p.add_argument("--grade", type=float, default=0.0)
    p.add_argument("--wind", type=float, default=0.0)
    p.add_argument("--crr", type=float, default=0.0)
    p.add_argument("--cw", type=float, default=0.0)
    return p.parse_args()


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(run(parse_args())))
    except KeyboardInterrupt:
        raise SystemExit(130)
