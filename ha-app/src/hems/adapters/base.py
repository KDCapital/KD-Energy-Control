"""Gedeelde adapter-interface voor alle hardware-koppelingen.

Een adapter is de enige laag die met de buitenwereld praat. De rest van de
applicatie ziet uitsluitend :class:`AdapterSnapshot`, :class:`AdapterEvent` en
:class:`CommandResult`. Twee harde afspraken:

* ``read()`` en ``apply()`` gooien **nooit** een exception. Bij een fout komt er
  een lege snapshot met een warning respectievelijk een ``CommandResult`` met
  ``ok=False`` terug. Zo kan één kapotte kabel nooit de MPC-cyclus stoppen.
* Adapters hebben geen import van ``hems.runtime`` of ``hems.api``; de
  configuratie (``hems.config``) mag wél, want die laag is puur declaratief.

Tijdstempels zijn altijd timezone-aware UTC. Vermogensconventie volgt
``hems.core.domain``: positief vermogen = verbruik/inkoop, negatief = opwek of
levering. Voor de batterij geldt positief = laden.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from hems.config import AdapterConfig
from hems.core.domain import (
    AssetConfig,
    AssetKind,
    AssetState,
    Capability,
    CommandResult,
    ControlCommand,
    DeviceHealth,
    MeterReading,
)
from hems.core.timeutil import DEFAULT_TZ, UTC

logger = logging.getLogger(__name__)

MAX_EVENTS = 2000
MAX_WARNINGS = 100


class AdapterEvent(BaseModel):
    """Eén gebeurtenis die de adapter aan de rest van de app afgeeft.

    ``kind`` is een vrije string; de runtime en het grootboek begrijpen in ieder
    geval ``ev_session_started``, ``ev_session_stopped``, ``ev_meter`` en
    ``state``. ``data`` bevat de ruwe details (kWh, watts, tag, ...).
    """

    model_config = ConfigDict(extra="forbid")

    kind: str
    asset_id: str
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    data: dict[str, Any] = Field(default_factory=dict)


class AdapterSnapshot(BaseModel):
    """Momentopname van alle assets die deze adapter beheert."""

    model_config = ConfigDict(extra="forbid")

    states: list[AssetState] = Field(default_factory=list)
    meter: MeterReading | None = None
    warnings: list[str] = Field(default_factory=list)


class Adapter(ABC):
    """Abstracte basisklasse voor alle hardware-adapters.

    Subklassen implementeren :meth:`start`, :meth:`stop` en :meth:`read`.
    :meth:`apply` heeft een veilige standaardimplementatie die een nette
    afwijzing teruggeeft; alleen een adapter die echt kan schrijven overschrijft
    hem.
    """

    #: Naam die in de configuratie als ``AdapterConfig.type`` gebruikt wordt.
    type: ClassVar[str] = "base"
    #: Hogere waarde wint als meerdere adapters een netmeter leveren.
    meter_priority: ClassVar[int] = 0

    def __init__(
        self,
        adapter_id: str,
        config: AdapterConfig,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> None:
        self.adapter_id = adapter_id
        self.config = config
        self.safe_mode = False
        self.assets: list[AssetConfig] = list(assets)
        self.tz = tz
        self.options: dict[str, Any] = dict(config.options or {})

        self._health: DeviceHealth = DeviceHealth.UNKNOWN
        self._health_message = "nog niet gestart"
        self._started = False
        self._events: deque[AdapterEvent] = deque(maxlen=MAX_EVENTS)
        self._warnings: deque[str] = deque(maxlen=MAX_WARNINGS)
        self._event_sink: Callable[[AdapterEvent], None] | None = None
        self.log = logging.getLogger(f"hems.adapters.{adapter_id}")

    # ------------------------------------------------------------------
    # Levenscyclus
    # ------------------------------------------------------------------
    @abstractmethod
    async def start(self) -> None:
        """Start achtergrondwerk (verbinding, poll-lus). Mag niet blokkeren."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop alle achtergrondtaken en sluit verbindingen netjes."""

    @abstractmethod
    async def read(self) -> AdapterSnapshot:
        """Lees de huidige toestand. Gooit nooit een exception."""

    async def apply(self, command: ControlCommand) -> CommandResult:
        """Voer een commando uit. Standaard: niet ondersteund, geen exception."""
        return self._result(
            command,
            ok=False,
            applied=False,
            message=f"adapter {self.adapter_id!r} ondersteunt geen schrijfcommando's",
        )

    async def read_register_block(self, address: int, count: int) -> list[int]:
        """Lees een registerblok voor diagnostiek; niet elke adapter heeft dit."""
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Toestand, gezondheid en events
    # ------------------------------------------------------------------
    def health(self) -> DeviceHealth:
        """Actuele gezondheid van de adapter (of de laatste bekende)."""
        return self._health

    @property
    def health_message(self) -> str:
        """Korte toelichting bij :meth:`health` (Nederlands, voor de UI)."""
        return self._health_message

    @property
    def started(self) -> bool:
        return self._started

    def set_event_sink(self, sink: Callable[[AdapterEvent], None] | None) -> None:
        """Optionele callback die elke :class:`AdapterEvent` direct ontvangt."""
        self._event_sink = sink

    def drain_events(self) -> list[AdapterEvent]:
        """Geef alle nog niet opgehaalde events en leeg de buffer."""
        events = list(self._events)
        self._events.clear()
        return events

    def capabilities(self, asset_id: str) -> set[Capability]:
        """Capabilities die in de configuratie voor dit asset staan."""
        asset = self.asset(asset_id)
        return set(asset.capabilities) if asset is not None else set()

    def asset(self, asset_id: str) -> AssetConfig | None:
        return next((asset for asset in self.assets if asset.id == asset_id), None)

    def assets_of_kind(self, kind: AssetKind) -> list[AssetConfig]:
        return [asset for asset in self.assets if asset.kind is kind]

    def first_asset_of_kind(self, kind: AssetKind) -> AssetConfig | None:
        return next((asset for asset in self.assets if asset.kind is kind), None)

    # ------------------------------------------------------------------
    # Hulpfuncties voor subklassen
    # ------------------------------------------------------------------
    def _set_health(self, health: DeviceHealth, message: str = "") -> None:
        self._health = health
        if message:
            self._health_message = message

    def _warning(self, message: str) -> str:
        """Onthoud een warning (o.a. voor de snapshot) en log hem."""
        if not self._warnings or self._warnings[-1] != message:
            self._warnings.append(message)
            self.log.warning(message)
        return message

    @property
    def warnings(self) -> list[str]:
        return list(self._warnings)

    def diagnostics(self) -> dict[str, Any]:
        """Veilige technische momentopname voor de UI.

        Plugins mogen dit uitbreiden met ruwe meetwaarden. Geheimen en tokens
        worden nooit via dit kanaal getoond.
        """
        return {
            "adapter_id": self.adapter_id,
            "type": self.type,
            "health": self.health().value,
            "health_message": self.health_message,
            "started": self.started,
            "warnings": self.warnings[-10:],
            "options": redact_value(self.options),
        }

    def _emit(
        self,
        kind: str,
        asset_id: str,
        data: dict[str, Any] | None = None,
        ts: datetime | None = None,
    ) -> AdapterEvent:
        event = AdapterEvent(
            kind=kind,
            asset_id=asset_id,
            ts=ts or datetime.now(UTC),
            data=dict(data or {}),
        )
        self._events.append(event)
        if self._event_sink is not None:
            try:
                self._event_sink(event)
            except Exception:  # een kapotte sink mag de adapter niet raken
                self.log.exception("event-sink faalde voor %s", kind)
        return event

    def _state(
        self,
        asset: AssetConfig,
        *,
        power_w: float = 0.0,
        soc_pct: float | None = None,
        energy_kwh: float | None = None,
        temperature_c: float | None = None,
        current_a: float | None = None,
        phases: int | None = None,
        phase: int | None = None,
        online: bool | None = None,
        detail: str = "",
        extra: dict[str, Any] | None = None,
        ts: datetime | None = None,
        health: DeviceHealth | None = None,
    ) -> AssetState:
        """Bouw een :class:`AssetState` met de adaptergezondheid als default."""
        return AssetState(
            asset_id=asset.id,
            kind=asset.kind,
            ts=ts or datetime.now(UTC),
            online=self._health is DeviceHealth.ONLINE if online is None else online,
            power_w=power_w,
            soc_pct=soc_pct,
            energy_kwh=energy_kwh,
            temperature_c=temperature_c,
            current_a=current_a,
            phases=phases,
            phase=phase,
            health=health or self._health,
            detail=detail,
            extra=dict(extra or {}),
        )

    def _result(
        self,
        command: ControlCommand,
        *,
        ok: bool,
        applied: bool,
        message: str = "",
    ) -> CommandResult:
        return CommandResult(
            asset_id=command.asset_id,
            command_id=command.command_id or f"{self.adapter_id}-{command.action.value}",
            ok=ok,
            applied=applied,
            message=message,
        )

    def _failure(self, command: ControlCommand, message: str) -> CommandResult:
        self._warning(message)
        return self._result(command, ok=False, applied=False, message=message)

    def _snapshot(
        self,
        states: Iterable[AssetState] | None = None,
        meter: MeterReading | None = None,
        warnings: Iterable[str] | None = None,
    ) -> AdapterSnapshot:
        merged = list(warnings or [])
        for warning in self._warnings:
            if warning not in merged:
                merged.append(warning)
        return AdapterSnapshot(states=list(states or []), meter=meter, warnings=merged)

    @staticmethod
    def _option_bool(options: dict[str, Any], key: str, default: bool = False) -> bool:
        value = options.get(key, default)
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "ja", "on", "aan"}
        return bool(value)

    @staticmethod
    def _option_float(options: dict[str, Any], key: str, default: float) -> float:
        try:
            return float(options.get(key, default))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _option_int(options: dict[str, Any], key: str, default: int) -> int:
        try:
            return int(options.get(key, default))
        except (TypeError, ValueError):
            return default


def redact_value(value: Any) -> Any:
    """Verwijder tokens en wachtwoorden uit diagnostiek."""
    secret_keys = {"token", "password", "api_key", "apikey", "secret", "access_token"}
    if isinstance(value, dict):
        return {
            str(key): "***" if str(key).lower() in secret_keys else redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    return value
