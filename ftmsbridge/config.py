"""Typed configuration for the bridge — one place for every tunable.

Before M0.8 these lived as scattered module-level constants (reconnect schedule
and timeouts in the client; host/port/scan-timeout duplicated per CLI). They are
gathered here as one frozen dataclass whose defaults are *exactly* the previous
constants, so surfacing config changes nothing about behaviour — it just makes the
knobs discoverable and overridable in one typed place.

Grouping:
- network/scan: host, port, scan_timeout (server + CLI concerns)
- control/link timeouts: control_timeout, disconnect_timeout (client concerns)
- reconnect schedule (M0.5): fast attempts/delay, slow delay, reacquire scan
- telemetry watchdog: stale timeout + poll interval
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BridgeConfig:
    # ── network / scan ────────────────────────────────────────────────────
    host: str = "127.0.0.1"          # localhost-only for safety (real hardware)
    port: int = 8765
    scan_timeout: float = 10.0
    # Total window to keep re-scanning for the target when the first scan comes up
    # empty. A device advertising normally is found on the first scan and returns
    # at once (no added latency); this only extends the *recovery* path — chiefly a
    # restart after a hard kill, where the trainer stays silent (not advertising)
    # until its own BLE supervision timeout expires and it re-advertises. That
    # timeout is spec-capped at 32s (BLE connSupervisionTimeout max = 0x0C80); the
    # D100 sits near that ceiling (>30s observed), so this must clear 32s + a
    # firmware re-advertise margin. Only "none found" retries.
    acquire_timeout: float = 45.0

    # ── control / link timeouts ───────────────────────────────────────────
    control_timeout: float = 5.0     # wait for a control-point response indication
    disconnect_timeout: float = 5.0  # upper bound on a graceful disconnect

    # ── reconnect schedule (M0.5) ─────────────────────────────────────────
    # Fast retries catch brief mid-session drops; then a slow steady cadence that
    # never gives up while the process runs. Fixed cadence, not exponential — a
    # brief race drop must recover ASAP (see CLAUDE.md architecture log).
    reconnect_fast_attempts: int = 30
    reconnect_fast_delay: float = 2.0
    reconnect_slow_delay: float = 10.0
    reacquire_scan_timeout: float = 3.0  # per-attempt scan; dominates when absent

    # ── telemetry watchdog ────────────────────────────────────────────────
    # BLE link-supervision takes ~10-12 s to report a vanished device; FTMS
    # trainers stream continuously, so a multi-second gap means the link is gone
    # and we reconnect proactively. None/<=0 disables (devices that pause idle).
    telemetry_stale_timeout: float | None = 2.0
    telemetry_watchdog_interval: float = 0.5


# The default config used when a caller doesn't supply one (behaviour-preserving).
DEFAULT_CONFIG = BridgeConfig()
