"""Modbus-registerprofielen voor Marstek Venus-accu's.

De Venus E Gen2 en Gen3 gebruiken andere registers voor SOC en AC-vermogen.
De controleregisters (42000/42010/42020/42021/43000) zijn voor beide
generaties gelijk. De profielen zijn bewust declaratief: een nieuwe generatie
toevoegen is een blok toevoegen, geen nieuwe decoder schrijven.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

RegisterKind = Literal["u16", "i16", "u32", "i32", "ascii"]


@dataclass(frozen=True, slots=True)
class Field:
    name: str
    kind: RegisterKind = "u16"
    scale: float = 1.0
    words: int = 1
    unit: str = ""


@dataclass(frozen=True, slots=True)
class Block:
    address: int
    count: int
    fields: dict[int, Field] = field(default_factory=dict)
    optional: bool = False


@dataclass(frozen=True, slots=True)
class Profile:
    id: str
    label: str
    generation: int
    blocks: tuple[Block, ...]

    @property
    def max_block(self) -> int:
        return max(block.count for block in self.blocks)


GEN3 = Profile(
    id="venus_gen3",
    label="Venus Gen3",
    generation=3,
    blocks=(
        Block(
            30000,
            8,
            {
                0: Field("battery_voltage_v", "u16", 0.1, unit="V"),
                1: Field("battery_power_w", "i16", unit="W"),
                2: Field("temperature_1_c", "u16", 0.1, unit="°C"),
                3: Field("temperature_2_c", "u16", 0.1, unit="°C"),
                4: Field("ac_voltage_v", "u16", 0.1, unit="V"),
                5: Field("backup_voltage_v", "u16", 0.1, unit="V"),
                6: Field("ac_power_w", "i16", unit="W"),
                7: Field("backup_power_w", "i16", unit="W"),
            },
        ),
        Block(31000, 10, {0: Field("model_name", "ascii", words=4)}, optional=True),
        Block(
            32100,
            15,
            {
                0: Field("battery_voltage_2_v", "u16", 0.1, unit="V"),
                4: Field("soc_pct", "u16", unit="%"),
                5: Field("total_energy_wh", "u16", unit="Wh"),
                8: Field("battery_temperature_c", "u16", 0.1, unit="°C"),
            },
            optional=True,
        ),
        Block(
            33000,
            12,
            {
                0: Field("total_charge_kwh", "u32", 0.01, unit="kWh"),
                2: Field("total_discharge_kwh", "u32", 0.01, unit="kWh"),
                4: Field("daily_charge_kwh", "u32", 0.01, unit="kWh"),
                6: Field("daily_discharge_kwh", "u32", 0.01, unit="kWh"),
                8: Field("monthly_charge_kwh", "u32", 0.01, unit="kWh"),
                10: Field("monthly_discharge_kwh", "u32", 0.01, unit="kWh"),
            },
            optional=True,
        ),
        Block(
            34000,
            8,
            {
                0: Field("bms_voltage_v", "u16", 0.01, unit="V"),
                1: Field("bms_current_a", "i16", 0.1, unit="A"),
                2: Field("bms_soc_pct", "u16", 0.1, unit="%"),
                3: Field("cycles", "u16", unit=""),
                4: Field("max_cell_voltage_mv", "u16", unit="mV"),
                5: Field("min_cell_voltage_mv", "u16", unit="mV"),
            },
            optional=True,
        ),
        Block(
            35000,
            3,
            {
                0: Field("internal_temperature_c", "u16", 0.1, unit="°C"),
                1: Field("mos1_temperature_c", "u16", 0.1, unit="°C"),
                2: Field("mos2_temperature_c", "u16", 0.1, unit="°C"),
            },
            optional=True,
        ),
        Block(
            35100,
            1,
            {0: Field("inverter_state", "u16")},
            optional=True,
        ),
        Block(
            44002,
            2,
            {
                0: Field("max_charge_w", "u16", unit="W"),
                1: Field("max_discharge_w", "u16", unit="W"),
            },
            optional=True,
        ),
    ),
)

GEN2 = Profile(
    id="venus_gen2",
    label="Venus Gen2",
    generation=2,
    blocks=(
        Block(
            32100,
            6,
            {
                0: Field("battery_voltage_v", "u16", 0.01, unit="V"),
                4: Field("soc_pct", "u16", unit="%"),
                5: Field("total_energy_wh", "u16", unit="Wh"),
            },
        ),
        Block(
            32200,
            5,
            {
                0: Field("ac_voltage_v", "u16", 0.1, unit="V"),
                2: Field("ac_power_w", "i32", unit="W"),
                4: Field("frequency_hz", "u16", 0.1, unit="Hz"),
            },
        ),
        Block(
            33000,
            12,
            {
                0: Field("total_charge_kwh", "u32", 0.01, unit="kWh"),
                2: Field("total_discharge_kwh", "u32", 0.01, unit="kWh"),
                4: Field("daily_charge_kwh", "u32", 0.01, unit="kWh"),
                6: Field("daily_discharge_kwh", "u32", 0.01, unit="kWh"),
                8: Field("monthly_charge_kwh", "u32", 0.01, unit="kWh"),
                10: Field("monthly_discharge_kwh", "u32", 0.01, unit="kWh"),
            },
            optional=True,
        ),
        Block(
            35000,
            3,
            {
                0: Field("internal_temperature_c", "u16", 0.1, unit="°C"),
                1: Field("mos1_temperature_c", "u16", 0.1, unit="°C"),
                2: Field("mos2_temperature_c", "u16", 0.1, unit="°C"),
            },
            optional=True,
        ),
        Block(35100, 1, {0: Field("inverter_state", "u16")}, optional=True),
        Block(
            44002,
            2,
            {
                0: Field("max_charge_w", "u16", unit="W"),
                1: Field("max_discharge_w", "u16", unit="W"),
            },
            optional=True,
        ),
    ),
)

#: Registers die voor beide generaties gelijk zijn.
CONTROL_BLOCKS: tuple[Block, ...] = (
    Block(42000, 1, {0: Field("control_mode", "u16")}),
    Block(42010, 2, {0: Field("forced_action", "u16"), 1: Field("forced_soc_pct", "u16")}),
    Block(42020, 2, {0: Field("forced_charge_w", "u16"), 1: Field("forced_discharge_w", "u16")}),
    Block(43000, 1, {0: Field("work_mode", "u16")}),
)

CONTROL_MODE_ON = 0x55AA
CONTROL_MODE_OFF = 0x55BB


def profiles() -> tuple[Profile, ...]:
    return (GEN3, GEN2)


def profile_by_id(profile_id: str | None) -> Profile | None:
    for profile in profiles():
        if profile.id == profile_id:
            return profile
    return None


def decode_register(kind: RegisterKind, registers: list[int], offset: int, words: int) -> Any:
    if offset < 0 or offset + words > len(registers):
        return None
    if kind == "ascii":
        raw = b"".join(int(value).to_bytes(2, "big") for value in registers[offset : offset + words])
        return raw.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
    value = int(registers[offset]) & 0xFFFF
    if kind == "u16":
        return value
    if kind == "i16":
        return value - 0x10000 if value >= 0x8000 else value
    if offset + 1 >= len(registers):
        return None
    high = value
    low = int(registers[offset + 1]) & 0xFFFF
    combined = (high << 16) | low
    if kind == "u32":
        return combined
    return combined - 0x100000000 if combined >= 0x80000000 else combined


def decode_block(block: Block, registers: list[int]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for offset, point in block.fields.items():
        raw = decode_register(point.kind, registers, offset, point.words)
        if raw is None:
            continue
        if isinstance(raw, str):
            values[point.name] = raw
        else:
            values[point.name] = float(raw) * point.scale
    return values
