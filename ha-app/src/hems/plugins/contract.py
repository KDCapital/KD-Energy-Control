"""Contract voor externe en ingebouwde device-plugins.

Een plugin is de enige plek die weet hoe een apparaat wordt gevonden, gelezen en
(eventueel) bestuurd. De kern kent alleen dit contract en de canonieke
``Adapter``/``AssetConfig``-modellen. Een plugin verwijderen of uitschakelen
verwijdert daarmee alle ondersteuning voor dat apparaat, zonder dat de optimizer,
het grootboek of de veiligheidslaag hoeft te veranderen.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..adapters.base import Adapter
from ..core.domain import AssetConfig, AssetKind, Capability
from ..core.timeutil import DEFAULT_TZ, UTC


class DeviceCategory(StrEnum):
    GRID_METER = "grid_meter"
    PV_INVERTER = "pv_inverter"
    HYBRID_INVERTER = "hybrid_inverter"
    BATTERY = "battery"
    EV_CHARGER = "ev_charger"
    HEAT_PUMP = "heat_pump"
    SMART_PLUG = "smart_plug"


class PluginManifest(BaseModel):
    """Beschrijving die de UI en de plugin-registry nodig hebben."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    vendor: str = "KD Energy Control"
    version: str = "1.0.0"
    description: str = ""
    kinds: tuple[AssetKind, ...] = ()
    categories: tuple[DeviceCategory, ...] = ()
    models: list[dict[str, Any]] = Field(default_factory=list)
    transports: list[dict[str, Any]] = Field(default_factory=list)
    capabilities: tuple[Capability, ...] = ()
    discovery: bool = False
    #: ``cloud`` betekent: geen lokaal IP. De setupwizard vraagt dan
    #: accountgegevens in plaats van host/poort en de API staat een lege host toe.
    connection: Literal["local", "cloud"] = "local"
    #: Generieke beschrijving van de setupwizard (velden, actie, keuze).
    #: Zie ``docs/PLUGINS.md``; leeg betekent: gebruik het bestaande pad.
    setup: dict[str, Any] = Field(default_factory=dict)
    #: Weergavehint voor de UI, bijvoorbeeld ``{"panel": "heat_pump"}``.
    display: dict[str, Any] = Field(default_factory=dict)
    docs_url: str = ""
    option_schema: dict[str, Any] = Field(default_factory=dict)
    built_in: bool = True


class DiscoveredDevice(BaseModel):
    """Eén apparaat dat een plugin op het netwerk heeft gevonden."""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str
    device_id: str
    host: str
    port: int = 443
    name: str = ""
    product: str = ""
    serial: str = ""
    api_version: str = ""
    auth_required: bool = True
    verified: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    discovered_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("discovered_at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @property
    def display_name(self) -> str:
        return self.name or self.product or self.serial or self.host


class PairingResult(BaseModel):
    """Resultaat van een koppelpoging (HomeWizard v2: knop + token)."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["paired", "button_required", "error"]
    message: str = ""
    token: str = ""
    device: DiscoveredDevice | None = None
    hostname: str = ""


class PluginContext(BaseModel):
    """Invoer voor een discovery-run."""

    model_config = ConfigDict(extra="forbid")

    timeout_s: float = 3.5
    subnet: str | None = None
    hosts: list[str] = Field(default_factory=list)


class DevicePlugin(ABC):
    """Basis voor iedere device-plugin."""

    manifest: PluginManifest

    async def discover(self, context: PluginContext) -> list[DiscoveredDevice]:
        """Zoek apparaten. Standaard: deze plugin doet niet aan discovery."""
        return []

    async def preview(self, options: dict[str, Any]) -> dict[str, Any]:
        """Lees een apparaat eenmalig uit voor de setup-wizard."""
        return {"ok": False, "message": "Deze plugin ondersteunt geen preview"}

    async def pair(
        self,
        host: str,
        port: int,
        serial: str = "",
        product: str = "",
        tls_hostname: str = "",
        api_version: str = "2",
    ) -> PairingResult:
        """Koppel een apparaat (token/credentials). Standaard niet ondersteund."""
        return PairingResult(status="error", message="Deze plugin ondersteunt geen koppeling")

    @abstractmethod
    def build_adapter(
        self,
        adapter_config: Any,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> Adapter:
        """Maak de daadwerkelijke adapter voor deze configuratie."""

    async def auth_start(self, options: dict[str, Any]) -> dict[str, Any]:
        """Start een accountlogin (OAuth/apparaatcode) voor cloudplugins.

        De standaard ondersteunt geen login; een plugin die het wel kan,
        retourneert een ``authorize_url`` of een apparaatcode plus ``state``.
        """
        return {"ok": False, "message": "Deze plugin ondersteunt geen accountlogin"}

    async def auth_complete(
        self, options: dict[str, Any], state: str, redirect_url: str = ""
    ) -> dict[str, Any]:
        """Rond een autorisatiecode af (geplakte terugkeer-URL of code)."""
        return {"ok": False, "message": "Deze plugin ondersteunt geen accountlogin"}

    async def auth_check(self, options: dict[str, Any]) -> dict[str, Any]:
        """Controleer de client/credentials zonder dat er iemand inlogt."""
        return {"ok": False, "message": "Deze plugin ondersteunt geen clientcontrole"}

    async def auth_poll(self, options: dict[str, Any], state: str) -> dict[str, Any]:
        """Controleer of een apparaatlogin inmiddels is goedgekeurd."""
        return {"ok": False, "message": "Deze plugin ondersteunt geen accountlogin"}

    def default_assets(self, device: DiscoveredDevice) -> list[AssetConfig]:
        """Standaard assets voor een gevonden apparaat (leeg = geen voorstel)."""
        return []

    def configure_config(
        self,
        config: Any,
        options: dict[str, Any],
        adapter_id: str,
    ) -> None:
        """Werk configuratie en assets bij na de setupwizard.

        Plugins die specifieke setupvelden hebben (batterijspecs, CT-rol,
        capabilities) overschrijven dit. De standaard doet niets, zodat
        bestaande plugins ongewijzigd blijven.
        """
        return None

    def options_for(self, device: DiscoveredDevice) -> dict[str, Any]:
        """Adapter-opties die uit een discovery-resultaat volgen."""
        return {"host": device.host, "port": device.port}
