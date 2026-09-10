"""Unit tests for ftmsbridge.ibd — the in-house Indoor Bike Data parser."""
import struct

import pytest

from ftmsbridge.ibd import parse_indoor_bike_data


def test_more_data_inversion_speed_present_when_bit0_zero():
    # flags=0x0000 → bit0=0 → Instantaneous Speed present (inverted More-Data rule).
    data = struct.pack("<HH", 0x0000, 2500)  # 2500 * 0.01 = 25.0 km/h
    out = parse_indoor_bike_data(data)
    assert out["flags"] == 0x0000
    assert out["speed_instant_kmh"] == pytest.approx(25.0)
    assert "leftover_hex" not in out


def test_more_data_bit_set_omits_speed():
    # flags bit0=1 → speed absent; nothing else flagged → no fields, no leftover.
    out = parse_indoor_bike_data(struct.pack("<H", 0x0001))
    assert out == {"flags": 0x0001}


def test_power_flag_and_scaling_signed():
    # flags=0x0040 (bit6 power) with bit0=0 → speed + power (the D100 shape).
    data = struct.pack("<HHh", 0x0040, 3000, -50)  # 30.0 km/h, -50 W
    out = parse_indoor_bike_data(data)
    assert out["speed_instant_kmh"] == pytest.approx(30.0)
    assert out["power_instant_w"] == -50


def test_cadence_half_resolution():
    # bit2 cadence (0x0004), bit0=1 to drop speed → cadence only, *0.5 rpm.
    data = struct.pack("<HH", 0x0004 | 0x0001, 180)  # 180 * 0.5 = 90 rpm
    out = parse_indoor_bike_data(data)
    assert out["cadence_instant_rpm"] == pytest.approx(90.0)
    assert "speed_instant_kmh" not in out


def test_heart_rate_and_leftover_recorded_not_raised():
    # bit9 heart rate (0x0200), bit0=1 (no speed), plus 2 undeclared trailing bytes.
    data = struct.pack("<HB", 0x0200 | 0x0001, 143) + b"\xaa\xbb"
    out = parse_indoor_bike_data(data)
    assert out["heart_rate_bpm"] == 143
    assert out["leftover_hex"] == "aabb"


def test_truncated_flagged_field_raises_valueerror():
    # Declares power present but supplies no bytes for it.
    with pytest.raises(ValueError):
        parse_indoor_bike_data(struct.pack("<H", 0x0040 | 0x0001))


def test_d100_reference_packet():
    # The recorded D100 packet: flags=0x0040, speed + power, then 10 proprietary
    # bytes that must be reported as leftover, never asserted on.
    payload = struct.pack("<HHh", 0x0040, 3123, 210) + bytes(10)
    out = parse_indoor_bike_data(payload)
    assert out["speed_instant_kmh"] == pytest.approx(31.23)
    assert out["power_instant_w"] == 210
    assert out["leftover_hex"] == "00" * 10
