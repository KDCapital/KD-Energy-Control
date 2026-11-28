"""Ingebouwde plugin voor de Home Assistant Bridge-adapter."""

from __future__ import annotations

from ...adapters.ha_bridge import HABridgeAdapter
from ...core.domain import AssetKind, Capability
from ..contract import PluginManifest
from ..legacy import LegacyAdapterPlugin

PLUGIN = LegacyAdapterPlugin(
    PluginManifest(
        id="ha_bridge",
        name="Home Assistant Bridge",
        vendor="Home Assistant",
        description="REST-bridge naar bestaande Home Assistant-entiteiten.",
        kinds=(AssetKind.GRID_METER, AssetKind.PV_INVERTER, AssetKind.BATTERY, AssetKind.EV_CHARGER, AssetKind.HEAT_PUMP, AssetKind.SMART_PLUG,),
        capabilities=(Capability.MEASURE_POWER, Capability.MEASURE_ENERGY, Capability.READ_SOC, Capability.SET_POWER, Capability.SET_CURRENT, Capability.SET_ON_OFF, Capability.CURTAIL,),
    ),
    HABridgeAdapter,
)
