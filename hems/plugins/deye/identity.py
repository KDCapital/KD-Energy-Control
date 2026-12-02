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

from dataclasses import dataclass, field, replace
from typing import Any

from .transports import DeyeTransport, DeyeTransportError, swap_word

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
    byte_swap: bool = False
    raw: dict[int, int] = field(default_factory=dict)

    @property
    def is_three_phase(self) -> bool:
        return self.phases == 3

    @property
    def supports_remote(self) -> bool:
        return self.family in {FAMILY_3PH_LV, FAMILY_3PH_HV}

    @property
    def control_ready(self) -> bool:
        """Remote Mode mag als de hardware het toestaat of niet te lezen is.

        ``Allow_Remote`` (228) wordt niet als harde blokkade gebruikt. De
        praktijktest laat zien dat 1100 ook werkt wanneer 228 op 10 staat; de
        effectiviteitsmonitor bewaakt het resultaat.
        """
        # Allow_Remote (228) is in de praktijk geen harde voorwaarde: de
        # Remote Mode via 1100 werkt ook wanneer 228 op 10 staat. We gebruiken
        # 228 alleen als diagnostische waarde en proberen 1100 altijd.
        return self.supports_remote and self.grid_relay_closed is True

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
            "byte_swap": self.byte_swap,
            "control_ready": self.control_ready,
        }


async def _read_chunked(
    transport: DeyeTransport,
    start: int,
    count: int,
    chunk: int = IDENTITY_CHUNK,
    *,
    swap: bool = False,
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
            word = int(value)
            raw[start + offset + index] = swap_word(word) if swap else word
        offset += size
    return raw


async def read_identity(transport: DeyeTransport, *, swap: bool = False) -> DeyeIdentity:
    """Lees de identiteit. Gooit alleen bij een mislukte 0-59-read."""
    raw = await _read_chunked(
        transport,
        IDENTITY_BLOCK_START,
        IDENTITY_BLOCK_COUNT,
        swap=swap,
    )

    def reg(address: int, default: int = 0) -> int:
        return int(raw.get(address, default) or 0)

    allow_remote: bool | None = None
    try:
        values = await transport.read_holding(ALLOW_REMOTE_REGISTER, 1)
        word = int(values[0])
        if swap:
            word = swap_word(word)
        allow_remote = ((word >> ALLOW_REMOTE_SHIFT) & ALLOW_REMOTE_MASK) == ALLOW_REMOTE_MASK
        raw[ALLOW_REMOTE_REGISTER] = word
    except Exception:
        allow_remote = None

    grid_relay_closed: bool | None = None
    try:
        values = await transport.read_holding(GRID_RELAY_REGISTER, 1)
        word = int(values[0])
        if swap:
            word = swap_word(word)
        grid_relay_closed = bool(word & GRID_RELAY_MASK)
        raw[GRID_RELAY_REGISTER] = word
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
        byte_swap=swap,
        raw=raw,
    )


def _plausible_rated_power(value: float) -> bool:
    return 1000.0 <= value <= 200000.0


async def read_identity_auto(transport: DeyeTransport) -> DeyeIdentity:
    """Lees de identiteit en corrigeer een byte-swappende gateway.

    Sommige RS485-naar-TCP-adapters wisselen de bytes van elk 16-bit register.
    Dan leest device type 0x0005 in plaats van 0x0500. We proberen beide
    interpretaties en gebruiken de variant met een plausibel nominaal vermogen.
    Als alleen het device type afwijkend is, wordt alleen de familie hersteld en
    blijven de overige registers ongewijzigd.
    """
    direct = await read_identity(transport)
    if direct.family != FAMILY_UNSUPPORTED:
        return direct
    try:
        swapped = await read_identity(transport, swap=True)
    except Exception:
        return direct
    if swapped.family == FAMILY_UNSUPPORTED:
        return direct
    if _plausible_rated_power(swapped.rated_power_w):
        return swapped
    label = derive_model_label(
        device_type=swapped.device_type,
        generation=direct.generation,
        rated_power_w=direct.rated_power_w,
        mppt_count=direct.mppt_count,
        phases=direct.phases,
        battery_inputs=direct.battery_inputs,
    )
    return replace(
        direct,
        device_type=swapped.device_type,
        family=swapped.family,
        model_label=label,
        byte_swap=False,
    )
