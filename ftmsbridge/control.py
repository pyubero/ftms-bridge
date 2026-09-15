"""FTMS Fitness Machine Control Point (characteristic 0x2AD9) — encode/decode.

Pure functions only: build the exact command bytes for the control-point
operations the bridge needs, and decode the machine's response indication. No
BLE, no I/O, no device state — so this is fully unit-testable and every byte we
would ever send can be reviewed before it touches hardware.

Command wire format is an opcode byte followed by little-endian parameters
(Bluetooth SIG FTMS §4.16). Encoders validate that every scaled value fits its
field and raise `ValueError` on anything out of range — they never silently clamp
or truncate, so a bad value fails loudly instead of reaching the trainer wrong.

Scalings (per the GATT Specification Supplement):
- target power        sint16, 1 W
- target resistance   uint8,  0.1 (unitless level)
- sim wind speed      sint16, 0.001 m/s
- sim grade           sint16, 0.01 %
- sim rolling coeff   uint8,  0.0001
- sim wind coeff      uint8,  0.01
"""
from __future__ import annotations

import struct
from enum import IntEnum


class ControlOpcode(IntEnum):
    """Fitness Machine Control Point op codes (subset the bridge uses)."""

    REQUEST_CONTROL = 0x00
    RESET = 0x01
    SET_TARGET_RESISTANCE = 0x04
    SET_TARGET_POWER = 0x05
    START_RESUME = 0x07
    STOP_PAUSE = 0x08
    SET_INDOOR_BIKE_SIMULATION = 0x11
    RESPONSE = 0x80


class ResultCode(IntEnum):
    """Result codes returned in the control-point response indication."""

    SUCCESS = 0x01
    NOT_SUPPORTED = 0x02
    INVALID_PARAMETER = 0x03
    FAILED = 0x04
    NOT_PERMITTED = 0x05


# Field limits after scaling (inclusive), used for loud validation.
_S16_MIN, _S16_MAX = -32768, 32767
_U8_MIN, _U8_MAX = 0, 255


def _scaled_s16(value: float, resolution: float, label: str) -> int:
    raw = round(value / resolution)
    if not (_S16_MIN <= raw <= _S16_MAX):
        raise ValueError(
            f"{label}={value} scales to {raw}, outside sint16 range "
            f"[{_S16_MIN}, {_S16_MAX}]"
        )
    return raw


def _scaled_u8(value: float, resolution: float, label: str) -> int:
    raw = round(value / resolution)
    if not (_U8_MIN <= raw <= _U8_MAX):
        raise ValueError(
            f"{label}={value} scales to {raw}, outside uint8 range "
            f"[{_U8_MIN}, {_U8_MAX}]"
        )
    return raw


def encode_request_control() -> bytes:
    """Request Control — required before any setpoint is accepted."""
    return bytes([ControlOpcode.REQUEST_CONTROL])


def encode_reset() -> bytes:
    """Reset — returns the machine to its default (uncontrolled) state."""
    return bytes([ControlOpcode.RESET])


def encode_start_resume() -> bytes:
    return bytes([ControlOpcode.START_RESUME])


def encode_stop() -> bytes:
    # Stop or Pause: parameter 0x01 = Stop, 0x02 = Pause.
    return bytes([ControlOpcode.STOP_PAUSE, 0x01])


def encode_set_target_power(watts: int) -> bytes:
    """ERG: Set Target Power (sint16 watts)."""
    if not isinstance(watts, int):
        raise ValueError(f"watts must be an int, got {type(watts).__name__}")
    if not (_S16_MIN <= watts <= _S16_MAX):
        raise ValueError(f"watts={watts} outside sint16 range")
    return struct.pack("<Bh", ControlOpcode.SET_TARGET_POWER, watts)


def encode_set_target_resistance(level: float) -> bytes:
    """RESISTANCE: Set Target Resistance Level (uint8, 0.1 resolution)."""
    raw = _scaled_u8(level, 0.1, "resistance level")
    return struct.pack("<BB", ControlOpcode.SET_TARGET_RESISTANCE, raw)


def encode_set_indoor_bike_simulation(
    grade_percent: float,
    wind_speed_mps: float = 0.0,
    crr: float = 0.0,
    cw: float = 0.0,
) -> bytes:
    """SIM: Set Indoor Bike Simulation Parameters.

    Parameter order on the wire is wind speed, grade, rolling-resistance
    coefficient (crr), wind-resistance coefficient (cw). `grade_percent` is the
    ride input; the coefficients default to 0 (pure grade) because ride-model
    tuning lives on the Godot side (docs/phase-1-specs.md §5), not in the bridge.
    """
    wind = _scaled_s16(wind_speed_mps, 0.001, "wind speed")
    grade = _scaled_s16(grade_percent, 0.01, "grade")
    crr_raw = _scaled_u8(crr, 0.0001, "crr")
    cw_raw = _scaled_u8(cw, 0.01, "cw")
    return struct.pack(
        "<BhhBB",
        ControlOpcode.SET_INDOOR_BIKE_SIMULATION,
        wind,
        grade,
        crr_raw,
        cw_raw,
    )


def parse_control_response(data: bytes) -> tuple[int, ResultCode | int]:
    """Decode a control-point response indication.

    Wire format: [0x80, request_op_code, result_code]. Returns the request op
    code and the result code (as `ResultCode` when recognised, else the raw int).
    """
    if len(data) < 3:
        raise ValueError(f"control response too short: {data.hex()}")
    if data[0] != ControlOpcode.RESPONSE:
        raise ValueError(
            f"not a control response (first byte {data[0]:#04x} != 0x80): "
            f"{data.hex()}"
        )
    request_op = data[1]
    try:
        result: ResultCode | int = ResultCode(data[2])
    except ValueError:
        result = data[2]
    return request_op, result
