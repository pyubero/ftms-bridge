"""Single entry point — `python -m ftmsbridge <subcommand>`.

Subcommands:
    serve      Live WebSocket bridge (the production entry point).
    discover   Scan, connect, print the device's reported capabilities (M0.2).
    set-mode   Set one control mode; DRY RUN unless --execute (M0.4).
    session    Long-lived session with auto-reconnect, streams telemetry (M0.5).

    python -m ftmsbridge serve --allow-control
    python -m ftmsbridge discover --name D100
    python -m ftmsbridge set-mode erg 150 --execute
    python -m ftmsbridge session --mode erg --value 120

Safety is unchanged from the per-milestone tools: control is opt-in on `serve`
(--allow-control), `set-mode` is a dry run without --execute, multiple trainers
prompt on a TTY (else auto-pick strongest RSSI, logged), and every path releases
the device.
"""
from __future__ import annotations

import argparse
import asyncio

from .cli import (MODES, add_device_args, add_verbose_arg, config_from_args,
                  guard, mode_params, setup_logging)
from .commands import run_discover, run_session, run_set_mode
from .config import DEFAULT_CONFIG
from .server import run_server


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="ftmsbridge",
                                description="Device-agnostic FTMS trainer bridge.")
    sub = p.add_subparsers(dest="cmd", required=True)

    serve = sub.add_parser("serve", help="Live WebSocket bridge (production).")
    serve.add_argument("--host", default=DEFAULT_CONFIG.host,
                       help="Bind host (default 127.0.0.1; localhost-only for safety).")
    serve.add_argument("--port", type=int, default=DEFAULT_CONFIG.port)
    serve.add_argument("--allow-control", action="store_true",
                       help="Accept set_mode_* commands (default: telemetry only).")
    add_device_args(serve)
    add_verbose_arg(serve)

    discover = sub.add_parser("discover", help="Print reported capabilities (M0.2).")
    add_device_args(discover)
    add_verbose_arg(discover)

    setm = sub.add_parser("set-mode", help="Set one control mode (M0.4).")
    setm.add_argument("mode", choices=list(MODES))
    setm.add_argument("value", type=float,
                      help="ERG: watts | RESISTANCE: level | SIM: grade %%")
    setm.add_argument("--wind", type=float, default=0.0, help="SIM wind speed m/s")
    setm.add_argument("--crr", type=float, default=0.0, help="SIM rolling coeff")
    setm.add_argument("--cw", type=float, default=0.0, help="SIM wind coeff")
    setm.add_argument("--execute", action="store_true",
                      help="Actually connect and write (default: dry run).")
    setm.add_argument("--observe", type=float, default=8.0,
                      help="Seconds of telemetry after a live set (default 8).")
    add_device_args(setm)
    add_verbose_arg(setm)

    sess = sub.add_parser("session", help="Long-lived auto-reconnect session (M0.5).")
    sess.add_argument("--mode", choices=list(MODES),
                      help="Optionally set a control mode on connect.")
    sess.add_argument("--value", type=float, default=0.0,
                      help="Mode value (ERG watts | RESISTANCE level | SIM grade %%).")
    add_device_args(sess)
    add_verbose_arg(sess)

    return p.parse_args()


async def _run(args: argparse.Namespace) -> int:
    config = config_from_args(args)
    if args.cmd == "serve":
        return await run_server(config, allow_control=args.allow_control,
                                address=args.address, name=args.name)
    if args.cmd == "discover":
        return await run_discover(config, args.address, args.name)
    if args.cmd == "set-mode":
        # mode_params may raise ValueError (e.g. non-integer watts); it runs
        # inside guard() so that maps to exit code 2.
        params = mode_params(args.mode, args.value, wind=args.wind,
                             crr=args.crr, cw=args.cw)
        return await run_set_mode(config, MODES[args.mode], params,
                                  execute=args.execute, observe=args.observe,
                                  address=args.address, name=args.name)
    # session
    return await run_session(config, args.mode, args.value, args.address, args.name)


def main() -> int:
    args = parse_args()
    setup_logging(getattr(args, "verbose", False))
    return asyncio.run(guard(_run(args)))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
