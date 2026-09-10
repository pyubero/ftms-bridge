"""FTMS Indoor Bike Data (characteristic 0x2AD2) parser.

Implements the Bluetooth SIG FTMS field layout for the Indoor Bike Data
characteristic. Written in-house because pyftms 0.2.20's parser raises an
`AssertionError` on the D100's packets (unparsed trailing bytes); a spec-correct
parser that never crashes — and that reports any leftover bytes instead of
asserting on them — lets us stream telemetry now and diagnose the discrepancy.

Field order and presence follow the FTMS spec exactly. The one non-obvious rule
is the inverted **More Data** flag (bit 0): Instantaneous Speed is present when
bit 0 is *0*, so we flip it before testing presence. Every other bit means
"field present when 1".

Scaling (per the GATT Specification Supplement):
- speed          uint16 * 0.01 km/h
- cadence        uint16 * 0.5  rpm
- distance       uint24        m
- resistance     sint16        (unitless)
- power          sint16        W
- energy         uint16/uint16/uint8  kcal, kcal/h, kcal/min
- heart rate     uint8         bpm
- metabolic eq.  uint8  * 0.1
- elapsed/remain uint16        s
"""
from __future__ import annotations

# Indoor Bike Data flag bits (after the More-Data inversion described above).
_FIELDS_ORDER = (
    "speed_instant",
    "speed_average",
    "cadence_instant",
    "cadence_average",
    "distance_total",
    "resistance_level",
    "power_instant",
    "power_average",
    "energy",
    "heart_rate",
    "metabolic_equivalent",
    "time_elapsed",
    "time_remaining",
)


class _Reader:
    """Little-endian cursor over the characteristic payload."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self.pos = 0

    def _take(self, n: int) -> bytes:
        if self.pos + n > len(self._data):
            raise ValueError(
                f"truncated Indoor Bike Data: need {n} bytes at offset "
                f"{self.pos}, have {len(self._data) - self.pos}"
            )
        chunk = self._data[self.pos : self.pos + n]
        self.pos += n
        return chunk

    def u8(self) -> int:
        return self._take(1)[0]

    def u16(self) -> int:
        return int.from_bytes(self._take(2), "little", signed=False)

    def s16(self) -> int:
        return int.from_bytes(self._take(2), "little", signed=True)

    def u24(self) -> int:
        return int.from_bytes(self._take(3), "little", signed=False)

    def remaining(self) -> bytes:
        return self._data[self.pos :]


def parse_indoor_bike_data(data: bytes) -> dict:
    """Decode one Indoor Bike Data notification.

    Returns a dict with `flags` (raw uint16), whichever telemetry fields the
    flags mark present (SI-scaled), and — for diagnostics — `leftover_hex` if any
    bytes remain unconsumed. Never raises on trailing data; only raises
    `ValueError` if the payload is too short for a flagged field.
    """
    r = _Reader(data)
    flags = r.u16()
    # Invert bit 0 (More Data): Instantaneous Speed is present when it is 0.
    present = flags ^ 0x0001

    out: dict = {"flags": flags}

    def has(bit: int) -> bool:
        return bool(present & (1 << bit))

    if has(0):
        out["speed_instant_kmh"] = r.u16() * 0.01
    if has(1):
        out["speed_average_kmh"] = r.u16() * 0.01
    if has(2):
        out["cadence_instant_rpm"] = r.u16() * 0.5
    if has(3):
        out["cadence_average_rpm"] = r.u16() * 0.5
    if has(4):
        out["distance_total_m"] = r.u24()
    if has(5):
        out["resistance_level"] = r.s16()
    if has(6):
        out["power_instant_w"] = r.s16()
    if has(7):
        out["power_average_w"] = r.s16()
    if has(8):
        out["energy_total_kcal"] = r.u16()
        out["energy_per_hour_kcal"] = r.u16()
        out["energy_per_minute_kcal"] = r.u8()
    if has(9):
        out["heart_rate_bpm"] = r.u8()
    if has(10):
        out["metabolic_equivalent"] = r.u8() * 0.1
    if has(11):
        out["time_elapsed_s"] = r.u16()
    if has(12):
        out["time_remaining_s"] = r.u16()

    leftover = r.remaining()
    if leftover:
        out["leftover_hex"] = leftover.hex()
    return out
