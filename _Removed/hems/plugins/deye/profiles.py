"""Declaratieve Deye-modelprofielen.

Een profiel is data, geen model-specifieke Python. Nieuwe Deye-modellen kunnen
daardoor als YAML-bestand worden toegevoegd zonder de adapter te wijzigen.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ...adapters.modbus import ModbusDecodeError, decode_registers

PROFILE_DIR = Path(__file__).with_name("profiles")


class ProfilePoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    address: int
    count: int = 1
    data_type: str = "uint16"
    scale: float = 1.0
    sign: float = 1.0
    unit: str = ""
    role: str = ""
    kind: str = ""
    word_order: str = "big"


class DeyeProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    brand: str = "Deye"
    model: str
    display_name: str = ""
    model_patterns: list[str] = Field(default_factory=list)
    transport: str = "solarman_v5"
    port: int = 8899
    unit_id: int = 1
    read_only: bool = True
    verified: bool = False
    rated_power_w: int = 0
    battery_power_sign: float = 1.0
    description: str = ""
    points: list[ProfilePoint] = Field(default_factory=list)

    def point(self, key: str) -> ProfilePoint | None:
        return next((point for point in self.points if point.key == key), None)

    def decode(self, key: str, registers: list[int]) -> float:
        point = self.point(key)
        if point is None:
            raise KeyError(key)
        try:
            value = decode_registers(
                registers,
                point.data_type,
                scale=point.scale,
                word_order=point.word_order,
            )
        except ModbusDecodeError as exc:
            raise ValueError(f"{key}: {exc}") from exc
        value *= point.sign
        if key == "battery_power":
            value *= self.battery_power_sign
        return value


def load_profiles(directory: Path = PROFILE_DIR) -> list[DeyeProfile]:
    profiles: list[DeyeProfile] = []
    if not directory.exists():
        return profiles
    for path in sorted(directory.glob("*.yaml")):
        try:
            raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                profiles.append(DeyeProfile.model_validate(raw))
        except Exception:
            continue
    return profiles


PROFILES: list[DeyeProfile] = load_profiles()


def profile_for(profile_id: str) -> DeyeProfile | None:
    return next((profile for profile in PROFILES if profile.id == profile_id), None)


def profile_models() -> list[dict[str, Any]]:
    return [
        {
            "id": profile.id,
            "name": profile.display_name or profile.model,
            "model": profile.model,
            "transport": profile.transport,
            "port": profile.port,
            "verified": profile.verified,
            "read_only": profile.read_only,
            "description": profile.description,
        }
        for profile in PROFILES
    ]
