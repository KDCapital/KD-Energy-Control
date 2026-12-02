"""Identiteit en modeldetectie voor Deye hybride omvormers.

De officiële Deye Modbus-documentatie (V105.4) legt de identiteit vast in de
registers 000-059. Daarmee kan één plugin de platformfamilie, het nominale
vermogen, het aantal MPPT's/fases en de batterijconfiguratie bepalen zonder per
model een aparte plugin te bouwen.

De exacte marketing-SKU staat niet als één string in de registers. De plugin
leidt daarom een label af uit device type, generatie, rated power, MPPT/fases en
batterij-ingangen. Voor de besturing is dat voldoende: de registerindeling is
familiegebonden, niet SKU-gebonden.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .transports import DeyeTransport, DeyeTransportError

# Device types uit de officiële documentatie.
DEVICE_TYPE_SINGLE_PHASE = 0x0300
DEVICE_TYPE_MICRO = 0x0400
DEVICE_TYPE_THREE_PHASE_LV = 0x0500
DEVICE_TYPE_THREE_PHASE_HV_6_15 = 0x0600
DEVICE_TYPE_THREE_PHASE_HV_20_50 = 0x0601
DEVICE_TYPE_PCS = 0x0800
DEVICE_TYPE_BALCONY = 0x0900

FAMILY_1PH_LV = "deye_1ph_lv"
FAMILY_3PH_LV = "deye_3ph_lv"
FAMILY_3PH_HV = "deye_3ph_hv"
FAMILY_UNSUPPORTED = "unsupported"

SUPPORTED_THREE_PHASE = {
    DEVICE_TYPE_THREE_PHASE_LV: FAMILY_3PH_LV,
    DEVICE_TYPE_THREE_PHASE_HV_6_15: FAMILY_3PH_HV,
    DEVICE_TYPE_THREE_PHASE_HV_20_50: FAMILY_3PH_HV,
}

# Registers die samen de identiteit vormen.
IDENTITY_BLOCK_START = 0
IDENTITY_BLOCK_COUNT = 60
IDENTITY_CHUNK = 16
ALLOW_REMOTE_REGISTER = 228
GRID_RELAY_REGISTER = 552
GRID_RELAY_MASK = 0x04
ALLOW_REMOTE_MASK = 0x3
ALLOW_REMOTE_SHIFT = 14


def _decode_ascii(registers: list[int]) -> str:
    data = bytearray()
    for value in registers:
        data.extend(((value >> 8) & 0xFF, value & 0xFF))
    return bytes(data).decode("ascii", errors="ignore").strip("\x00 ").strip()


def family_for_device_type(device_type: int) -> str:
    if device_type == DEVICE_TYPE_SINGLE_PHASE:
        return FAMILY_1PH_LV
    return SUPPORTED_THREE_PHASE.get(device_type, FAMILY_UNSUPPORTED)


def _kw(rated_power_w: float) -> str:
    value = rated_power_w / 1000.0
    if abs(value - round(value)) < 0.05:
        return str(round(value))
    return f"{value:.1f}".rstrip("0").rstrip(".")


def derive_model_label(
    *,
    device_type: int,
    generation: int,
    rated_power_w: float,
    mppt_count: int,
    phases: int,
    battery_inputs: int,
) -> str:
    """Leid een herkenbaar label af; nooit een harde eis voor de werking."""
    kw = _kw(rated_power_w) if rated_power_w > 0 else "?"
    family = family_for_device_type(device_type)
    gen = f"SG{generation:02d}" if 1 <= generation <= 9 else ""
    if family == FAMILY_3PH_LV:
        suffix = f"{gen}LP3" if gen else "3-fase LV"
        label = f"SUN-{kw}K-{suffix}" if gen else f"Deye 3-fase LV {kw} kW"
        detail = f"{mppt_count} MPPT · {phases} fase · {battery_inputs} batterij-ingang"
        return f"{label} ({detail})"
    if family == FAMILY_3PH_HV:
        suffix = f"{gen}HP3" if gen else "3-fase HV"
        label = f"SUN-{kw}K-{suffix}" if gen else f"Deye 3-fase HV {kw} kW"
        detail = f"{mppt_count} MPPT · {phases} fase · {battery_inputs} batterij-ingang"
        return f"{label} ({detail})"
    if family == FAMILY_1PH_LV:
        suffix = f"{gen}LP1" if gen else "1-fase LV"
        label = f"SUN-{kw}K-{suffix}" if gen else f"Deye 1-fase LV {kw} kW"
        return f"{label} ({mppt_count} MPPT · {battery_inputs} batterij-ingang)"
    if device_type:
        return f"Deye onbekend platform 0x{device_type:04X}"
    return "Deye onbekend"


@dataclass(frozen=True)
class DeyeIdentity:
    """Gedecodeerde identiteit uit registers 000-059 (en 228/552)."""

    device_type: int
    protocol_version: int
    serial: str
    firmware: dict[str, int] = field(default_factory=dict)
    rated_power_w: float = 0.0
    mppt_count: int = 0
    phases: int = 3
    battery_inputs: int = 1
    split_phase: bool = False
    generation: int = 0
    series: str = ""
    grid_standard: int = 0
    allow_remote: bool | None = None
    grid_relay_closed: bool | None = None
    family: str = FAMILY_UNSUPPORTED
    model_label: str = "Deye"
    raw: dict[int, int] = field(default_factory=dict)

    @property
    def is_three_phase(self) -> bool:
        return self.phases == 3

    @property
    def supports_remote(self) -> bool:
        return self.family in {FAMILY_3PH_LV, FAMILY_3PH_HV}

    @property
    def control_ready(self) -> bool:
        """Remote Mode mag alleen als de hardware dit expliciet toestaat."""
        return (
            self.supports_remote
            and self.allow_remote is True
            and self.grid_relay_closed is True
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "device_type": f"0x{self.device_type:04X}",
            "family": self.family,
            "model": self.model_label,
            "protocol_version": self.protocol_version,
            "serial": self.serial,
            "firmware": dict(self.firmware),
            "rated_power_w": self.rated_power_w,
            "mppt_count": self.mppt_count,
            "phases": self.phases,
            "battery_inputs": self.battery_inputs,
            "split_phase": self.split_phase,
            "generation": self.generation,
            "series": self.series,
            "grid_standard": self.grid_standard,
            "allow_remote": self.allow_remote,
            "grid_relay_closed": self.grid_relay_closed,
            "control_ready": self.control_ready,
        }


async def _read_chunked(
    transport: DeyeTransport, start: int, count: int, chunk: int = IDENTITY_CHUNK
) -> dict[int, int]:
    raw: dict[int, int] = {}
    offset = 0
    while offset < count:
        size = min(chunk, count - offset)
        values = await transport.read_holding(start + offset, size)
        if len(values) != size:
            raise DeyeTransportError(
                f"identiteitsblok {start + offset} gaf {len(values)} registers, verwacht {size}"
            )
        for index, value in enumerate(values):
            raw[start + offset + index] = int(value)
        offset += size
    return raw


async def read_identity(transport: DeyeTransport) -> DeyeIdentity:
    """Lees de identiteit. Gooit alleen bij een mislukte 0-59-read."""
    raw = await _read_chunked(transport, IDENTITY_BLOCK_START, IDENTITY_BLOCK_COUNT)

    def reg(address: int, default: int = 0) -> int:
        return int(raw.get(address, default) or 0)

    allow_remote: bool | None = None
    try:
        values = await transport.read_holding(ALLOW_REMOTE_REGISTER, 1)
        allow_remote = ((int(values[0]) >> ALLOW_REMOTE_SHIFT) & ALLOW_REMOTE_MASK) == ALLOW_REMOTE_MASK
        raw[ALLOW_REMOTE_REGISTER] = int(values[0])
    except Exception:
        allow_remote = None

    grid_relay_closed: bool | None = None
    try:
        values = await transport.read_holding(GRID_RELAY_REGISTER, 1)
        grid_relay_closed = bool(int(values[0]) & GRID_RELAY_MASK)
        raw[GRID_RELAY_REGISTER] = int(values[0])
    except Exception:
        grid_relay_closed = None

    device_type = reg(0)
    generation = reg(28)
    rated_power_w = ((reg(21) << 16) | reg(20)) * 0.1
    mppt_phases = reg(22)
    mppt_count = (mppt_phases >> 8) & 0xFF or 2
    phases = mppt_phases & 0xFF or 3
    battery_inputs = reg(24) or 1
    split_phase = reg(25) == 1
    series = chr(reg(29)) if 65 <= reg(29) <= 90 else ""
    firmware = {str(address): reg(address) for address in range(10, 20)}
    protocol_version = reg(2) or reg(8)
    family = family_for_device_type(device_type)
    label = derive_model_label(
        device_type=device_type,
        generation=generation,
        rated_power_w=rated_power_w,
        mppt_count=mppt_count,
        phases=phases,
        battery_inputs=battery_inputs,
    )

    return DeyeIdentity(
        device_type=device_type,
        protocol_version=protocol_version,
        serial=_decode_ascii([reg(address) for address in range(3, 8)]),
        firmware=firmware,
        rated_power_w=rated_power_w,
        mppt_count=mppt_count,
        phases=phases,
        battery_inputs=battery_inputs,
        split_phase=split_phase,
        generation=generation,
        series=series,
        grid_standard=reg(26),
        allow_remote=allow_remote,
        grid_relay_closed=grid_relay_closed,
        family=family,
        model_label=label,
        raw=raw,
    )
