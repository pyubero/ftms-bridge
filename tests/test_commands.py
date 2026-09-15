"""Unit tests for ftmsbridge.commands / discovery discover rendering.

Covers the pyftms-free `discover` path: parsing the machine type from the FTMS
advertisement service data, and rendering the capability header from the client's
own (already GATT-read) capability flags + ranges.
"""
from ftmsbridge.client import SettingRange
from ftmsbridge.commands import format_capabilities
from ftmsbridge.discovery import FTMS_SERVICE_UUID, fitness_machine_type

from support import FakeFtmsClient


class _Dev:
    def __init__(self, address="AA:BB:CC:DD:EE:FF", name="D100"):
        self.address = address
        self.name = name


class _Adv:
    def __init__(self, service_data=None):
        self.service_data = service_data


def _ftms_adv(type_bits: int):
    # Flags byte (0x01 = machine available) + uint16 LE machine-type bitfield.
    data = bytes([0x01]) + type_bits.to_bytes(2, "little")
    return _Adv({FTMS_SERVICE_UUID: data})


# ── fitness_machine_type ─────────────────────────────────────────────────────
def test_machine_type_indoor_bike():
    assert fitness_machine_type(_ftms_adv(1 << 5)) == "INDOOR_BIKE"


def test_machine_type_rower():
    assert fitness_machine_type(_ftms_adv(1 << 4)) == "ROWER"


def test_machine_type_multiple_bits_joined():
    assert fitness_machine_type(_ftms_adv((1 << 0) | (1 << 5))) == "TREADMILL|INDOOR_BIKE"


def test_machine_type_no_bits_is_unknown():
    assert fitness_machine_type(_ftms_adv(0)) == "UNKNOWN"


def test_machine_type_no_service_data_is_unknown():
    assert fitness_machine_type(_Adv(None)) == "UNKNOWN"
    assert fitness_machine_type(_Adv({})) == "UNKNOWN"


def test_machine_type_short_service_data_is_unknown():
    # Only the flags byte, no type field — must not raise.
    assert fitness_machine_type(_Adv({FTMS_SERVICE_UUID: bytes([0x01])})) == "UNKNOWN"


# ── format_capabilities ──────────────────────────────────────────────────────
def test_format_capabilities_renders_client_caps_and_ranges():
    client = FakeFtmsClient(
        erg=True, resistance=False, sim=True,
        power_range=SettingRange(50, 600, 1),
        inclination_range=SettingRange(-10, 10, 0.5),
    )
    out = format_capabilities(_Dev(), _ftms_adv(1 << 5), client,
                              {"manufacturer": "Acme", "model": "D100"})

    assert "Machine type : INDOOR_BIKE" in out
    assert "Name         : D100" in out
    assert "Address      : AA:BB:CC:DD:EE:FF" in out
    assert "'manufacturer': 'Acme'" in out
    # Supported modes marked [x], unsupported [ ]; ranges rendered from the client.
    assert "[x] ERG (target power)" in out
    assert "50.0..600.0 (step 1.0)" in out or "50..600 (step 1)" in out
    assert "[ ] RESISTANCE (target level)" in out
    assert "no range reported" in out  # resistance unsupported → no range
    assert "[x] SIM (gradient)" in out
    # Raw lines reflect only the supported settings / present ranges.
    assert "supports_erg" in out and "supports_sim" in out
    assert "supports_resistance" not in out.split("Raw supported settings")[1].split("\n")[0]
