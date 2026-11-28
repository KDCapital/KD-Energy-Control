"""Ingebouwde plugin voor de OCPP 1.6J Charger-adapter."""

from __future__ import annotations

from ...adapters.ocpp import OcppAdapter
from ...core.domain import AssetKind, Capability
from ..contract import PluginManifest
from ..legacy import LegacyAdapterPlugin

PLUGIN = LegacyAdapterPlugin(
    PluginManifest(
        id="ocpp",
        name="OCPP 1.6J Charger",
        vendor="Generic",
        description="OCPP 1.6J Central System voor EV-laadpalen.",
        kinds=(AssetKind.EV_CHARGER,),
        capabilities=(Capability.MEASURE_POWER, Capability.MEASURE_ENERGY, Capability.SET_CURRENT, Capability.SET_CHARGING_PROFILE, Capability.SET_ON_OFF, Capability.RFID, Capability.MID_METER,),
    ),
    OcppAdapter,
)
