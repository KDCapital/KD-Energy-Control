"""Weheat warmtepomp via de officiële Home Assistant-integratie.

Weheat geeft geen selfservice-API-clients uit; de officiële route is de
Home Assistant-integratie. Deze plugin is de merknaam in de wizard: de
gebruiker vult de HA-URL en een token in en ziet daarna **alleen** de
Weheat-apparaten. De entiteiten worden automatisch gemapt (translation_key,
daarna entity-ID/naam) en als alleen-lezen warmtepomp toegevoegd.
"""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter
from ...adapters.ha_bridge import HABridgeAdapter
from ...config import HemsConfig
from ...core.domain import AssetConfig, AssetKind, AssetLimits, Capability
from ...core.timeutil import DEFAULT_TZ
from ..contract import DeviceCategory, DevicePlugin, DiscoveredDevice, PluginManifest
from ..ha_bridge.discovery import (
    HADiscoveryError,
    candidate_urls,
    discover_device,
    list_devices,
    normalize_url,
)
from ..ha_bridge.mapping import map_heat_pump, summary_values

HEAT_PUMP_CAPABILITIES = (
    Capability.MEASURE_POWER,
    Capability.MEASURE_ENERGY,
    Capability.READ_TEMPERATURE,
)

WEHEAT_PLATFORM = "weheat"


class WeheatPlugin(DevicePlugin):
    """Weheat via Home Assistant, alleen lezen."""

    manifest = PluginManifest(
        id="weheat",
        name="Weheat",
        vendor="Weheat (via Home Assistant)",
        version="1.0.0",
        description=(
            "Weheat Blackbird, Sparrow en Flint via de officiële Home Assistant-integratie. "
            "Alleen lezen: vermogen, COP, temperaturen en energie."
        ),
        kinds=(AssetKind.HEAT_PUMP,),
        categories=(DeviceCategory.HEAT_PUMP,),
        capabilities=HEAT_PUMP_CAPABILITIES,
        discovery=False,
        setup={
            "mode": "discover",
            "skip_model": True,
            "fields": [
                {
                    "key": "url",
                    "type": "text",
                    "label": "Home Assistant-URL",
                    "required": True,
                    "placeholder": "http://homeassistant.local:8123",
                    "help": "Zonder poort probeert de app 8123 en 80. Gebruik https://… voor een reverse proxy.",
                },
                {
                    "key": "token",
                    "type": "password",
                    "label": "Langlevend toegangstoken",
                    "required": True,
                    "help": "Profiel → Beveiliging → Langlevende toegangstokens → Token aanmaken.",
                },
            ],
            "action": {"id": "discover", "label": "Weheat-apparaten ophalen"},
            "selection": {"source": "devices", "key": "device_id", "label": "Kies je warmtepomp"},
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
        raw_url = str(options.get("url") or "")
        url = normalize_url(raw_url)
        token = str(options.get("token") or "").strip()
        if not url or not token:
            return {"ok": False, "message": "Vul de Home Assistant-URL en het token in"}

        selection = str(options.get("device_id") or "")
        devices: list[dict[str, Any]] | None = None
        info: dict[str, Any] | None = None
        last_error: HADiscoveryError | None = None
        for candidate in candidate_urls(raw_url):
            try:
                if not selection:
                    devices = await list_devices(
                        candidate,
                        token,
                        platform=WEHEAT_PLATFORM,
                        transport=self.transport,
                    )
                else:
                    info = await discover_device(
                        candidate, token, selection, transport=self.transport
                    )
                    if info.get("platform") != WEHEAT_PLATFORM:
                        raise HADiscoveryError("Dit apparaat hoort niet bij de Weheat-integratie")
            except HADiscoveryError as exc:
                last_error = exc
                continue
            url = candidate
            break
        else:
            return {"ok": False, "message": str(last_error or "Home Assistant niet bereikbaar")}

        if devices is not None:
            if not devices:
                return {
                    "ok": False,
                    "message": (
                        "Geen Weheat-apparaten gevonden in Home Assistant. "
                        "Voeg eerst de Weheat-integratie toe en controleer of die entiteiten heeft."
                    ),
                }
            return {
                "ok": True,
                "mode": "discover",
                "devices": devices,
                "message": "Kies je warmtepomp",
            }

        assert info is not None
        mapping, unmapped = map_heat_pump(info["entities"])
        if len(mapping) < 3:
            return {
                "ok": False,
                "message": (
                    "Geen warmtepompvelden herkend. Controleer of de Weheat-integratie "
                    "in Home Assistant entiteiten levert."
                ),
                "entities": [entity["name"] for entity in info["entities"]][:20],
            }

        label = " ".join(part for part in (info["manufacturer"], info["model"]) if part).strip()
        return {
            "ok": True,
            "mode": "mapped",
            "device_id": info["selection"],
            "model": label or info["name"],
            "values": summary_values(info["entities"], mapping),
            "mapped": len(mapping),
            "unmapped": [entity["name"] for entity in unmapped][:20],
            "message": (
                f"{info['name']} · {len(mapping)} velden herkend"
                + (f" · {len(unmapped)} overige entiteiten" if unmapped else "")
            ),
            "options": {
                "url": url,
                "device_id": info["selection"],
                "integration": WEHEAT_PLATFORM,
                "device_name": info["name"],
                "manufacturer": info["manufacturer"],
                "model": info["model"],
                "entities": mapping,
            },
        }

    def default_assets(self, device: DiscoveredDevice) -> list[AssetConfig]:
        metadata = dict(device.metadata or {})
        name = str(metadata.get("device_name") or "").strip() or "Weheat warmtepomp"
        return [
            AssetConfig(
                id="heat_pump",
                name=name,
                kind=AssetKind.HEAT_PUMP,
                adapter=device.plugin_id,
                capabilities=list(HEAT_PUMP_CAPABILITIES),
                limits=AssetLimits(phases=1),
                brand=str(metadata.get("manufacturer") or "Weheat"),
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


PLUGIN = WeheatPlugin()
