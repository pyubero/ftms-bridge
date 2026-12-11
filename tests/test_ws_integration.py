"""Higher-level integration: a real websockets client against a real serve().

Covers the WS path end-to-end (connect greeting, telemetry + event fan-out,
control opt-in gating, malformed input) with a fake FTMS client over an actual
localhost socket — no BLE, no hardware.
"""
import asyncio
import json

import pytest
import websockets

from support import FakeFtmsClient, recv_until, running_bridge


async def test_connect_frame_carries_capabilities():
    fake = FakeFtmsClient()
    async with running_bridge(fake, allow_control=False) as url:
        async with websockets.connect(url) as ws:
            frame = await recv_until(ws, "connect")
            assert frame["name"] == "Fake Trainer"
            assert frame["capabilities"]["supports_target_power"] is True
            assert frame["capabilities"]["power_range"] == [50, 600, 1]
            assert frame["mode"] == "none"


async def test_telemetry_fans_out_with_null_normalization():
    fake = FakeFtmsClient()
    async with running_bridge(fake, allow_control=False) as url:
        async with websockets.connect(url) as ws:
            await recv_until(ws, "connect")
            fake.push_telemetry({"power_instant_w": 210, "speed_instant_kmh": 31.2})
            frame = await recv_until(ws, "telemetry")
            assert frame["power"] == 210
            assert frame["speed"] == 31.2
            assert frame["cadence"] is None and frame["heart_rate"] is None


async def test_events_fan_out_including_reconnect_and_restore():
    fake = FakeFtmsClient()
    async with running_bridge(fake, allow_control=False) as url:
        async with websockets.connect(url) as ws:
            await recv_until(ws, "connect")
            fake.emit(type="disconnect", reason="unexpected")
            assert (await recv_until(ws, "disconnect"))["reason"] == "unexpected"
            fake.emit(type="reconnecting", attempt=1)
            assert (await recv_until(ws, "reconnecting"))["attempt"] == 1
            fake.emit(type="reconnected", attempt=1)
            await recv_until(ws, "reconnected")
            fake.emit(type="mode_restored", mode="erg", accepted=True)
            restored = await recv_until(ws, "mode_restored")
            assert restored["mode"] == "erg" and restored["accepted"] is True


async def test_control_refused_when_disabled():
    fake = FakeFtmsClient()
    async with running_bridge(fake, allow_control=False) as url:
        async with websockets.connect(url) as ws:
            await recv_until(ws, "connect")
            await ws.send(json.dumps({"cmd": "set_mode_erg", "watts": 150}))
            reply = await recv_until(ws, "control_result")
            assert reply["accepted"] is False
            assert fake.calls == []  # never reached the client


async def test_control_round_trips_when_enabled():
    fake = FakeFtmsClient()
    async with running_bridge(fake, allow_control=True) as url:
        async with websockets.connect(url) as ws:
            await recv_until(ws, "connect")
            await ws.send(json.dumps({"cmd": "set_mode_erg", "watts": 150}))
            reply = await recv_until(ws, "control_result")
            assert reply["accepted"] is True
            assert reply["result_code"] == 1
            assert fake.calls == [("erg", 150)]


async def test_malformed_input_gets_error_frame():
    fake = FakeFtmsClient()
    async with running_bridge(fake, allow_control=True) as url:
        async with websockets.connect(url) as ws:
            await recv_until(ws, "connect")
            await ws.send("{not valid json")
            reply = await recv_until(ws, "error")
            assert reply["type"] == "error"


async def test_browser_origin_is_rejected():
    """A web page can't reach the bridge: any Origin header is refused (C2)."""
    fake = FakeFtmsClient()
    async with running_bridge(fake, allow_control=True) as url:
        with pytest.raises(websockets.InvalidHandshake):
            async with websockets.connect(url, origin="https://evil.example"):
                pass
        async with websockets.connect(url) as ws:  # no Origin (Godot) still works
            await recv_until(ws, "connect")


async def test_joiner_mid_reconnect_gets_caps_then_disconnect():
    """Joining while the trainer is down: still greeted with capabilities, then
    told the trainer is down, so the later `reconnected` maps cleanly."""
    fake = FakeFtmsClient()
    async with running_bridge(fake, allow_control=False) as url:
        fake.is_connected = False  # trainer dropped; bridge is reconnecting
        async with websockets.connect(url) as ws:
            first = json.loads(await asyncio.wait_for(ws.recv(), 2))
            second = json.loads(await asyncio.wait_for(ws.recv(), 2))
            assert first["type"] == "connect"
            assert first["capabilities"]["supports_target_power"] is True
            assert second == {"type": "disconnect", "reason": "trainer reconnecting"}
