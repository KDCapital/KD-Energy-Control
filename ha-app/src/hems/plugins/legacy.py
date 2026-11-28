"""Compatibiliteitsplugin voor de bestaande adapters.

De implementaties blijven voorlopig in ``hems/adapters`` staan; deze dunne
plugin verplaatst de *registratie* naar de pluginlaag. Nieuwe apparaten horen
volledig in hun eigen pluginmap te leven.
"""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo

from ..adapters.base import Adapter
from ..core.domain import AssetConfig
from ..core.timeutil import DEFAULT_TZ
from .contract import DevicePlugin, PluginManifest


class LegacyAdapterPlugin(DevicePlugin):
    def __init__(self, manifest: PluginManifest, adapter_cls: type[Adapter]) -> None:
        self.manifest = manifest
        self.adapter_cls = adapter_cls

    def build_adapter(
        self,
        adapter_config: Any,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> Adapter:
        return self.adapter_cls(
            adapter_id=adapter_config.id,
            config=adapter_config,
            assets=assets,
            tz=tz,
        )
