"""Automatische mapping van Home Assistant-entiteiten naar de warmtepompvelden.

De Weheat-integratie in Home Assistant gebruikt stabiele ``translation_key``-s
(``power_input``, ``cop``, ``water_outlet_temperature``, ...). Die zijn
onafhankelijk van de taal en van een door de gebruiker hernoemde entiteit. Daarom
matchen we eerst daarop en pas daarna op entity-ID of naam.

De sleutels aan de linkerkant zijn de opties die de HA-bridge-adapter leest
(``options.entities``), zodat de rest van de app hetzelfde vocabulaire houdt.
"""

from __future__ import annotations

from typing import Any

#: Weheat translation_key -> bronsleutel voor de adapter.
TRANSLATION_KEYS: dict[str, str] = {
    "hp_power_in": "power_input",
    "hp_power_out": "power_output",
    "hp_cop": "cop",
    "hp_water_in": "water_inlet_temperature",
    "hp_water_out": "water_outlet_temperature",
    "hp_water_house_in": "ch_inlet_temperature",
    "hp_air_in": "outside_temperature",
    "hp_air_out": "air_outlet_temperature",
    "hp_room": "thermostat_room_temperature",
    "hp_room_target": "thermostat_room_temperature_setpoint",
    "hp_thermostat_setpoint": "thermostat_water_setpoint",
    "hp_dhw_top": "dhw_top_temperature",
    "hp_dhw_bottom": "dhw_bottom_temperature",
    "hp_dhw_target": "dhw_target_temperature",
    "hp_rpm": "compressor_rpm",
    "hp_compressor": "compressor_percentage",
    "hp_ch_flow": "central_heating_flow_volume",
    "hp_dhw_flow": "dhw_flow_volume",
    "hp_state": "heat_pump_state",
    "hp_energy_electric": "electricity_used",
    "hp_energy_heat": "energy_output",
}

#: Terugval wanneer ``translation_key`` ontbreekt (oudere HA-versie of een
#: andere integratie met vergelijkbare namen). Volgorde is belangrijk.
NAME_KEYWORDS: dict[str, tuple[str, ...]] = {
    "hp_power_in": ("power_input", "input_power", "elektrisch_vermogen"),
    "hp_power_out": ("power_output", "output_power", "warmtevermogen"),
    "hp_cop": ("cop", "coefficient_of_performance"),
    "hp_water_in": ("water_inlet", "water_in", "retour"),
    "hp_water_out": ("water_outlet", "water_out", "aanvoer"),
    "hp_water_house_in": ("ch_inlet", "central_heating_inlet", "huis_in"),
    "hp_air_in": ("outside_temperature", "outside_temp", "buiten"),
    "hp_air_out": ("air_outlet", "air_out"),
    "hp_room": ("room_temperature", "kamer_temperatuur"),
    "hp_room_target": ("room_temperature_setpoint", "room_target", "kamer_setpoint"),
    "hp_thermostat_setpoint": ("thermostat_water_setpoint", "water_setpoint", "cv_setpoint"),
    "hp_dhw_top": ("dhw_top", "tapwater_boven"),
    "hp_dhw_bottom": ("dhw_bottom", "tapwater_onder"),
    "hp_dhw_target": ("dhw_target", "tapwater_setpoint"),
    "hp_rpm": ("compressor_rpm", "rpm"),
    "hp_compressor": ("compressor_percentage", "compressor_pct"),
    "hp_ch_flow": ("central_heating_flow", "ch_flow", "cv_flow"),
    "hp_dhw_flow": ("dhw_flow", "tapwater_flow"),
    "hp_state": ("heat_pump_state", "warmtepomp_status"),
    "hp_energy_electric": ("electricity_used", "elektriciteit_gebruikt"),
    "hp_energy_heat": ("energy_output", "warmte_geproduceerd"),
}

#: Sleutels die alleen op een exacte vertaalsleutel mogen matchen, omdat een
#: substring-match te veel lijkt op de per-modus totalen.
EXACT_ONLY = {"hp_energy_electric", "hp_energy_heat", "hp_cop"}


def _normalize(value: str) -> str:
    return value.strip().lower().replace("-", "_").replace(" ", "_")


def map_heat_pump(entities: list[dict[str, Any]]) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Map entiteiten op adaptersleutels; retourneer (mapping, niet-gemapt)."""
    mapping: dict[str, str] = {}
    used: set[str] = set()
    by_translation = {
        str(entity.get("translation_key")): entity
        for entity in entities
        if entity.get("translation_key")
    }

    for key, translation in TRANSLATION_KEYS.items():
        entity = by_translation.get(translation)
        if entity is not None and entity["entity_id"] not in used:
            mapping[key] = str(entity["entity_id"])
            used.add(str(entity["entity_id"]))

    for key, keywords in NAME_KEYWORDS.items():
        if key in mapping:
            continue
        for entity in entities:
            entity_id = str(entity["entity_id"])
            if entity_id in used:
                continue
            slug = _normalize(entity_id.split(".")[-1])
            haystack = f"{slug} {_normalize(str(entity.get('name') or ''))}"
            normalized = [_normalize(keyword) for keyword in keywords]
            if key in EXACT_ONLY:
                # Alleen een exacte slug of een suffix, zodat
                # "electricity_used_heating" niet als totaal wordt gezien.
                matched = any(slug == word or slug.endswith(f"_{word}") for word in normalized)
            else:
                matched = any(word in haystack for word in normalized)
            if matched:
                mapping[key] = entity_id
                used.add(entity_id)
                break

    unmapped = [entity for entity in entities if str(entity["entity_id"]) not in used]
    return mapping, unmapped


def summary_values(entities: list[dict[str, Any]], mapping: dict[str, str]) -> dict[str, float]:
    """Kleine numerieke samenvatting voor de preview in de wizard."""
    by_entity = {entity["entity_id"]: entity for entity in entities}

    def number(key: str) -> float | None:
        entity = by_entity.get(mapping.get(key, ""))
        if entity is None:
            return None
        try:
            return float(str(entity.get("state")))
        except (TypeError, ValueError):
            return None

    values: dict[str, float] = {}
    power_in = number("hp_power_in")
    power_out = number("hp_power_out")
    cop = number("hp_cop")
    if power_in is not None:
        values["Elektrisch vermogen (W)"] = round(power_in, 1)
    if power_out is not None:
        values["Warmtevermogen (W)"] = round(power_out, 1)
    if cop is not None:
        values["COP"] = round(cop, 2)
    water_out = number("hp_water_out")
    if water_out is not None:
        values["Aanvoer (°C)"] = round(water_out, 1)
    air_in = number("hp_air_in")
    if air_in is not None:
        values["Buiten (°C)"] = round(air_in, 1)
    return values


__all__ = ["EXACT_ONLY", "NAME_KEYWORDS", "TRANSLATION_KEYS", "map_heat_pump", "summary_values"]
