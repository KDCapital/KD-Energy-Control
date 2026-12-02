"""Declaratieve Deye-familieprofielen.

Een profiel is data, geen model-specifieke Python. De plugin leest eerst de
identiteit (device type, rated power, MPPT/fases, batterij-ingangen) en kiest
daarna het familieprofiel. Conditionele punten (PV3/PV4, battery2) worden op
basis van die identiteit gefilterd.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ...adapters.modbus import ModbusDecodeError, decode_registers
from .identity import DeyeIdentity

logger = logging.getLogger(__name__)

PROFILE_DIR = Path(__file__).with_name("profiles") / "families"


class ProfileError(ValueError):
    """Profiel of registerwaarde kan niet worden gedecodeerd."""


class ProfilePoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    address: int
    count: int = 1
    data_type: str = "uint16"
    scale: float = 1.0
    offset: float = 0.0
    sign: float = 1.0
    unit: str = ""
    role: str = ""
    kind: str = ""
    word_order: str = "big"
    high_address: int | None = None
    requires: dict[str, Any] = Field(default_factory=dict)


class ControlConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled_register: int = 1100
    remote_mode_value: int = 1
    watchdog_register: int = 1101
    side_register: int = 1104
    strategy_register: int = 1105
    power_register: int = 1109
    soc_register: int = 1110
    side_battery: int = 1
    strategy_power: int = 2
    strategy_power_soc: int = 5
    watchdog_s: int = 120
    heartbeat_s: int = 30
    power_full_scale: int = 1000
    soc_scale: int = 10
    allow_remote_register: int = 228
    grid_relay_register: int = 552
    verified: bool = False


class LimitsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    charge_current: int = 212
    discharge_current: int = 213
    max_charge_current: int = 108
    max_discharge_current: int = 109


class FamilyProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    model: str = ""
    description: str = ""
    device_types: list[int]
    phases: int = 3
    battery_inputs: list[int] = Field(default_factory=lambda: [1, 2])
    high_words_required: bool = False
    verified: bool = False
    points: list[ProfilePoint] = Field(default_factory=list)
    control: ControlConfig | None = None
    limits: LimitsConfig = Field(default_factory=LimitsConfig)


@dataclass(frozen=True)
class ReadBlock:
    start: int
    count: int

    @property
    def end(self) -> int:
        return self.start + self.count


def load_profiles(directory: Path = PROFILE_DIR) -> list[FamilyProfile]:
    profiles: list[FamilyProfile] = []
    if not directory.exists():
        return profiles
    for path in sorted(directory.glob("*.yaml")):
        try:
            raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                profiles.append(FamilyProfile.model_validate(raw))
        except Exception:
            logger.exception("Deye-profiel %s laden mislukt; overgeslagen", path.name)
    return profiles


PROFILES: list[FamilyProfile] = load_profiles()


def profile_for_id(profile_id: str) -> FamilyProfile | None:
    return next((profile for profile in PROFILES if profile.id == profile_id), None)


def profile_for_device_type(device_type: int) -> FamilyProfile | None:
    return next(
        (profile for profile in PROFILES if device_type in profile.device_types),
        None,
    )


def _matches(requires: dict[str, Any], identity: DeyeIdentity) -> bool:
    for key, expected in requires.items():
        if (key == "mppt_min" and identity.mppt_count < int(expected)) or (key == "battery_inputs_min" and identity.battery_inputs < int(expected)) or (key == "phases" and identity.phases != int(expected)) or (key == "generation_min" and identity.generation < int(expected)) or (key == "device_type" and identity.device_type != int(expected)) or (key == "split_phase" and identity.split_phase is not bool(expected)):
            return False
        elif key not in {
            "mppt_min",
            "battery_inputs_min",
            "phases",
            "generation_min",
            "device_type",
            "split_phase",
        }:
            logger.warning("Onbekende profielvoorwaarde %r; punt overgeslagen", key)
            return False
    return True


def filtered_points(profile: FamilyProfile, identity: DeyeIdentity) -> list[ProfilePoint]:
    return [point for point in profile.points if _matches(point.requires, identity)]


def build_read_blocks(
    points: list[ProfilePoint],
    *,
    max_regs: int = 16,
    max_gap: int = 2,
    include_high: bool = True,
) -> list[ReadBlock]:
    """Groepeer registers in zo weinig en zo klein mogelijke blokken.

    ``include_high=False`` laat de 32-bit high words apart lezen. Dat is nodig
    voor oudere firmware die de high words nog niet heeft: de low word blijft
    dan als 16-bit fallback bruikbaar.
    """
    segments: set[tuple[int, int]] = set()
    for point in points:
        segments.add((point.address, max(1, point.count)))
        if include_high and point.high_address is not None:
            segments.add((point.high_address, 1))
    ordered = sorted(segments)
    blocks: list[ReadBlock] = []
    current_start: int | None = None
    current_end = 0
    for start, count in ordered:
        if count > max_regs:
            raise ProfileError(f"registerblok {start}+{count} is groter dan {max_regs}")
        if current_start is None:
            current_start, current_end = start, start + count
            continue
        gap = start - current_end
        if start + count <= current_start + max_regs and gap <= max_gap:
            current_end = max(current_end, start + count)
        else:
            blocks.append(ReadBlock(current_start, current_end - current_start))
            current_start, current_end = start, start + count
    if current_start is not None:
        blocks.append(ReadBlock(current_start, current_end - current_start))
    return blocks


def decode_point(point: ProfilePoint, raw: dict[int, int]) -> float:
    try:
        if point.high_address is not None and point.high_address in raw:
            registers = [int(raw[point.address]), int(raw[point.high_address])]
            value = decode_registers(
                registers,
                point.data_type,
                scale=point.scale,
                word_order="little",
            )
        elif point.high_address is not None:
            # Oudere firmware zonder high word: gebruik de low word als
            # 16-bit fallback. Voor LV tot 32 kW is dat voldoende.
            fallback_type = "uint16" if "uint" in point.data_type.lower() else "int16"
            value = decode_registers(
                [int(raw[point.address])],
                fallback_type,
                scale=point.scale,
                word_order="big",
            )
        else:
            registers = [int(raw[point.address + offset]) for offset in range(point.count)]
            value = decode_registers(
                registers,
                point.data_type,
                scale=point.scale,
                word_order=point.word_order,
            )
    except (KeyError, ModbusDecodeError) as exc:
        raise ProfileError(f"{point.key}: {exc}") from exc
    return value * point.sign + point.offset


def decode_points(
    points: list[ProfilePoint], raw: dict[int, int]
) -> dict[str, float]:
    values: dict[str, float] = {}
    for point in points:
        try:
            values[point.key] = decode_point(point, raw)
        except ProfileError as exc:
            logger.warning("Deye-punt %s overslaan: %s", point.key, exc)
    return values


def profile_models() -> list[dict[str, Any]]:
    models: list[dict[str, Any]] = [
        {
            "id": "auto",
            "name": "Automatisch (Deye 3-fase LV/HV)",
            "model": "Deye 3-fase",
            "transport": "modbus_tcp",
            "port": 502,
            "verified": True,
            "read_only": False,
            "description": "Leest device type, rated power, MPPT/fases en kiest het juiste familieprofiel.",
        }
    ]
    for profile in PROFILES:
        models.append(
            {
                "id": profile.id,
                "name": profile.name,
                "model": profile.model or profile.id,
                "transport": "modbus_tcp",
                "port": 502,
                "verified": profile.verified,
                "read_only": profile.control is None,
                "description": profile.description,
            }
        )
    return models


def high_addresses(points: list[ProfilePoint]) -> list[int]:
    """Unieke high-word-adressen, gesorteerd."""
    return sorted({point.high_address for point in points if point.high_address is not None})


def profile_choices() -> dict[str, FamilyProfile]:
    return {profile.id: profile for profile in PROFILES}
