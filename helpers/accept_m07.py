"""M0.7 — standalone end-to-end acceptance run (no Godot).

Drives the whole bridge as one process and *checks the frames*, so the M0.7
resilience checklist is a single repeatable command instead of a manual dance.
This script owns the `python -m ftmsbridge serve --allow-control` subprocess, connects a
plain WebSocket client, and asserts the frame sequence for each scenario. The
only steps it can't automate — physically powering the real trainer off and on —
it prompts you for.

    python helpers/accept_m07.py                       # full run against the trainer
    python helpers/accept_m07.py --address AA:BB:..     # pin the device (recommended)
    python helpers/accept_m07.py --name D100

What it proves (each phase prints PASS/FAIL; the process exit code is 0 only if
every phase passed):

  A. Telemetry + control round-trip — connect frame + capabilities arrive,
     telemetry streams, and one set_mode_* command round-trips to
     control_result accepted=true. The setpoint is chosen from the device's own
     reported range, so nothing is hardcoded from any model (device-agnostic).

  B. Unplugged trainer — with a mode set, you power the trainer off; the bridge
     must emit disconnect -> reconnecting, then (after you power it back on)
     reconnected -> mode_restored, and telemetry must resume. Exercises M0.5
     end-to-end over the WebSocket.

  C. Killed / restarted bridge — a clean SIGINT (graceful release) and a hard
     SIGKILL (no cleanup), each followed by a restart + a fresh probe that must
     reconnect and stream. A successful restart *is* the proof the device was
     released / the stale BLE link was cleared by the next start's
     close_stale_connections.

Requirements: the trainer must be free (disconnect Zwift first — it's
single-channel), and this must run on a Bluetooth-capable host. The server binds
127.0.0.1 only and control is opt-in, exactly as in production.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import pathlib
import signal
import sys
import time

import websockets

# This tool lives in helpers/ but launches `python -m ftmsbridge serve`; run that
# subprocess with the repo root as its working directory so the package resolves
# regardless of where this script is invoked from.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]

# How long to wait for each expected condition. Generous, because BLE
# re-acquisition after a real power-off runs a scan per attempt.
CONNECT_TIMEOUT = 20.0        # WS greet once the socket is open (frame is immediate)
# The server opens its WS socket only after device acquisition + BLE connect
# complete. Acquisition can re-scan up to config.acquire_timeout (~45s) while a
# hard-killed trainer waits out its ≤32s BLE supervision timeout, and the connect
# itself takes 10-20s on real hardware — so the socket-open wait must cover both.
# Budget = scan_timeout + this margin (kept comfortably above acquire + connect).
BLE_CONNECT_MARGIN = 75.0     # scan_timeout + this = how long to wait for the socket
TELEMETRY_TIMEOUT = 10.0      # a fresh telemetry frame should be quick once up
CONTROL_TIMEOUT = 10.0        # command -> control_result
DISCONNECT_TIMEOUT = 20.0     # power-off -> disconnect frame (watchdog ~2s + slack)
RECONNECT_TIMEOUT = 120.0     # power-on -> reconnected (scan-per-attempt dominates)
EXIT_TIMEOUT = 15.0           # process should exit after a signal


# ── frame collection ──────────────────────────────────────────────────────
class Probe:
    """A WebSocket client that records every frame it receives.

    A background task drains the socket into `self.frames`; assertions then wait
    for a frame matching a predicate to appear *after* a remembered index, so we
    only ever match frames that arrive after the action we just took.
    """

    def __init__(self, ws) -> None:
        self.ws = ws
        self.frames: list[dict] = []
        self._task = asyncio.create_task(self._collect())

    async def _collect(self) -> None:
        with contextlib.suppress(websockets.ConnectionClosed, asyncio.CancelledError):
            async for message in self.ws:
                with contextlib.suppress(ValueError, TypeError):
                    self.frames.append(json.loads(message))

    @property
    def mark(self) -> int:
        """Current end of the frame log — pass to wait_for() as `since`."""
        return len(self.frames)

    async def send(self, obj: dict) -> None:
        await self.ws.send(json.dumps(obj))

    async def wait_for(self, pred, timeout: float, since: int = 0) -> dict:
        """Return the first frame at index >= `since` for which pred(frame) is
        true, or raise TimeoutError after `timeout` seconds."""
        deadline = time.monotonic() + timeout
        while True:
            for frame in self.frames[since:]:
                if pred(frame):
                    return frame
            if time.monotonic() >= deadline:
                raise TimeoutError
            await asyncio.sleep(0.05)

    async def close(self) -> None:
        self._task.cancel()
        with contextlib.suppress(BaseException):
            await self._task
        with contextlib.suppress(Exception):
            await self.ws.close()


def is_type(t: str):
    return lambda f: f.get("type") == t


# ── server subprocess lifecycle ────────────────────────────────────────────
class Server:
    """Owns one `python -m ftmsbridge serve --allow-control` subprocess.

    The bridge holds the single-channel trainer, so this class guarantees the
    process is signalled and reaped — a leaked server means a held trainer.
    """

    def __init__(self, args) -> None:
        self._args = args
        self.proc: asyncio.subprocess.Process | None = None

    def _cmd(self) -> list[str]:
        cmd = [self._args.python, "-m", "ftmsbridge", "serve", "--allow-control",
               "--host", self._args.host, "--port", str(self._args.port),
               "--scan-timeout", str(self._args.scan_timeout)]
        if self._args.address:
            cmd += ["--address", self._args.address]
        if self._args.name:
            cmd += ["--name", self._args.name]
        return cmd

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(*self._cmd(), cwd=REPO_ROOT)

    async def signal_and_wait(self, sig: int) -> int:
        """Send `sig` and wait for exit; returns the exit code (or raises on
        timeout). Used for both the graceful SIGINT and the hard SIGKILL."""
        assert self.proc is not None
        self.proc.send_signal(sig)
        await asyncio.wait_for(self.proc.wait(), EXIT_TIMEOUT)
        return self.proc.returncode

    async def stop(self) -> None:
        """Best-effort teardown: SIGINT, then SIGKILL if it lingers."""
        if self.proc is None or self.proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            self.proc.send_signal(signal.SIGINT)
        try:
            await asyncio.wait_for(self.proc.wait(), EXIT_TIMEOUT)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                self.proc.kill()
            await self.proc.wait()


async def connect_probe(args) -> Probe:
    """Open a WS client to the bridge, retrying until the server is up.

    The server needs to boot, scan, and connect BLE before it accepts sockets,
    so we retry the TCP connect for the whole scan window plus a BLE-connect
    margin (a flat CONNECT_TIMEOUT is too tight — the scan alone can eat it).
    """
    url = f"ws://{args.host}:{args.port}"
    deadline = time.monotonic() + args.scan_timeout + BLE_CONNECT_MARGIN
    while True:
        try:
            ws = await websockets.connect(url)
            return Probe(ws)
        except (ConnectionRefusedError, OSError):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"server never accepted a WS connection at {url}")
            await asyncio.sleep(0.25)


async def start_and_probe(server: Server, args) -> tuple[Probe, dict]:
    """Start the server, connect a probe, and return it once the `connect`
    frame (with capabilities) has arrived. Raises on any timeout."""
    await server.start()
    probe = await connect_probe(args)
    connect = await probe.wait_for(is_type("connect"), CONNECT_TIMEOUT)
    return probe, connect


# ── device-agnostic setpoint from the reported capabilities ────────────────
def pick_command(capabilities: dict) -> dict | None:
    """Choose a set_mode_* command valid for *this* device, from its own
    reported capabilities. Prefer ERG, then RESISTANCE, then SIM. Returns None
    if the device supports no controllable mode."""
    def midpoint(rng):
        lo, hi, step = rng
        mid = (lo + hi) / 2.0
        if step:  # snap to a step the device will accept
            mid = lo + round((mid - lo) / step) * step
        return mid

    if capabilities.get("supports_target_power") and capabilities.get("power_range"):
        return {"cmd": "set_mode_erg", "watts": int(midpoint(capabilities["power_range"]))}
    if capabilities.get("supports_target_resistance") and capabilities.get("resistance_range"):
        return {"cmd": "set_mode_resistance", "level": midpoint(capabilities["resistance_range"])}
    if capabilities.get("supports_target_gradient"):
        return {"cmd": "set_mode_sim", "grade": 2.0, "wind": 0.0, "crr": 0.0, "cw": 0.0}
    return None


# ── operator I/O ───────────────────────────────────────────────────────────
async def prompt(text: str) -> None:
    """Block for the operator to press Enter, without stalling the frame
    collector (input() runs in a thread)."""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, input, f"\n>>> {text}\n    Press Enter when done… ")


def banner(text: str) -> None:
    print(f"\n{'=' * 68}\n{text}\n{'=' * 68}")


def result(name: str, ok: bool, detail: str = "") -> bool:
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    return ok


# ── phases ─────────────────────────────────────────────────────────────────
async def phase_a(server: Server, args) -> tuple[bool, Probe, dict]:
    banner("PHASE A — telemetry flows + control round-trips")
    probe, connect = await start_and_probe(server, args)
    caps = connect.get("capabilities", {})
    passed = result("connect frame with capabilities", bool(caps), json.dumps(caps))

    try:
        await probe.wait_for(is_type("telemetry"), TELEMETRY_TIMEOUT)
        passed &= result("telemetry streaming", True)
    except TimeoutError:
        passed &= result("telemetry streaming", False, "no telemetry frame")

    command = pick_command(caps)
    if command is None:
        passed &= result("control round-trip", False,
                          "device reports no controllable mode")
        return passed, probe, caps

    mark = probe.mark
    await probe.send(command)
    try:
        res = await probe.wait_for(is_type("control_result"), CONTROL_TIMEOUT, since=mark)
        passed &= result(f"control round-trip ({command['cmd']})",
                         bool(res.get("accepted")), json.dumps(res))
    except TimeoutError:
        passed &= result("control round-trip", False, "no control_result")
    return passed, probe, caps


async def phase_b(probe: Probe, caps: dict, args) -> bool:
    banner("PHASE B — unplugged trainer recovers (M0.5 over the WebSocket)")
    if pick_command(caps) is None:
        return result("unplugged-trainer recovery", False,
                      "skipped: no mode was set, nothing to restore")

    # Mark before prompting: the disconnect frame can arrive while the operator
    # is still pressing Enter, so we must not miss frames sent during the prompt.
    mark = probe.mark
    await prompt("POWER OFF (or move away) the trainer now.")
    try:
        await probe.wait_for(is_type("disconnect"), DISCONNECT_TIMEOUT, since=mark)
        ok_disc = result("disconnect detected", True)
    except TimeoutError:
        return result("disconnect detected", False, "no disconnect frame")

    try:
        await probe.wait_for(is_type("reconnecting"), 10.0, since=mark)
        ok_disc &= result("reconnecting began", True)
    except TimeoutError:
        ok_disc &= result("reconnecting began", False, "no reconnecting frame")

    await prompt("POWER THE TRAINER BACK ON now.")
    try:
        await probe.wait_for(is_type("reconnected"), RECONNECT_TIMEOUT, since=mark)
        ok_rec = result("reconnected", True)
    except TimeoutError:
        return ok_disc and result("reconnected", False, "never reconnected")

    try:
        restored = await probe.wait_for(is_type("mode_restored"), 15.0, since=mark)
        ok_rec &= result("mode_restored", bool(restored.get("accepted")),
                         json.dumps(restored))
    except TimeoutError:
        ok_rec &= result("mode_restored", False, "no mode_restored frame")

    resume_mark = probe.mark
    try:
        await probe.wait_for(is_type("telemetry"), TELEMETRY_TIMEOUT, since=resume_mark)
        ok_rec &= result("telemetry resumed after reconnect", True)
    except TimeoutError:
        ok_rec &= result("telemetry resumed after reconnect", False, "no telemetry")
    return ok_disc and ok_rec


async def _kill_restart_case(server: Server, probe: Probe, args, *,
                             sig: int, label: str, expect_code=None) -> tuple[bool, Probe]:
    """One kill/restart case: signal the running server, confirm it exits, then
    restart and confirm a fresh probe reconnects and streams."""
    print(f"\n  · {label}: signalling the bridge…")
    await probe.close()
    try:
        code = await server.signal_and_wait(sig)
        exit_ok = result(f"{label}: process exited", True, f"exit code {code}")
        if expect_code is not None:
            exit_ok &= result(f"{label}: graceful exit code", code == expect_code,
                              f"got {code}, expected {expect_code}")
    except asyncio.TimeoutError:
        return result(f"{label}: process exited", False, "did not exit"), probe

    print(f"  · {label}: restarting the bridge…")
    try:
        new_probe, _ = await start_and_probe(server, args)
    except TimeoutError as exc:
        return exit_ok and result(f"{label}: restart reconnected", False, str(exc)), probe

    result(f"{label}: restart reconnected", True)
    try:
        await new_probe.wait_for(is_type("telemetry"), TELEMETRY_TIMEOUT)
        stream_ok = result(f"{label}: telemetry resumed after restart", True)
    except TimeoutError:
        stream_ok = result(f"{label}: telemetry resumed after restart", False, "no telemetry")
    return exit_ok and stream_ok, new_probe


async def phase_c(server: Server, probe: Probe, args) -> bool:
    banner("PHASE C — killed / restarted bridge releases + recovers the device")
    ok_clean, probe = await _kill_restart_case(
        server, probe, args, sig=signal.SIGINT, label="clean SIGINT", expect_code=130)
    ok_hard, probe = await _kill_restart_case(
        server, probe, args, sig=signal.SIGKILL, label="hard SIGKILL")
    await probe.close()
    return ok_clean and ok_hard


# ── driver ─────────────────────────────────────────────────────────────────
async def run(args) -> int:
    server = Server(args)
    results: dict[str, bool] = {}
    probe: Probe | None = None
    phases = set(args.phase) if args.phase else {"a", "b", "c"}
    try:
        if "a" in phases:
            ok_a, probe, caps = await phase_a(server, args)
            results["A. telemetry + control"] = ok_a
        else:
            # A was skipped, but B/C still need a live bridge + probe to act on,
            # so bring the server up and grab its connect frame without asserting A.
            print("\n(Phase A skipped — bootstrapping the bridge for the "
                  "selected phase(s)…)")
            probe, connect = await start_and_probe(server, args)
            caps = connect.get("capabilities", {})

        if "b" in phases and not args.skip_unplug:
            results["B. unplugged trainer"] = await phase_b(probe, caps, args)
        elif "b" in phases:
            print("\n(Phase B skipped via --skip-unplug)")

        if "c" in phases:
            # phase_c closes this probe itself before its first kill.
            results["C. kill / restart"] = await phase_c(server, probe, args)
            probe = None
    except (TimeoutError, asyncio.TimeoutError) as exc:
        print(f"\nAborted: a step timed out ({exc!r}). See failures above.")
    finally:
        if probe is not None:
            await probe.close()
        await server.stop()

    banner("M0.7 ACCEPTANCE SUMMARY")
    for name, ok in results.items():
        result(name, ok)
    all_ok = bool(results) and all(results.values())
    print(f"\n{'ALL PHASES PASSED' if all_ok else 'ACCEPTANCE INCOMPLETE — see above'}")
    return 0 if all_ok else 1


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="M0.7 standalone end-to-end acceptance run.")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--address", help="Pin the trainer by BLE address (recommended).")
    p.add_argument("--name", help="Pin the trainer by name substring.")
    p.add_argument("--scan-timeout", type=float, default=10.0)
    p.add_argument("--python", default=sys.executable,
                   help="Interpreter used to launch `python -m ftmsbridge serve`.")
    p.add_argument("--skip-unplug", action="store_true",
                   help="Skip Phase B (the physical power-off/on scenario).")
    p.add_argument("--phase", choices=["a", "b", "c"], action="append",
                   help="Run only the given phase(s); repeatable. Default: all. "
                        "Phases B/C bootstrap the bridge automatically when A is "
                        "not selected — e.g. `--phase c` reruns just the kill/"
                        "restart checks without redoing telemetry + unplug.")
    return p.parse_args()


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(run(parse_args())))
    except KeyboardInterrupt:
        raise SystemExit(130)
