"""Home Assistant Bridge-plugin met automatische integratie-discovery.

De wizard vraagt alleen de HA-URL en een long-lived token. Daarna toont hij de
integraties/apparaten die Home Assistant kent (bijvoorbeeld **Weheat**) en mapt
de plugin de entiteiten van die integratie zelf op de warmtepompvelden. De
gebruiker hoeft geen entity-ID's over te typen.
"""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter
from ...adapters.ha_bridge import HABridgeAdapter
from ...config import HemsConfig
from ...core.domain import AssetConfig, AssetKind, AssetLimits, Capability
from ...core.timeutil import DEFAULT_TZ
from ..contract import (
    DeviceCategory,
    DevicePlugin,
    DiscoveredDevice,
    PluginManifest,
)
from .discovery import HADiscoveryError, candidate_urls, discover_device, list_devices, normalize_url
from .mapping import map_heat_pump

HEAT_PUMP_CAPABILITIES = (
    Capability.MEASURE_POWER,
    Capability.MEASURE_ENERGY,
    Capability.READ_TEMPERATURE,
)


class HABridgePlugin(DevicePlugin):
    """Leest Home Assistant-integraties en mapt hun entiteiten automatisch."""

    manifest = PluginManifest(
        id="ha_bridge",
        name="Home Assistant Bridge",
        vendor="Home Assistant",
        description=(
            "Leest integraties en entiteiten uit Home Assistant. Kies bijvoorbeeld "
            "Weheat en de warmtepompvelden worden automatisch herkend."
        ),
        kinds=(
            AssetKind.GRID_METER,
            AssetKind.PV_INVERTER,
            AssetKind.BATTERY,
            AssetKind.EV_CHARGER,
            AssetKind.HEAT_PUMP,
            AssetKind.SMART_PLUG,
        ),
        categories=(DeviceCategory.HEAT_PUMP,),
        capabilities=(
            Capability.MEASURE_POWER,
            Capability.MEASURE_ENERGY,
            Capability.READ_SOC,
            Capability.READ_TEMPERATURE,
        ),
        discovery=False,
        setup={
            "mode": "discover",
            "fields": [
                {
                    "key": "url",
                    "type": "text",
                    "label": "Home Assistant-URL",
                    "required": True,
                    "placeholder": "http://homeassistant.local:8123",
                    "help": "Zonder poort probeert de bridge 8123 en 80. Gebruik https://… voor een reverse proxy.",
                },
                {
                    "key": "token",
                    "type": "password",
                    "label": "Langlevend toegangstoken",
                    "required": True,
                    "help": "Profiel → Beveiliging → Langlevende toegangstokens → Token aanmaken.",
                },
            ],
            "action": {"id": "discover", "label": "Integraties ophalen"},
            "selection": {"source": "devices", "key": "device_id", "label": "Kies de integratie"},
        },
        option_schema={
            "url": {"type": "string", "required": True},
            "token": {"type": "string", "secret": True},
            "entities": {"type": "object", "description": "Automatisch gevulde entiteitsmapping"},
        },
    )

    def __init__(self, transport: Any = None) -> None:
        self.transport = transport

    async def preview(self, options: dict[str, Any]) -> dict[str, Any]:
        url = normalize_url(str(options.get("url") or ""))
        token = str(options.get("token") or "").strip()
        if not url or not token:
            return {"ok": False, "message": "Vul de Home Assistant-URL en het token in"}
        devices: list[dict[str, Any]] | None = None
        info: dict[str, Any] | None = None
        last_error: HADiscoveryError | None = None
        for candidate in candidate_urls(str(options.get("url") or "")):
            try:
                if not options.get("device_id"):
                    devices = await list_devices(candidate, token, transport=self.transport)
                else:
                    info = await discover_device(
                        candidate, token, str(options["device_id"]), transport=self.transport
                    )
            except HADiscoveryError as exc:
                last_error = exc
                continue
            url = candidate
            break
        else:
            return {
                "ok": False,
                "message": str(last_error or "Home Assistant niet bereikbaar"),
            }
        if devices is not None:
            if not devices:
                return {"ok": False, "message": "Home Assistant heeft geen integraties met apparaten"}
            return {
                "ok": True,
                "mode": "discover",
                "devices": devices,
                "message": "Kies de integratie of het apparaat",
            }
        assert info is not None

        mapping, unmapped = map_heat_pump(info["entities"])
        if len(mapping) < 3:
            return {
                "ok": False,
                "message": (
                    "Geen warmtepompvelden herkend in deze integratie. "
                    "Kies een Weheat-apparaat of controleer of de integratie is geladen."
                ),
                "entities": [entity["name"] for entity in info["entities"]][:20],
            }

        values = _summary_values(info["entities"], mapping)
        label = " ".join(part for part in (info["manufacturer"], info["model"]) if part).strip()
        return {
            "ok": True,
            "mode": "mapped",
            "device_id": info["selection"],
            "model": label or info["name"],
            "values": values,
            "mapped": len(mapping),
            "unmapped": [entity["name"] for entity in unmapped][:20],
            "message": (
                f"{info['name']} · {len(mapping)} velden herkend"
                + (f" · {len(unmapped)} overige entiteiten" if unmapped else "")
            ),
            "options": {
                "url": url,
                "device_id": info["selection"],
                "integration": info["platform"],
                "device_name": info["name"],
                "manufacturer": info["manufacturer"],
                "model": info["model"],
                "entities": mapping,
            },
        }

    def default_assets(self, device: DiscoveredDevice) -> list[AssetConfig]:
        metadata = dict(device.metadata or {})
        name = str(metadata.get("device_name") or "").strip() or "Home Assistant warmtepomp"
        return [
            AssetConfig(
                id="heat_pump",
                name=name,
                kind=AssetKind.HEAT_PUMP,
                adapter=device.plugin_id,
                capabilities=list(HEAT_PUMP_CAPABILITIES),
                limits=AssetLimits(phases=1),
                brand=str(metadata.get("manufacturer") or ""),
                model=str(metadata.get("model") or ""),
            )
        ]

    def configure_config(self, config: HemsConfig, options: dict[str, Any], adapter_id: str) -> None:
        if options.get("url"):
            options["url"] = normalize_url(str(options["url"]))
        adapter = next((item for item in config.adapters if item.id == adapter_id), None)
        if adapter is not None and adapter.options.get("url"):
            adapter.options["url"] = normalize_url(str(adapter.options["url"]))
        own = [
            asset
            for asset in config.assets
            if asset.adapter == adapter_id and asset.kind is AssetKind.HEAT_PUMP
        ]
        if own:
            config.heat_pump.asset_id = own[0].id

    def build_adapter(
        self,
        adapter_config: Any,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> Adapter:
        return HABridgeAdapter(adapter_config.id, adapter_config, assets, tz)


def _summary_values(entities: list[dict[str, Any]], mapping: dict[str, str]) -> dict[str, float]:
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


PLUGIN = HABridgePlugin()
