"""Dev/CLI subcommand implementations: discover, set-mode, session.

These are the milestone test tools (M0.2 discovery, M0.4 control, M0.5 session),
kept as subcommands of the one entry point. The live WebSocket bridge is
`server.run_server` (the `serve` subcommand). All device plumbing and the mode
dispatch are shared via `discovery` / `cli`.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from .cli import MODES, apply_mode, mode_params
from .client import ControlMode, FtmsClient, build_command_plan
from .config import BridgeConfig
from .discovery import fitness_machine_type, safe_disconnect, select_single_device

log = logging.getLogger(__name__)

# The mode model (docs/phase-1-specs.md §3) → the client capability flag → the range attribute that
# bounds it. SIM (gradient) has no dedicated FTMS gradient-range characteristic,
# so its closest device-reported bound is the inclination range (often absent).
_DISCOVERY_MODES = (
    ("ERG (target power)", "supports_erg", "power_range"),
    ("RESISTANCE (target level)", "supports_resistance", "resistance_range"),
    ("SIM (gradient)", "supports_sim", "inclination_range"),
)


# ── discover (M0.2) ────────────────────────────────────────────────────────
def format_capabilities(dev, adv, client: FtmsClient,
                        device_info: dict[str, str]) -> str:
    """Render the connected device's discovered capabilities as text.

    Capabilities and ranges come straight from `client` (read from the FTMS
    Feature/range characteristics); the machine type comes from the advertisement
    and the device info from the Device Information Service.
    """
    lines = [
        "── Discovered capabilities ─────────────────────────────",
        f"Machine type : {fitness_machine_type(adv)}",
        f"Name         : {dev.name}",
        f"Address      : {dev.address}",
        f"Device info  : {device_info}",
        "Control modes (assumed unsupported until reported):",
    ]
    raw_ranges: dict[str, tuple] = {}
    for label, flag_attr, range_attr in _DISCOVERY_MODES:
        supported = getattr(client, flag_attr)
        rng = getattr(client, range_attr)
        rng_txt = ("no range reported" if rng is None
                   else f"{rng.min_value}..{rng.max_value} (step {rng.step})")
        mark = "x" if supported else " "
        lines.append(f"  [{mark}] {label:<26} range: {rng_txt}")
        if rng is not None:
            raw_ranges[range_attr] = tuple(rng)

    supported_settings = [flag for _, flag, _ in _DISCOVERY_MODES
                          if getattr(client, flag)]
    lines.append(f"Raw supported settings : {supported_settings}")
    lines.append(f"Raw supported ranges   : {raw_ranges}")
    lines.append("────────────────────────────────────────────────────────")
    return "\n".join(lines)


async def run_discover(config: BridgeConfig, address: str | None,
                       name: str | None) -> int:
    """Read-only: connect and print the device's reported capabilities.

    Never writes the control point, so it cannot change the trainer's state; the
    `finally` releases the device on every path.
    """
    dev, adv = await select_single_device(config, address, name)
    client = FtmsClient(dev, adv, auto_reconnect=False, config=config)
    log.info("Connecting to %s [%s]…", dev.name or "<unknown>", dev.address)
    try:
        await client.connect()
        device_info = await client.read_device_info()
        print(format_capabilities(dev, adv, client, device_info))
    finally:
        await safe_disconnect(client)
    return 0


def _telemetry_printer(t0: float, *, indent: str = "", width: int = 6):
    """Build a telemetry callback that prints power/speed with an elapsed-time
    prefix (shared by the set-mode and session live views)."""
    def show(sample: dict) -> None:
        p = sample.get("power_instant_w")
        s = sample.get("speed_instant_kmh")
        print(f"{indent}[{time.monotonic() - t0:{width}.1f}s] power={p}W speed={s}km/h")
    return show


# ── set-mode (M0.4) ────────────────────────────────────────────────────────
def print_plan(mode: ControlMode, params: dict) -> None:
    print("Command plan (opcode + little-endian params):")
    for label, cmd in build_command_plan(mode, **params):
        print(f"  {cmd.hex():<20} {label}")


async def run_set_mode(config: BridgeConfig, mode: ControlMode, params: dict, *,
                       execute: bool, observe: float,
                       address: str | None, name: str | None) -> int:
    """Set one control mode. DRY RUN by default (just prints the bytes); with
    `execute` it connects, requests control, writes, and observes briefly."""
    if not execute:
        print("DRY RUN — nothing will be sent to the trainer "
              "(add --execute to go live).\n")
        print_plan(mode, params)
        return 0

    dev, adv = await select_single_device(config, address, name)
    client = FtmsClient(dev, adv, config=config)
    log.info("Connecting to %s [%s]…", dev.name or "<unknown>", dev.address)
    try:
        await client.connect()
        log.info("Supported: erg=%s resistance=%s sim=%s",
                 client.supports_erg, client.supports_resistance, client.supports_sim)
        log.info("Ranges: power=%s resistance=%s",
                 client.power_range, client.resistance_range)
        print(f"\nABOUT TO SEND (live) — mode={mode.value} {params}")
        print_plan(mode, params)
        print()

        result = await apply_mode(client, mode, params)
        verdict = "ACCEPTED" if result.accepted else "REJECTED"
        print(f"→ {verdict}: {result.reason} (result_code={result.result_code!r}); "
              f"current_mode={client.current_mode.value}")

        if result.accepted and observe > 0:
            print(f"\nObserving telemetry for {observe:.0f}s (pedal to see the effect)…")
            await client.start_telemetry(
                _telemetry_printer(time.monotonic(), indent="  ", width=5))
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.sleep(observe)
            await client.stop_telemetry()
    finally:
        await safe_disconnect(client)
    return 0


# ── session (M0.5) ─────────────────────────────────────────────────────────
def _make_event_printer():
    def on_event(ev: dict) -> None:
        t = ev.get("type")
        if t == "disconnect":
            log.warning("DISCONNECT (%s) — reconnecting…", ev.get("reason"))
        elif t == "reconnecting":
            log.info("reconnect attempt %s", ev["attempt"])
        elif t == "reconnected":
            log.info("RECONNECTED (after %s attempt(s))", ev["attempt"])
        elif t == "mode_restored":
            log.info("mode restored: %s accepted=%s", ev["mode"], ev["accepted"])
        elif t == "reconnect_error":
            log.info("attempt %s failed: %s", ev["attempt"], ev["error"])
    return on_event


async def run_session(config: BridgeConfig, mode_name: str | None, value: float,
                      address: str | None, name: str | None) -> int:
    """Long-lived session with auto-reconnect; optionally sets a mode on connect.
    Streams telemetry until cancelled (Ctrl-C)."""
    dev, adv = await select_single_device(config, address, name)
    client = FtmsClient(dev, adv, on_event=_make_event_printer(), config=config)
    log.info("Connecting to %s [%s]…", dev.name or "<unknown>", dev.address)
    try:
        await client.connect()
        log.info("Connected. Supported: erg=%s resistance=%s sim=%s",
                 client.supports_erg, client.supports_resistance, client.supports_sim)

        if mode_name:
            mode = MODES[mode_name]
            result = await apply_mode(client, mode, mode_params(mode_name, value))
            log.info("Set %s -> %s", mode.value,
                     "ACCEPTED" if result.accepted else f"REJECTED: {result.reason}")

        await client.start_telemetry(_telemetry_printer(time.monotonic()))
        log.info("Streaming telemetry. Drop the trainer to test reconnect; Ctrl-C to stop.")
        with contextlib.suppress(asyncio.CancelledError):
            while True:
                await asyncio.sleep(3600)
    finally:
        await safe_disconnect(client)
    return 0
