"""Ingebouwde plugin voor de DSMR P1 Meter-adapter."""

from __future__ import annotations

from ...adapters.dsmr import DsmrP1Adapter
from ...core.domain import AssetKind, Capability
from ..contract import PluginManifest
from ..legacy import LegacyAdapterPlugin

PLUGIN = LegacyAdapterPlugin(
    PluginManifest(
        id="dsmr_p1",
        name="DSMR P1 Meter",
        vendor="Generic",
        description="Nederlandse DSMR 5.0 P1-poort via TCP of USB-serieel.",
        kinds=(AssetKind.GRID_METER,),
        capabilities=(Capability.MEASURE_POWER, Capability.MEASURE_ENERGY, Capability.MEASURE_PHASES,),
    ),
    DsmrP1Adapter,
)
