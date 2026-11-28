"""Netwerkdiscovery over alle plugins."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from ..core.timeutil import UTC
from .contract import DevicePlugin, DiscoveredDevice, PairingResult, PluginContext
from .registry import discoverable_plugins, plugin_for

logger = logging.getLogger(__name__)


class DiscoveryManager:
    def __init__(self) -> None:
        self.results: list[DiscoveredDevice] = []
        self.scanned_at: datetime | None = None
        self.last_error = ""
        self._lock = asyncio.Lock()

    async def scan(
        self,
        *,
        subnet: str | None = None,
        hosts: list[str] | None = None,
        timeout_s: float = 3.5,
    ) -> list[DiscoveredDevice]:
        async with self._lock:
            context = PluginContext(timeout_s=timeout_s, subnet=subnet, hosts=hosts or [])
            found: dict[tuple[str, str], DiscoveredDevice] = {}
            errors: list[str] = []
            for plugin in discoverable_plugins():
                try:
                    devices = await plugin.discover(context)
                except Exception as exc:
                    logger.exception("Discovery via %s mislukt", plugin.manifest.id)
                    errors.append(f"{plugin.manifest.name}: {exc}")
                    continue
                for device in devices:
                    found[(device.plugin_id, device.device_id)] = device
            self.results = list(found.values())
            self.scanned_at = datetime.now(UTC)
            self.last_error = "; ".join(errors)
            return self.results

    @staticmethod
    def plugin(plugin_id: str) -> DevicePlugin | None:
        return plugin_for(plugin_id)

    @staticmethod
    async def pair(
        plugin_id: str,
        host: str,
        port: int = 443,
        serial: str = "",
        product: str = "",
        tls_hostname: str = "",
        api_version: str = "2",
    ) -> PairingResult:
        plugin = plugin_for(plugin_id)
        if plugin is None:
            return PairingResult(status="error", message=f"Onbekende plugin {plugin_id!r}")
        return await plugin.pair(host, port, serial, product, tls_hostname, api_version)
