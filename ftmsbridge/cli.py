"""Shared CLI plumbing — logging, common args, the signal guard, mode dispatch.

Every entry point used to hand-roll the same three things: a SIGINT/SIGTERM →
task-cancel wrapper (so cleanup runs and the trainer is released), the
scan/select/refuse boilerplate, and an erg/resistance/sim dispatch table. They
live here once now; the subcommands in `__main__` stay thin.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from dataclasses import replace

from .client import ControlMode, FtmsClient, ModeResult
from .config import DEFAULT_CONFIG, BridgeConfig
from .discovery import DeviceSelectionError

log = logging.getLogger(__name__)

# Mode name (as typed on the CLI / sent on the wire) → ControlMode.
MODES = {"erg": ControlMode.ERG, "resistance": ControlMode.RESISTANCE,
         "sim": ControlMode.SIM}


def setup_logging(verbose: bool = False) -> None:
    """Route operational messages through logging. Tool *output* (capability
    tables, telemetry lines, dry-run byte plans) stays on stdout via print().

    The root logger stays at INFO regardless of `verbose` (so bleak/asyncio don't
    flood the terminal). `--verbose` instead surfaces the dedicated
    `ftmsbridge.wire` logger — the BLE + WebSocket messages sent/received, emitted
    at DEBUG — which otherwise inherits INFO and stays hidden."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    if verbose:
        logging.getLogger("ftmsbridge.wire").setLevel(logging.DEBUG)


def add_device_args(parser) -> None:
    """The device-selection flags every entry point accepts."""
    parser.add_argument("--address", help="Only connect to this BLE address.")
    parser.add_argument("--name",
                        help="Only connect to devices whose name contains this substring.")
    parser.add_argument("--scan-timeout", type=float, default=DEFAULT_CONFIG.scan_timeout,
                        help=f"BLE scan seconds (default {DEFAULT_CONFIG.scan_timeout:g}).")


def add_verbose_arg(parser) -> None:
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Log BLE + WebSocket messages sent/received.")


def config_from_args(args) -> BridgeConfig:
    """Build a BridgeConfig from parsed args, overriding only what the
    subcommand actually exposes (host/port/scan-timeout)."""
    base = DEFAULT_CONFIG
    return replace(
        base,
        host=getattr(args, "host", base.host),
        port=getattr(args, "port", base.port),
        scan_timeout=getattr(args, "scan_timeout", base.scan_timeout),
    )


def mode_params(mode_name: str, value: float, *, wind: float = 0.0,
                crr: float = 0.0, cw: float = 0.0) -> dict:
    """Turn a CLI (mode, value) into the param dict `apply_mode` /
    `build_command_plan` expect. Keys match build_command_plan's (wind_speed_mps).
    """
    if mode_name == "erg":
        if value != int(value):
            raise ValueError(f"ERG watts must be a whole number, got {value}")
        return {"watts": int(value)}
    if mode_name == "resistance":
        return {"level": value}
    return {"grade": value, "wind_speed_mps": wind, "crr": crr, "cw": cw}


async def apply_mode(client: FtmsClient, mode: ControlMode, params: dict) -> ModeResult:
    """Dispatch a mode change to the right FtmsClient setter (shared by the
    set-mode and session subcommands)."""
    if mode is ControlMode.ERG:
        return await client.set_mode_erg(params["watts"])
    if mode is ControlMode.RESISTANCE:
        return await client.set_mode_resistance(params["level"])
    return await client.set_mode_sim(
        params["grade"], params.get("wind_speed_mps", 0.0),
        params.get("crr", 0.0), params.get("cw", 0.0),
    )


async def guard(coro) -> int:
    """Run a subcommand coroutine with the shared safety wrapper.

    Turns SIGINT/SIGTERM into task cancellation so each run()'s `finally`
    releases the trainer, and maps the expected exceptions to exit codes:
    interrupt → 130, ambiguous/none device → its DeviceSelectionError code,
    bad parameters (ValueError) → 2.
    """
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, task.cancel)
    try:
        return await coro
    except asyncio.CancelledError:
        log.info("Interrupted — releasing device.")
        return 130
    except DeviceSelectionError as exc:
        log.error("%s", exc)
        return exc.code
    except ValueError as exc:
        log.error("%s", exc)
        return 2
