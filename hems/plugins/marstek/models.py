"""Model- en statusmodellen voor Marstek-accu's.

De Open API en de Modbus-registers leveren per model andere velden en schalen.
Deze module normaliseert alles naar de HEMS-conventie:

* ``power_w`` > 0 = laden, < 0 = ontladen;
* ``soc_pct`` in procenten;
* energie in kWh;
* temperatuur in °C.

De modellenlijst is bewust data-gedreven: onbekende firmware valt terug op
conservatieve Venus-defaults en de adapter leest de werkelijke grenzen
(``bat_cap``, ``max_charge_power``, 44002/44003) bij de eerste poll.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class ModelInfo:
    """Kenmerken van één Marstek-model."""

    id: str
    label: str
    capacity_kwh: float
    max_charge_w: float
    max_discharge_w: float
    has_pv: bool = False


MODELS: tuple[ModelInfo, ...] = (
    ModelInfo("venus_e_3_0", "Venus E 3.0", 5.12, 2500.0, 2500.0),
    ModelInfo("venus_e_4_0", "Venus E 4.0", 5.12, 3000.0, 3000.0),
    ModelInfo("venus_e", "Venus E", 5.12, 2500.0, 2500.0),
    ModelInfo("venus_e_mini", "Venus E Mini", 2.09, 1500.0, 1500.0),
    ModelInfo("venus_e_pro", "Venus E Pro", 2.08, 2000.0, 2000.0, has_pv=True),
    ModelInfo("venus_e_max", "Venus E Max", 10.0, 3600.0, 3600.0),
    ModelInfo("venus_a", "Venus A", 2.12, 1500.0, 1500.0, has_pv=True),
    ModelInfo("venus_d", "Venus D", 2.56, 2200.0, 2200.0, has_pv=True),
    ModelInfo("venus_c", "Venus C", 2.56, 2500.0, 2500.0),
    ModelInfo("unknown", "Marstek (onbekend model)", 5.12, 2500.0, 2500.0),
)

_BY_ID = {model.id: model for model in MODELS}
DEFAULT_MODEL = _BY_ID["unknown"]

#: ``Sys.GetInfo.power_version`` codes naar watt (Marstek Open API).
POWER_VERSION_CODES: dict[int, float] = {0: 2500.0, 1: 800.0, 3: 2200.0, 5: 1500.0}


def model_by_id(model_id: str | None) -> ModelInfo:
    return _BY_ID.get(str(model_id or ""), DEFAULT_MODEL)


def detect_model(device_type: str | None, capacity_wh: float | None = None) -> ModelInfo:
    """Leid het model af uit de device-type-string van de firmware."""
    raw = str(device_type or "").strip()
    normalized = raw.lower().replace(" ", "").replace("_", "").replace("-", "")
    if "3.0" in raw or "vnse3" in normalized:
        return _BY_ID["venus_e_3_0"]
    if "4.0" in raw or "vnse4" in normalized:
        return _BY_ID["venus_e_4_0"]
    if "mini" in normalized or "vnsm" in normalized:
        return _BY_ID["venus_e_mini"]
    if "pro" in normalized:
        return _BY_ID["venus_e_pro"]
    if "max" in normalized:
        return _BY_ID["venus_e_max"]
    if "venusa" in normalized or "vnsa" in normalized:
        return _BY_ID["venus_a"]
    if "venusd" in normalized or "vnsd" in normalized:
        return _BY_ID["venus_d"]
    if "venusc" in normalized or "vnsc" in normalized:
        return _BY_ID["venus_c"]
    if "venuse" in normalized or "vnse" in normalized:
        return _BY_ID["venus_e"]
    # Onbekend device_type maar wel een capaciteit: kies op basis van de
    # levensgrootte, zodat een cluster niet standaard op 5 kWh wordt gepland.
    if capacity_wh is not None and capacity_wh > 0:
        kwh = capacity_wh / 1000.0
        if kwh >= 8.0:
            return ModelInfo("detected_large", f"Marstek {kwh:.1f} kWh", kwh, 3600.0, 3600.0)
        if kwh <= 2.5:
            return ModelInfo("detected_small", f"Marstek {kwh:.1f} kWh", kwh, 1500.0, 1500.0)
    return DEFAULT_MODEL


@dataclass(slots=True)
class MarstekStatus:
    """Genormaliseerde momentopname van één Marstek-unit."""

    model: str = ""
    model_label: str = ""
    firmware: str = ""
    soc_pct: float | None = None
    power_w: float = 0.0
    capacity_kwh: float | None = None
    temperature_c: float | None = None
    mode: str = ""
    inverter_state: int | None = None
    grid_power_w: float | None = None
    pv_power_w: float | None = None
    energy_charge_kwh: float | None = None
    energy_discharge_kwh: float | None = None
    max_charge_w: float | None = None
    max_discharge_w: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "model_label": self.model_label,
            "firmware": self.firmware,
            "soc_pct": self.soc_pct,
            "power_w": self.power_w,
            "capacity_kwh": self.capacity_kwh,
            "temperature_c": self.temperature_c,
            "mode": self.mode,
            "inverter_state": self.inverter_state,
            "grid_power_w": self.grid_power_w,
            "pv_power_w": self.pv_power_w,
            "energy_charge_kwh": self.energy_charge_kwh,
            "energy_discharge_kwh": self.energy_discharge_kwh,
            "max_charge_w": self.max_charge_w,
            "max_discharge_w": self.max_discharge_w,
            "warnings": list(self.warnings),
        }


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def _first(data: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        if key in data:
            value = _num(data.get(key))
            if value is not None:
                return value
    return None


def _text(data: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
    return ""


def apply_device_info(status: MarstekStatus, data: dict[str, Any]) -> MarstekStatus:
    """Verwerk een ``Marstek.GetDevice``-resultaat."""
    device_type = _text(data, "device_type", "device")
    version = _text(data, "version", "ver", "fw")
    if device_type:
        status.model = device_type
    if version:
        status.firmware = version
    model = detect_model(device_type, (status.capacity_kwh or 0.0) * 1000.0 or None)
    status.model_label = model.label
    status.raw["device"] = data
    return status


def apply_es_status(status: MarstekStatus, data: dict[str, Any]) -> MarstekStatus:
    """Verwerk een ``ES.GetStatus``-resultaat."""
    soc = _num(data.get("bat_soc"))
    if soc is not None:
        status.soc_pct = max(0.0, min(100.0, soc))
    bat_power = _num(data.get("bat_power"))
    if bat_power is not None:
        # Marstek: positief = laden, negatief = ontladen. Precies de HEMS-
        # conventie, dus geen tekenwissel.
        status.power_w = bat_power
    elif _num(data.get("ongrid_power")) is not None:
        # Oudere firmware: ongrid_power > 0 betekent leveren (ontladen).
        status.power_w = -float(_num(data.get("ongrid_power")) or 0.0)
    capacity = _num(data.get("bat_cap"))
    if capacity is not None and capacity > 0:
        status.capacity_kwh = capacity / 1000.0
    pv_power = _num(data.get("pv_power"))
    if pv_power is not None:
        status.pv_power_w = pv_power
    ongrid = _num(data.get("ongrid_power"))
    if ongrid is not None:
        status.grid_power_w = ongrid
    status.raw["es"] = data
    return status


def apply_bat_status(status: MarstekStatus, data: dict[str, Any]) -> MarstekStatus:
    """Verwerk een ``Bat.GetStatus``-resultaat."""
    soc = _num(data.get("soc"))
    if soc is not None:
        status.soc_pct = max(0.0, min(100.0, soc))
    temperature = _num(data.get("bat_temp"))
    if temperature is not None:
        # Sommige firmware rapporteert in 0,1 °C; plausibiliteitscheck.
        status.temperature_c = temperature / 10.0 if abs(temperature) > 100 else temperature
    charge = _num(data.get("battery_total_input_energy"))
    discharge = _num(data.get("battery_total_output_energy"))
    if charge is not None:
        status.energy_charge_kwh = charge * 0.1
    if discharge is not None:
        status.energy_discharge_kwh = discharge * 0.1
    status.raw["bat"] = data
    return status


def apply_mode(status: MarstekStatus, data: dict[str, Any]) -> MarstekStatus:
    mode = _text(data, "mode")
    if mode:
        status.mode = mode
    status.raw["mode"] = data
    return status


def apply_sys_info(status: MarstekStatus, data: dict[str, Any]) -> MarstekStatus:
    max_charge = _num(data.get("max_charge_power"))
    if max_charge is not None and max_charge > 0:
        status.max_charge_w = max_charge
    version = _num(data.get("power_version"))
    if version is not None and int(version) in POWER_VERSION_CODES:
        limit = POWER_VERSION_CODES[int(version)]
        status.max_charge_w = min(status.max_charge_w or limit, limit)
        status.max_discharge_w = min(status.max_discharge_w or limit, limit)
    status.raw["sys"] = data
    return status


def firmware_major(firmware: str) -> int | None:
    """Pak het hoofdversienummer uit strings als ``150`` of ``144.116.106``."""
    text = str(firmware or "").strip()
    if not text:
        return None
    head = text.split(".", 1)[0]
    digits = "".join(character for character in head if character.isdigit())
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None
