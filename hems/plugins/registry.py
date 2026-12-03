"""Plugin-registry: laadt ingebouwde plugins en bouwt adapters.

Er is bewust geen centrale ``type -> class``-map meer. Iedere plugin staat in
``hems/plugins/<id>/plugin.py`` en exporteert ``PLUGIN``. De pluginmap verwijderen
betekent dat het apparaattype niet meer beschikbaar is.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..adapters.base import Adapter
from ..config import HemsConfig
from ..core.domain import AssetConfig
from ..core.timeutil import DEFAULT_TZ
from .contract import DevicePlugin, PluginManifest

logger = logging.getLogger(__name__)


def builtin_plugin_modules() -> tuple[str, ...]:
    """Alle submappen van ``hems.plugins`` met een ``plugin.py``.

    Een plugin toevoegen of verwijderen is daardoor letterlijk een map toevoegen
    of verwijderen; er is geen centrale registratielijst meer.
    """
    root = Path(__file__).parent
    return tuple(
        sorted(
            info.name
            for info in pkgutil.iter_modules([str(root)])
            if info.ispkg and not info.name.startswith("_")
        )
    )


def resolve_timezone(name: str | None) -> ZoneInfo:
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("onbekende tijdzone %r; gebruik %s", name, DEFAULT_TZ)
    return DEFAULT_TZ


@lru_cache(maxsize=1)
def get_plugins() -> dict[str, DevicePlugin]:
    plugins: dict[str, DevicePlugin] = {}
    for module_name in builtin_plugin_modules():
        try:
            module = importlib.import_module(f"hems.plugins.{module_name}.plugin")
            plugin = module.PLUGIN
        except Exception:
            logger.exception("Plugin %s laden mislukt; overgeslagen", module_name)
            continue
        plugins[plugin.manifest.id] = plugin
    return plugins


def reset_plugin_cache() -> None:
    get_plugins.cache_clear()


def plugin_for(plugin_id: str) -> DevicePlugin | None:
    return get_plugins().get(plugin_id)


def plugin_manifests() -> list[PluginManifest]:
    return sorted((plugin.manifest for plugin in get_plugins().values()), key=lambda item: item.name)


def discoverable_plugins() -> list[DevicePlugin]:
    return [plugin for plugin in get_plugins().values() if plugin.manifest.discovery]


def assets_for(config: HemsConfig, adapter_id: str) -> list[AssetConfig]:
    return [asset for asset in config.assets if asset.adapter == adapter_id and asset.enabled]


def build_adapters(config: HemsConfig) -> dict[str, Adapter]:
    tz = resolve_timezone(config.site.timezone)
    adapters: dict[str, Adapter] = {}
    plugins = get_plugins()
    for adapter_config in config.adapters:
        if not adapter_config.enabled:
            continue
        plugin = plugins.get(adapter_config.type)
        if plugin is None:
            logger.warning("Onbekend plugintype %r voor adapter %s", adapter_config.type, adapter_config.id)
            continue
        try:
            adapters[adapter_config.id] = plugin.build_adapter(
                adapter_config,
                assets_for(config, adapter_config.id),
                tz,
            )
        except Exception:
            logger.exception("Adapter %s bouwen mislukt", adapter_config.id)
    return adapters


def build_adapter(
    adapter_config: object,
    assets: list[AssetConfig],
    tz: ZoneInfo = DEFAULT_TZ,
) -> Adapter | None:
    plugin = get_plugins().get(getattr(adapter_config, "type", ""))
    if plugin is None:
        return None
    return plugin.build_adapter(adapter_config, assets, tz)
