"""Parseermodellen voor de HomeWizard P1 API v2.

De API laat velden weg die niet beschikbaar zijn. Alle velden zijn daarom
optioneel en de mapping valt terug op tariffotalen of fasewaarden.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class HomeWizardMeasurement(BaseModel):
    model_config = ConfigDict(extra="allow")

    unique_id: str | None = None
    protocol_version: int | None = None
    meter_model: str | None = None
    timestamp: str | None = None
    tariff: int | None = None

    energy_import_kwh: float | None = None
    energy_import_t1_kwh: float | None = None
    energy_import_t2_kwh: float | None = None
    energy_import_t3_kwh: float | None = None
    energy_import_t4_kwh: float | None = None
    energy_export_kwh: float | None = None
    energy_export_t1_kwh: float | None = None
    energy_export_t2_kwh: float | None = None
    energy_export_t3_kwh: float | None = None
    energy_export_t4_kwh: float | None = None

    power_w: float | None = None
    power_l1_w: float | None = None
    power_l2_w: float | None = None
    power_l3_w: float | None = None
    voltage_v: float | None = None
    voltage_l1_v: float | None = None
    voltage_l2_v: float | None = None
    voltage_l3_v: float | None = None
    current_a: float | None = None
    current_l1_a: float | None = None
    current_l2_a: float | None = None
    current_l3_a: float | None = None
    frequency_hz: float | None = None

    any_power_fail_count: int | None = None
    long_power_fail_count: int | None = None
    average_power_15m_w: float | None = None
    monthly_power_peak_w: float | None = None

    external: list[dict[str, Any]] = Field(default_factory=list)

    def import_total(self) -> float | None:
        if self.energy_import_kwh is not None:
            return self.energy_import_kwh
        values = [self.energy_import_t1_kwh, self.energy_import_t2_kwh, self.energy_import_t3_kwh, self.energy_import_t4_kwh]
        present = [value for value in values if value is not None]
        return sum(present) if present else None

    def export_total(self) -> float | None:
        if self.energy_export_kwh is not None:
            return self.energy_export_kwh
        values = [self.energy_export_t1_kwh, self.energy_export_t2_kwh, self.energy_export_t3_kwh, self.energy_export_t4_kwh]
        present = [value for value in values if value is not None]
        return sum(present) if present else None

    def gas_m3(self) -> float | None:
        for external in self.external:
            if str(external.get("type")) == "gas_meter" and str(external.get("unit")) == "m3":
                try:
                    return float(external["value"])
                except (KeyError, TypeError, ValueError):
                    continue
        return None

    def phases(self) -> int:
        if any(value is not None for value in (self.power_l3_w, self.voltage_l3_v, self.current_l3_a)):
            return 3
        if any(value is not None for value in (self.power_l2_w, self.voltage_l2_v, self.current_l2_a)):
            return 2
        return 1

    def meter_timestamp(self) -> datetime | None:
        if not self.timestamp:
            return None
        try:
            return datetime.fromisoformat(self.timestamp)
        except ValueError:
            return None


class HomeWizardDeviceInfo(BaseModel):
    model_config = ConfigDict(extra="allow")

    product_name: str = ""
    product_type: str = ""
    serial: str = ""
    firmware_version: str = ""
    api_version: str = ""


def parse_measurement(payload: dict[str, Any]) -> HomeWizardMeasurement:
    return HomeWizardMeasurement.model_validate(payload)


def parse_device_info(payload: dict[str, Any]) -> HomeWizardDeviceInfo:
    return HomeWizardDeviceInfo.model_validate(payload)


def normalize_v1_measurement(payload: dict[str, Any]) -> dict[str, Any]:
    """Vertaal HomeWizard API v1-veldnamen naar het v2-model.

    v1 gebruikt ``total_power_import_kwh`` en ``active_power_w``; v2 gebruikt
    ``energy_import_kwh`` en ``power_w``. De rest van de plugin werkt daardoor
    met één meetmodel, ongeacht de gekozen API-versie.
    """
    normalized = dict(payload)
    mappings = {
        "energy_import_kwh": "total_power_import_kwh",
        "energy_import_t1_kwh": "total_power_import_t1_kwh",
        "energy_import_t2_kwh": "total_power_import_t2_kwh",
        "energy_import_t3_kwh": "total_power_import_t3_kwh",
        "energy_import_t4_kwh": "total_power_import_t4_kwh",
        "energy_export_kwh": "total_power_export_kwh",
        "energy_export_t1_kwh": "total_power_export_t1_kwh",
        "energy_export_t2_kwh": "total_power_export_t2_kwh",
        "energy_export_t3_kwh": "total_power_export_t3_kwh",
        "energy_export_t4_kwh": "total_power_export_t4_kwh",
        "power_w": "active_power_w",
        "power_l1_w": "active_power_l1_w",
        "power_l2_w": "active_power_l2_w",
        "power_l3_w": "active_power_l3_w",
        "voltage_v": "active_voltage_v",
        "voltage_l1_v": "active_voltage_l1_v",
        "voltage_l2_v": "active_voltage_l2_v",
        "voltage_l3_v": "active_voltage_l3_v",
        "current_a": "active_current_a",
        "current_l1_a": "active_current_l1_a",
        "current_l2_a": "active_current_l2_a",
        "current_l3_a": "active_current_l3_a",
        "frequency_hz": "active_frequency_hz",
        "protocol_version": "smr_version",
        "tariff": "active_tariff",
    }
    for target, source in mappings.items():
        if target not in normalized and source in payload:
            normalized[target] = payload[source]
    if "energy_import_kwh" not in normalized:
        parts = [payload.get(f"total_power_import_t{i}_kwh") for i in range(1, 5)]
        present = [float(value) for value in parts if value is not None]
        if present:
            normalized["energy_import_kwh"] = sum(present)
    if "energy_export_kwh" not in normalized:
        parts = [payload.get(f"total_power_export_t{i}_kwh") for i in range(1, 5)]
        present = [float(value) for value in parts if value is not None]
        if present:
            normalized["energy_export_kwh"] = sum(present)
    if "voltage_l1_v" not in normalized and "voltage_v" in normalized:
        normalized["voltage_l1_v"] = normalized["voltage_v"]
    if "current_l1_a" not in normalized and "current_a" in normalized:
        normalized["current_l1_a"] = normalized["current_a"]
    gas = payload.get("total_gas_m3")
    if gas is not None and not normalized.get("external"):
        normalized["external"] = [
            {
                "type": "gas_meter",
                "value": gas,
                "unit": "m3",
                "timestamp": payload.get("gas_timestamp"),
            }
        ]
    return normalized
