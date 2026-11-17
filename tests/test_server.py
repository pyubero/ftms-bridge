"""Unit tests for ftmsbridge.server's pure logic: frame shaping + command gating.

No sockets here — just the BLE-free helpers. The socket path is covered by
test_ws_integration.py.
"""
import json

import pytest

from ftmsbridge import server as S
from ftmsbridge.client import SettingRange
from support import FakeFtmsClient


def test_capabilities_dict_from_reported_values():
    caps = S.capabilities_dict(
        FakeFtmsClient(inclination_range=SettingRange(-5, 15, 0.5)))
    assert caps == {
        "supports_target_power": True,
        "supports_target_resistance": True,
        "supports_target_gradient": True,
        "power_range": [50, 600, 1],
        "resistance_range": [0, 10, 1],
        "gradient_range": [-5, 15, 0.5],
    }


def test_capabilities_dict_null_range_when_unsupported():
    caps = S.capabilities_dict(FakeFtmsClient(erg=False, resistance=False))
    assert caps["supports_target_power"] is False
    assert caps["power_range"] is None
    assert caps["resistance_range"] is None


def test_capabilities_dict_gradient_range_null_when_unreported():
    # SIM supported but the device didn't report an inclination range.
    caps = S.capabilities_dict(FakeFtmsClient())
    assert caps["supports_target_gradient"] is True
    assert caps["gradient_range"] is None


def test_telemetry_frame_normalizes_missing_to_null():
    frame = S.telemetry_frame({"power_instant_w": 210, "speed_instant_kmh": 31.2}, 12.5)
    assert frame == {
        "type": "telemetry", "power": 210, "cadence": None,
        "speed": 31.2, "heart_rate": None, "timestamp": 12.5,
    }


def test_to_int_watts_rejects_non_whole_and_bool():
    assert S._to_int_watts(150) == 150
    assert S._to_int_watts(150.0) == 150
    with pytest.raises(ValueError):
        S._to_int_watts(150.5)
    with pytest.raises(ValueError):
        S._to_int_watts(True)   # bool is not a valid watts number
    with pytest.raises(ValueError):
        S._to_int_watts("150")


async def _handle(client, message, *, allow_control):
    return await S.handle_command(client, message, allow_control=allow_control)


async def test_control_disabled_refuses_without_touching_client():
    fake = FakeFtmsClient()
    reply = await _handle(fake, json.dumps({"cmd": "set_mode_erg", "watts": 150}),
                          allow_control=False)
    assert reply["type"] == "control_result"
    assert reply["accepted"] is False
    assert "control disabled" in reply["reason"]
    assert fake.calls == []  # never dispatched to the client


async def test_control_enabled_dispatches_and_reports_accepted():
    fake = FakeFtmsClient()
    reply = await _handle(fake, json.dumps({"cmd": "set_mode_erg", "watts": 150}),
                          allow_control=True)
    assert reply["accepted"] is True
    assert reply["result_code"] == 1
    assert fake.calls == [("erg", 150)]


async def test_control_enabled_relays_client_rejection():
    fake = FakeFtmsClient()  # power_range 50..600
    reply = await _handle(fake, json.dumps({"cmd": "set_mode_erg", "watts": 9999}),
                          allow_control=True)
    assert reply["accepted"] is False
    assert reply["result_code"] == 3  # INVALID_PARAMETER


async def test_unknown_command_is_error():
    reply = await _handle(FakeFtmsClient(), json.dumps({"cmd": "nope"}),
                          allow_control=True)
    assert reply["type"] == "error"


async def test_malformed_json_is_error():
    reply = await _handle(FakeFtmsClient(), "{not json", allow_control=True)
    assert reply["type"] == "error"


async def test_non_object_json_is_error():
    reply = await _handle(FakeFtmsClient(), json.dumps([1, 2, 3]), allow_control=True)
    assert reply["type"] == "error"


async def test_bad_parameters_rejected_not_crashed():
    reply = await _handle(FakeFtmsClient(),
                          json.dumps({"cmd": "set_mode_erg", "watts": "x"}),
                          allow_control=True)
    assert reply["type"] == "control_result"
    assert reply["accepted"] is False
    assert "bad parameters" in reply["reason"]


async def test_refuses_control_while_disconnected():
    fake = FakeFtmsClient()
    fake.is_connected = False  # e.g. mid-reconnect
    reply = await _handle(fake, json.dumps({"cmd": "set_mode_erg", "watts": 150}),
                          allow_control=True)
    assert reply["accepted"] is False
    assert "not connected" in reply["reason"]
    assert fake.calls == []


async def test_control_failure_becomes_refusal_not_crash():
    fake = FakeFtmsClient()

    async def times_out(_watts):
        raise TimeoutError  # device never acknowledged
    fake.set_mode_erg = times_out
    reply = await _handle(fake, json.dumps({"cmd": "set_mode_erg", "watts": 150}),
                          allow_control=True)
    assert reply["type"] == "control_result"
    assert reply["accepted"] is False
    assert "control failed" in reply["reason"]


async def test_infinite_grade_is_bad_parameters():
    # json.loads accepts the Infinity literal; must not escape as OverflowError.
    from test_client_gating import _client
    real = _client()
    real._client = type("C", (), {"is_connected": True})()
    reply = await _handle(real, '{"cmd": "set_mode_sim", "grade": Infinity}',
                          allow_control=True)
    assert reply["accepted"] is False
    assert "bad parameters" in reply["reason"]
