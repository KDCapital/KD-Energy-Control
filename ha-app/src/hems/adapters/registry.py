"""Bouw alle geconfigureerde adapters in één keer.

``build_adapters`` is de enige plek waar ``AdapterConfig.type`` aan een klasse
wordt gekoppeld. De configuratie importeert de adapters niet (geen cyclus); de
runtime importeert alleen deze functie.
"""

from __future__ import annotations

import logging
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from hems.config import AdapterConfig, HemsConfig
from hems.core.domain import AssetConfig
from hems.core.timeutil import DEFAULT_TZ

from .base import Adapter
from .dsmr import DsmrP1Adapter
from .ha_bridge import HABridgeAdapter
from .modbus import ModbusAdapter
from .ocpp import OcppAdapter
from .sg_ready import SgReadyAdapter
from .simulator import SimulatorAdapter

logger = logging.getLogger(__name__)

ADAPTER_CLASSES: dict[str, type[Adapter]] = {
    "simulator": SimulatorAdapter,
    "dsmr_p1": DsmrP1Adapter,
    "ocpp": OcppAdapter,
    "modbus": ModbusAdapter,
    "ha_bridge": HABridgeAdapter,
    "sg_ready": SgReadyAdapter,
}


def resolve_timezone(name: str | None) -> ZoneInfo:
    """Geef de geconfigureerde zone, met Europe/Amsterdam als veilige terugval."""
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("onbekende tijdzone %r; gebruik %s", name, DEFAULT_TZ)
    return DEFAULT_TZ


def assets_for(config: HemsConfig, adapter_id: str) -> list[AssetConfig]:
    """Assets die naar *adapter_id* verwijzen en zelf zijn ingeschakeld."""
    return [
        asset
        for asset in config.assets
        if asset.adapter == adapter_id and asset.enabled
    ]


def build_adapters(config: HemsConfig) -> dict[str, Adapter]:
    """Maak per ingeschakelde :class:`AdapterConfig` precies één adapter.

    Uitgeschakelde adapters worden overgeslagen. Een onbekend type (kan alleen
    via handmatig samengestelde configuratie) wordt gelogd en overgeslagen.
    """
    tz = resolve_timezone(config.site.timezone)
    adapters: dict[str, Adapter] = {}
    for adapter_config in config.adapters:
        if not adapter_config.enabled:
            continue
        adapter_cls = ADAPTER_CLASSES.get(adapter_config.type)
        if adapter_cls is None:
            logger.warning("onbekend adaptertype %r voor %s", adapter_config.type, adapter_config.id)
            continue
        adapters[adapter_config.id] = adapter_cls(
            adapter_id=adapter_config.id,
            config=adapter_config,
            assets=assets_for(config, adapter_config.id),
            tz=tz,
        )
    return adapters


def build_adapter(
    adapter_config: AdapterConfig,
    assets: list[AssetConfig],
    tz: ZoneInfo = DEFAULT_TZ,
) -> Adapter | None:
    """Bouw één losse adapter (handig voor tests en gereedschap)."""
    adapter_cls = ADAPTER_CLASSES.get(adapter_config.type)
    if adapter_cls is None:
        return None
    return adapter_cls(
        adapter_id=adapter_config.id,
        config=adapter_config,
        assets=list(assets),
        tz=tz,
    )
