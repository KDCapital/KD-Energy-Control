"""Ingebouwde plugin voor de Simulator-adapter."""

from __future__ import annotations

from ...adapters.simulator import SimulatorAdapter
from ...core.domain import AssetKind, Capability
from ..contract import PluginManifest
from ..legacy import LegacyAdapterPlugin

PLUGIN = LegacyAdapterPlugin(
    PluginManifest(
        id="simulator",
        name="Simulator",
        vendor="KD Energy Control",
        description="Virtuele woning voor demo en tests.",
        kinds=(AssetKind.GRID_METER, AssetKind.PV_INVERTER, AssetKind.BATTERY, AssetKind.EV_CHARGER, AssetKind.HEAT_PUMP,),
        capabilities=(Capability.MEASURE_POWER, Capability.MEASURE_ENERGY, Capability.MEASURE_PHASES, Capability.READ_SOC, Capability.SET_POWER, Capability.SET_CURRENT, Capability.SET_ON_OFF, Capability.SET_CHARGING_PROFILE, Capability.CURTAIL, Capability.SG_READY,),
    ),
    SimulatorAdapter,
)
