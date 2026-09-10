"""Unit tests for ftmsbridge.control — control-point encode/decode byte-exactness.

The bytes here are the exact wire bytes the bridge sends real hardware, so these
tests are the safety net against an encoding regression.
"""
import pytest

from ftmsbridge import control as ctl


def test_simple_opcodes():
    assert ctl.encode_request_control() == b"\x00"
    assert ctl.encode_reset() == b"\x01"
    assert ctl.encode_start_resume() == b"\x07"
    assert ctl.encode_stop() == b"\x08\x01"


def test_set_target_power_bytes():
    assert ctl.encode_set_target_power(150).hex() == "059600"   # 0x05, 150 LE
    assert ctl.encode_set_target_power(-50).hex() == "05ceff"   # signed


def test_set_target_power_rejects_non_int_and_out_of_range():
    with pytest.raises(ValueError):
        ctl.encode_set_target_power(150.5)
    with pytest.raises(ValueError):
        ctl.encode_set_target_power(40000)  # > sint16 max


def test_set_target_resistance_scales_by_tenth():
    assert ctl.encode_set_target_resistance(5).hex() == "0432"   # 0x04, 50
    assert ctl.encode_set_target_resistance(10).hex() == "0464"  # 0x04, 100


def test_set_target_resistance_out_of_range_raises():
    with pytest.raises(ValueError):
        ctl.encode_set_target_resistance(30)  # 300 > uint8 max


def test_set_indoor_bike_simulation_bytes():
    # grade 3.5%, wind 1.0 m/s, crr 0.004, cw 0.51 → the earlier verified plan.
    out = ctl.encode_set_indoor_bike_simulation(3.5, 1.0, 0.004, 0.51)
    assert out.hex() == "11e8035e012833"


def test_set_indoor_bike_simulation_defaults_pure_grade():
    # grade-only, coeffs default 0 → opcode 0x11, wind=0 (0000), grade=200=0xc800,
    # crr=0 (00), cw=0 (00).
    out = ctl.encode_set_indoor_bike_simulation(2.0)
    assert out.hex() == "110000c8000000"


def test_set_indoor_bike_simulation_grade_out_of_range_raises():
    with pytest.raises(ValueError):
        ctl.encode_set_indoor_bike_simulation(400.0)  # 40000 > sint16 max


def test_parse_control_response_success():
    req, result = ctl.parse_control_response(bytes([0x80, 0x05, 0x01]))
    assert req == 0x05
    assert result is ctl.ResultCode.SUCCESS


def test_parse_control_response_unknown_result_code_is_raw_int():
    req, result = ctl.parse_control_response(bytes([0x80, 0x05, 0x7f]))
    assert req == 0x05
    assert result == 0x7f


def test_parse_control_response_rejects_bad_input():
    with pytest.raises(ValueError):
        ctl.parse_control_response(b"\x80\x05")       # too short
    with pytest.raises(ValueError):
        ctl.parse_control_response(b"\x81\x05\x01")   # not a response (0x80)
