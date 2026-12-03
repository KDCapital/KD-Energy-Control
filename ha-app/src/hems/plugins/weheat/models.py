"""Weheat-payloads omzetten naar getypeerde waarden.

De API is camelCase en niet alle velden zijn op elk model of elke firmware
aanwezig. Alle parsers zijn daarom tolerant: een ontbrekend veld wordt ``None``
en nooit een verzonnen nul. Onbekende statussen en modelnummers blijven
zichtbaar in plaats van een fout te veroorzaken.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ...core.timeutil import ensure_utc
from .._common.heatpump import (
    cop_from_power,
    is_active,
    measurement_age_s,
    pwm_to_flow_m3h,
    state_label,
)

MODEL_NAMES: dict[int, str] = {
    0: "Blackbird P80",
    1: "Blackbird P60",
    2: "Sparrow P60",
    3: "Sparrow P60",
    4: "Sparrow P60",
    5: "Flint P40",
}

#: Toerental waarbij de compressor 100 % levert, voor het percentage in de UI.
NOMINAL_RPM: dict[int, float] = {0: 4500.0, 1: 5520.0, 2: 5520.0, 3: 5520.0, 4: 5520.0, 5: 5400.0}
DEFAULT_NOMINAL_RPM = 4500.0


def model_name(model_id: int | None) -> str:
    if model_id is None:
        return "Weheat warmtepomp"
    return MODEL_NAMES.get(model_id, f"Weheat warmtepomp (model {model_id})")


def nominal_rpm(model_id: int | None) -> float:
    if model_id is None:
        return DEFAULT_NOMINAL_RPM
    return NOMINAL_RPM.get(model_id, DEFAULT_NOMINAL_RPM)


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _bool(value: Any) -> bool | None:
    if value is None:
        return None
    return bool(value)


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ensure_utc(parsed)


@dataclass(slots=True)
class HeatPumpSummary:
    """Eén pomp uit ``GET /api/v1/heat-pumps``."""

    id: str
    serial: str = ""
    name: str = ""
    model_id: int | None = None
    firmware: str = ""
    has_dhw: bool = False
    boiler_type: int | None = None
    commissioned_at: datetime | None = None
    state: int | None = None

    @property
    def model(self) -> str:
        return model_name(self.model_id)

    @property
    def display_name(self) -> str:
        if self.name:
            return self.name
        return f"{self.model} · {self.serial}" if self.serial else self.model

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "serial": self.serial,
            "name": self.name,
            "model_id": self.model_id,
            "model": self.model,
            "firmware": self.firmware,
            "has_dhw": self.has_dhw,
            "boiler_type": self.boiler_type,
            "state": self.state,
            "state_label": state_label(self.state),
        }


@dataclass(slots=True)
class LatestLog:
    """De laatste logregel van één pomp (``/logs/latest``)."""

    timestamp: datetime | None = None
    interval_s: int | None = None
    is_online: bool | None = None
    state: int | None = None
    power_in_w: float | None = None
    power_out_w: float | None = None
    water_in_c: float | None = None
    water_out_c: float | None = None
    water_house_in_c: float | None = None
    air_in_c: float | None = None
    air_out_c: float | None = None
    room_c: float | None = None
    room_target_c: float | None = None
    thermostat_setpoint_c: float | None = None
    dhw_top_c: float | None = None
    dhw_bottom_c: float | None = None
    dhw_target_c: float | None = None
    dhw_control_method: int | None = None
    rpm: float | None = None
    ch_flow_pwm: float | None = None
    dhw_flow_pwm: float | None = None
    gas_boiler: bool | None = None
    electric_heater: bool | None = None
    water_pump: bool | None = None
    dhw_valve: bool | None = None
    cooling_status: int | None = None
    cooling_pause_reason: int | None = None
    cooling_stop_reason: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def state_label(self) -> str:
        return state_label(self.state)

    @property
    def cop(self) -> float | None:
        return cop_from_power(self.power_in_w, self.power_out_w, self.state)

    @property
    def ch_flow_m3h(self) -> float | None:
        return pwm_to_flow_m3h(self.ch_flow_pwm)

    @property
    def dhw_flow_m3h(self) -> float | None:
        return pwm_to_flow_m3h(self.dhw_flow_pwm)


@dataclass(slots=True)
class EnergyTotals:
    """Levenslange energietotalen (``/energy-logs/{id}/total``)."""

    electric_by_mode: dict[str, float] = field(default_factory=dict)
    indoor_by_mode: dict[str, float] = field(default_factory=dict)
    heat_out_by_mode: dict[str, float] = field(default_factory=dict)

    @property
    def electric_kwh(self) -> float | None:
        values = [*self.electric_by_mode.values(), *self.indoor_by_mode.values()]
        return round(sum(values), 6) if values else None

    @property
    def heat_kwh(self) -> float | None:
        values = list(self.heat_out_by_mode.values())
        return round(sum(values), 6) if values else None

    @property
    def seasonal_cop(self) -> float | None:
        electric = self.electric_kwh
        heat = self.heat_kwh
        if not electric or electric <= 0 or heat is None:
            return None
        return round(heat / electric, 2)


def parse_pumps(payload: Any) -> list[HeatPumpSummary]:
    """Lees de pomplijst; onbekende of ontbrekende velden degraderen netjes."""
    if not isinstance(payload, dict):
        return []
    rows = payload.get("data")
    if not isinstance(rows, list):
        return []
    pumps: list[HeatPumpSummary] = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        dhw_raw = _int(row.get("dhwType"))
        pumps.append(
            HeatPumpSummary(
                id=str(row["id"]),
                serial=_text(row.get("serialNumber")),
                name=_text(row.get("name")),
                model_id=_int(row.get("model")),
                firmware=_text(row.get("firmwareVersion")),
                has_dhw=dhw_raw == 1,
                boiler_type=_int(row.get("boilerType")),
                commissioned_at=_timestamp(row.get("commissionedAt")),
                state=_int(row.get("state")),
            )
        )
    return pumps


def parse_latest_log(payload: Any) -> LatestLog:
    if not isinstance(payload, dict):
        return LatestLog()
    return LatestLog(
        timestamp=_timestamp(payload.get("timestamp")),
        interval_s=_int(payload.get("interval")),
        is_online=_bool(payload.get("isOnline")),
        state=_int(payload.get("state")),
        power_in_w=_num(payload.get("cmMassPowerIn")),
        power_out_w=_num(payload.get("cmMassPowerOut")),
        water_in_c=_num(payload.get("tWaterIn")),
        water_out_c=_num(payload.get("tWaterOut")),
        water_house_in_c=_num(payload.get("tWaterHouseIn")),
        air_in_c=_num(payload.get("tAirIn")),
        air_out_c=_num(payload.get("tAirOut")),
        room_c=_num(payload.get("tRoom")),
        room_target_c=_num(payload.get("tRoomTarget")),
        thermostat_setpoint_c=_num(payload.get("tThermostatSetpoint")),
        dhw_top_c=_num(payload.get("t1")),
        dhw_bottom_c=_num(payload.get("t2")),
        dhw_target_c=_num(payload.get("dhwTargetTemperature")),
        dhw_control_method=_int(payload.get("dhwControlMethod")),
        rpm=_num(payload.get("rpm")),
        ch_flow_pwm=_num(payload.get("centralHeatingFlow")),
        dhw_flow_pwm=_num(payload.get("dhwFlow")),
        gas_boiler=_bool(payload.get("controlBridgeStatusDecodedGasBoiler")),
        electric_heater=_bool(payload.get("controlBridgeStatusDecodedElectricHeater")),
        water_pump=_bool(payload.get("controlBridgeStatusDecodedWaterPump")),
        dhw_valve=_bool(payload.get("controlBridgeStatusDecodedDhwValve")),
        cooling_status=_int(payload.get("coolingStatus")),
        cooling_pause_reason=_int(payload.get("coolingPauseReason")),
        cooling_stop_reason=_int(payload.get("coolingStopReason")),
        raw=dict(payload),
    )


# Per modus: (buitenunit-sleutels, binnenunit-sleutels). Ontdooien heeft er
# twee per unit, want verwarmen en tapwater worden apart gemeten.
_ELECTRIC_MODES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "heating": (("totalEInHeating",), ("totalEInIUHeating",)),
    "dhw": (("totalEInDhw",), ("totalEInIUDhw",)),
    "standby": (("totalEInStandby",), ("totalEInIUStandby",)),
    "cooling": (("totalEInCooling",), ("totalEInIUCooling",)),
    "defrost": (
        ("totalEInHeatingDefrost", "totalEInDhwDefrost"),
        ("totalEInIUHeatingDefrost", "totalEInIUDhwDefrost"),
    ),
}

_HEAT_MODES: dict[str, tuple[str, ...]] = {
    "heating": ("totalEOutHeating",),
    "dhw": ("totalEOutDhw",),
    "cooling": ("totalEOutCooling",),
    "defrost": ("totalEOutHeatingDefrost", "totalEOutDhwDefrost"),
}


def parse_energy_totals(payload: Any) -> EnergyTotals:
    if not isinstance(payload, dict):
        return EnergyTotals()
    electric: dict[str, float] = {}
    indoor: dict[str, float] = {}
    for mode, (outdoor_keys, indoor_keys) in _ELECTRIC_MODES.items():
        outdoor_values = [value for value in (_num(payload.get(key)) for key in outdoor_keys) if value is not None]
        indoor_values = [value for value in (_num(payload.get(key)) for key in indoor_keys) if value is not None]
        if outdoor_values:
            electric[mode] = sum(outdoor_values)
        if indoor_values:
            indoor[mode] = sum(indoor_values)
    heat: dict[str, float] = {}
    for mode, keys in _HEAT_MODES.items():
        known = [value for value in (_num(payload.get(key)) for key in keys) if value is not None]
        if known:
            heat[mode] = sum(known)
    return EnergyTotals(electric_by_mode=electric, indoor_by_mode=indoor, heat_out_by_mode=heat)


def build_extra(
    log: LatestLog,
    summary: HeatPumpSummary | None = None,
    totals: EnergyTotals | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Bouw de gedeelde ``extra``-vocabulaire plus Weheat-specifieke waarden."""
    state = log.state
    power_out = log.power_out_w
    rpm = log.rpm
    nominal = nominal_rpm(summary.model_id if summary else None)
    extra: dict[str, Any] = {
        "state": log.state_label,
        "state_code": state,
        "on": bool(log.is_online is not False and is_active(state)),
        "is_online": log.is_online,
        "cop": round(log.cop, 2) if log.cop is not None else None,
        "power_out_w": power_out,
        "indoor_temp_c": log.room_c,
        "outdoor_temp_c": log.air_in_c,
        "buffer_temp_c": log.water_out_c,
        "dhw_temp_c": log.dhw_top_c,
        "setpoint_c": log.room_target_c,
        "buffer_setpoint_c": log.thermostat_setpoint_c,
        "dhw_setpoint_c": log.dhw_target_c,
        "water_in_c": log.water_in_c,
        "water_out_c": log.water_out_c,
        "water_house_in_c": log.water_house_in_c,
        "air_in_c": log.air_in_c,
        "air_out_c": log.air_out_c,
        "dhw_top_c": log.dhw_top_c,
        "dhw_bottom_c": log.dhw_bottom_c,
        "dhw_target_c": log.dhw_target_c,
        "ch_flow_m3h": round(log.ch_flow_m3h, 2) if log.ch_flow_m3h is not None else None,
        "dhw_flow_m3h": round(log.dhw_flow_m3h, 2) if log.dhw_flow_m3h is not None else None,
        "rpm": rpm,
        "compressor_pct": round(100.0 * rpm / nominal, 1) if rpm is not None and nominal > 0 else None,
        "gas_boiler": log.gas_boiler,
        "electric_heater": log.electric_heater,
        "water_pump": log.water_pump,
        "dhw_valve": log.dhw_valve,
        "cooling_status": log.cooling_status,
        "cooling_pause_reason": log.cooling_pause_reason,
        "cooling_stop_reason": log.cooling_stop_reason,
        "measured_at": log.timestamp.isoformat() if log.timestamp else None,
        "age_s": measurement_age_s(log.timestamp, now),
        "model": summary.model if summary else None,
        "serial": summary.serial if summary else None,
        "firmware": summary.firmware if summary else None,
        "dhw_control_method": log.dhw_control_method,
        "energy_electric_kwh": totals.electric_kwh if totals else None,
        "energy_heat_kwh": totals.heat_kwh if totals else None,
        "energy_by_mode": dict(totals.electric_by_mode) if totals else {},
        "cop_seasonal": totals.seasonal_cop if totals else None,
    }
    return {key: value for key, value in extra.items() if value is not None}


__all__ = [
    "DEFAULT_NOMINAL_RPM",
    "MODEL_NAMES",
    "NOMINAL_RPM",
    "EnergyTotals",
    "HeatPumpSummary",
    "LatestLog",
    "build_extra",
    "model_name",
    "nominal_rpm",
    "parse_energy_totals",
    "parse_latest_log",
    "parse_pumps",
]
