"""Ingebouwde plugin voor de SG-Ready Heat Pump-adapter."""

from __future__ import annotations

from ...adapters.sg_ready import SgReadyAdapter
from ...core.domain import AssetKind, Capability
from ..contract import PluginManifest
from ..legacy import LegacyAdapterPlugin

PLUGIN = LegacyAdapterPlugin(
    PluginManifest(
        id="sg_ready",
        name="SG-Ready Heat Pump",
        vendor="Generic",
        description="SG-Ready-koppeling via twee relais (4 standen).",
        kinds=(AssetKind.HEAT_PUMP,),
        capabilities=(Capability.SET_ON_OFF, Capability.SG_READY, Capability.READ_TEMPERATURE,),
    ),
    SgReadyAdapter,
)
