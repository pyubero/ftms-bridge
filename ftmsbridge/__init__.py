"""ftmsbridge — a device-agnostic FTMS trainer bridge (Phase 0).

Owns its own BLE connection and speaks FTMS directly (telemetry via our in-house
Indoor Bike Data parser, control via the Fitness Machine Control Point), and
exposes the live stream + control over a localhost WebSocket. Run it via the one
entry point: `python -m ftmsbridge <serve|discover|set-mode|session>`.
"""
from .client import ControlMode, FtmsClient, ModeResult, build_command_plan
from .config import DEFAULT_CONFIG, BridgeConfig
from .server import run_server, serve

__all__ = [
    "FtmsClient", "ControlMode", "ModeResult", "build_command_plan",
    "BridgeConfig", "DEFAULT_CONFIG", "run_server", "serve",
]
