"""HomeWizard P1 Meter plugin (API v2, HTTPS + token)."""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter
from ...core.domain import AssetConfig, AssetKind, AssetLimits, Capability
from ...core.timeutil import DEFAULT_TZ
from ..contract import (
    DeviceCategory,
    DevicePlugin,
    DiscoveredDevice,
    PairingResult,
    PluginContext,
    PluginManifest,
)
from .adapter import HomeWizardP1Adapter
from .discovery import HomeWizardDiscovery


class HomeWizardP1Plugin(DevicePlugin):
    manifest = PluginManifest(
        id="homewizard_p1",
        name="HomeWizard P1 Meter",
        vendor="HomeWizard",
        version="1.0.0",
        description="Wi-Fi P1-meter via de lokale HomeWizard API v1 (HTTP) of v2 (HTTPS + token).",
        kinds=(AssetKind.GRID_METER,),
        categories=(DeviceCategory.GRID_METER,),
        models=[{"id": "homewizard-p1", "name": "HomeWizard P1 Meter", "model": "HWE-P1"}],
        transports=[
            {"id": "v1", "label": "API v1 (lokaal, geen token)", "default_port": 80},
            {"id": "v2", "label": "API v2 (HTTPS + token)", "default_port": 443},
        ],
        capabilities=(Capability.MEASURE_POWER, Capability.MEASURE_ENERGY, Capability.MEASURE_PHASES),
        discovery=True,
        docs_url="https://api-documentation.homewizard.com/docs/v2/measurement/",
        option_schema={
            "host": {"type": "string", "required": True, "description": "IP-adres van de P1-meter"},
            "port": {"type": "integer", "default": 443, "description": "HTTPS-poort"},
            "serial": {"type": "string", "description": "Serienummer uit mDNS of pairing"},
            "token": {"type": "string", "secret": True, "required": True},
            "poll_interval_s": {"type": "number", "default": 1.0, "minimum": 0.5},
            "verify_tls": {"type": "boolean", "default": True},
        },
    )

    def __init__(self) -> None:
        self.discovery = HomeWizardDiscovery()

    async def discover(self, context: PluginContext) -> list[DiscoveredDevice]:
        return await self.discovery.discover(context)

    async def pair(
        self,
        host: str,
        port: int,
        serial: str = "",
        product: str = "",
        tls_hostname: str = "",
        api_version: str = "2",
    ) -> PairingResult:
        return await self.discovery.pair(host, port, serial, product, tls_hostname, api_version)

    def build_adapter(
        self,
        adapter_config: Any,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> Adapter:
        return HomeWizardP1Adapter(adapter_config, assets, tz)

    def default_assets(self, device: DiscoveredDevice) -> list[AssetConfig]:
        return [
            AssetConfig(
                id="grid",
                name=device.display_name or "HomeWizard P1",
                kind=AssetKind.GRID_METER,
                adapter="homewizard_p1",
                capabilities=[
                    Capability.MEASURE_POWER,
                    Capability.MEASURE_ENERGY,
                    Capability.MEASURE_PHASES,
                ],
                limits=AssetLimits(phases=int(device.metadata.get("phases", 3) or 3), max_current_a=25.0),
                brand="HomeWizard",
                model=device.product or "P1 Meter",
            )
        ]

    def options_for(self, device: DiscoveredDevice) -> dict[str, Any]:
        return {
            "host": device.host,
            "port": device.port,
            "serial": device.serial,
            "product_type": "p1dongle",
            "tls_hostname": f"appliance/p1dongle/{device.serial}" if device.serial else "",
            "verify_tls": True,
            "poll_interval_s": 1.0,
        }


PLUGIN = HomeWizardP1Plugin()
