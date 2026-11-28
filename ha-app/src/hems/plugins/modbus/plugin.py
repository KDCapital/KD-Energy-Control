"""Ingebouwde plugin voor de Modbus Battery/Inverter-adapter."""

from __future__ import annotations

from ...adapters.modbus import ModbusAdapter
from ...core.domain import AssetKind, Capability
from ..contract import PluginManifest
from ..legacy import LegacyAdapterPlugin

PLUGIN = LegacyAdapterPlugin(
    PluginManifest(
        id="modbus",
        name="Modbus Battery/Inverter",
        vendor="Generic",
        description="Modbus TCP voor batterijen en PV-omvormers (SunSpec of generiek).",
        kinds=(AssetKind.BATTERY, AssetKind.PV_INVERTER,),
        capabilities=(Capability.MEASURE_POWER, Capability.MEASURE_ENERGY, Capability.READ_SOC, Capability.SET_POWER, Capability.CURTAIL,),
    ),
    ModbusAdapter,
)
