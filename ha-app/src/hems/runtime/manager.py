"""Beheer van alle adapters: starten, lezen, schrijven en veilig terugvallen."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime

from ..adapters.base import Adapter, AdapterSnapshot
from ..config import HemsConfig
from ..core.domain import (
    AssetKind,
    AssetState,
    Capability,
    CommandAction,
    CommandResult,
    ControlCommand,
    ControlSource,
    DeviceHealth,
    MeterReading,
)
from ..core.timeutil import UTC
from ..plugins.registry import build_adapters

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class AggregatedSnapshot:
    states: list[AssetState] = field(default_factory=list)
    meter: MeterReading | None = None
    warnings: list[str] = field(default_factory=list)
    health: dict[str, str] = field(default_factory=dict)


class AdapterManager:
    def __init__(self, config: HemsConfig) -> None:
        self.config = config
        self.adapters: dict[str, Adapter] = {}
        self.asset_adapter: dict[str, str] = {}
        self.safe_mode = False
        self.writes_enabled = True
        try:
            self.adapters = build_adapters(config)
        except Exception as exc:  # een configuratiefout mag de app niet stoppen
            logger.exception("Adapters bouwen mislukt: %s", exc)
        for asset in config.assets:
            if asset.adapter in self.adapters:
                self.asset_adapter[asset.id] = asset.adapter

    def set_safe_mode(self, enabled: bool) -> None:
        self.safe_mode = bool(enabled)
        self.writes_enabled = not self.safe_mode
        for adapter in self.adapters.values():
            adapter.safe_mode = self.safe_mode

    @property
    def enabled(self) -> bool:
        return bool(self.adapters)

    def adapter_for_asset(self, asset_id: str) -> Adapter | None:
        adapter_id = self.asset_adapter.get(asset_id)
        return self.adapters.get(adapter_id) if adapter_id else None

    async def start_all(self) -> list[str]:
        errors: list[str] = []
        if not self.adapters:
            return ["Geen adapters geconfigureerd."]
        for adapter in self.adapters.values():
            try:
                await asyncio.wait_for(adapter.start(), timeout=15.0)
            except Exception as exc:
                errors.append(f"Adapter {adapter.adapter_id} starten mislukt: {exc}")
                logger.exception("Adapter %s starten mislukt", adapter.adapter_id)
        return errors

    async def reload(self, config: HemsConfig) -> list[str]:
        """Vervang alle adapters live door de configuratie van *config*.

        Bouwt eerst de nieuwe set, stopt daarna de oude en start de nieuwe. Zo
        blijft een configuratiefout de bestaande koppelingen niet breken.
        """
        new_adapters = build_adapters(config)
        await self.stop_all()
        self.config = config
        self.adapters = new_adapters
        self.asset_adapter = {
            asset.id: asset.adapter
            for asset in config.assets
            if asset.adapter in new_adapters
        }
        if not new_adapters:
            return []
        return await self.start_all()

    def diagnostics(self) -> dict[str, dict[str, object]]:
        return {adapter_id: adapter.diagnostics() for adapter_id, adapter in self.adapters.items()}

    async def stop_all(self) -> None:
        for adapter in self.adapters.values():
            try:
                await asyncio.wait_for(adapter.stop(), timeout=10.0)
            except Exception:
                logger.warning("Adapter %s stoppen mislukt", adapter.adapter_id, exc_info=True)

    async def read_all(self, timeout_s: float = 5.0) -> AggregatedSnapshot:
        if not self.adapters:
            return AggregatedSnapshot(health={})
        # Echte adapters gaan vóór de simulator, zodat een per ongeluk nog
        # ingeschakelde demo-adapter nooit de meter of een asset overschrijft.
        ordered = sorted(self.adapters.items(), key=lambda item: item[1].type == "simulator")
        results = await asyncio.gather(
            *(asyncio.wait_for(adapter.read(), timeout=timeout_s) for _, adapter in ordered),
            return_exceptions=True,
        )
        aggregated = AggregatedSnapshot()
        meter_priority = -1
        for (adapter_id, adapter), result in zip(ordered, results, strict=True):
            aggregated.health[adapter_id] = adapter.health().value
            if isinstance(result, BaseException):
                aggregated.warnings.append(f"Lezen van {adapter_id} mislukt: {result}")
                continue
            snapshot: AdapterSnapshot = result
            aggregated.states.extend(snapshot.states)
            aggregated.warnings.extend(snapshot.warnings)
            if snapshot.meter is not None and adapter.meter_priority >= meter_priority:
                aggregated.meter = snapshot.meter
                meter_priority = adapter.meter_priority
        return aggregated

    async def apply(self, command: ControlCommand, timeout_s: float = 10.0) -> CommandResult:
        if not self.writes_enabled:
            return CommandResult(
                asset_id=command.asset_id,
                command_id=command.command_id or "safe-mode",
                ok=False,
                message="Veilige modus: schrijfacties zijn geblokkeerd",
            )
        adapter = self.adapter_for_asset(command.asset_id)
        if adapter is None:
            return CommandResult(
                asset_id=command.asset_id,
                command_id=command.command_id or "geen-adapter",
                ok=False,
                message=f"Geen adapter voor asset {command.asset_id!r}",
            )
        try:
            return await asyncio.wait_for(adapter.apply(command), timeout=timeout_s)
        except Exception as exc:
            logger.exception("Commando %s op %s mislukt", command.action, command.asset_id)
            return CommandResult(
                asset_id=command.asset_id,
                command_id=command.command_id or "fout",
                ok=False,
                message=str(exc),
            )

    async def safe_defaults(self, now: datetime | None = None) -> list[CommandResult]:
        """Zet alle schrijfbare assets in een veilige, passieve stand."""
        now = now or datetime.now(UTC)
        commands: list[ControlCommand] = []
        if self.config.ev.enabled:
            commands.append(
                ControlCommand(
                    asset_id=self.config.ev.asset_id,
                    action=CommandAction.SET_CURRENT,
                    value=0.0,
                    source=ControlSource.DEADMAN,
                    reason="Dead-man: veilig terugvalprofiel",
                    created_at=now,
                )
            )
        if self.config.battery.enabled:
            battery_ids = [
                asset.id
                for asset in self.config.assets
                if asset.kind is AssetKind.BATTERY and asset.enabled
            ]
            if self.config.battery.asset_ids:
                battery_ids = [
                    asset_id
                    for asset_id in self.config.battery.asset_ids
                    if asset_id in set(battery_ids)
                ] or battery_ids
            if not battery_ids:
                battery_ids = [self.config.battery.asset_id]
            for asset_id in battery_ids:
                commands.append(
                    ControlCommand(
                        asset_id=asset_id,
                        action=CommandAction.SET_POWER,
                        value=0.0,
                        source=ControlSource.DEADMAN,
                        reason="Dead-man: batterij passief",
                        created_at=now,
                    )
                )
        hp_asset = next(
            (asset for asset in self.config.assets if asset.id == self.config.heat_pump.asset_id),
            None,
        )
        hp_caps = set(hp_asset.capabilities) if hp_asset is not None else set()
        if self.config.heat_pump.enabled and (
            Capability.SG_READY in hp_caps or Capability.SET_ON_OFF in hp_caps
        ):
            commands.append(
                ControlCommand(
                    asset_id=self.config.heat_pump.asset_id,
                    action=CommandAction.SG_READY,
                    value=2.0,
                    source=ControlSource.DEADMAN,
                    reason="Dead-man: SG-Ready normaal",
                    created_at=now,
                )
            )
        return [await self.apply(command) for command in commands]

    def health_map(self) -> dict[str, str]:
        return {adapter_id: adapter.health().value for adapter_id, adapter in self.adapters.items()}

    def all_online(self) -> bool:
        return all(adapter.health() in (DeviceHealth.ONLINE, DeviceHealth.DEGRADED) for adapter in self.adapters.values())

    def warnings(self) -> list[str]:
        messages: list[str] = []
        for adapter in self.adapters.values():
            messages.extend(adapter.warnings)
        return messages[-20:]


def meter_from_grid_state(state: AssetState, phases: int = 3) -> MeterReading:
    """Bouw een meterstand als een adapter alleen een grid-AssetState levert."""
    net = state.power_w
    current = state.current_a or (abs(net) / (phases * 230.0) if phases else 0.0)
    extra = state.extra
    return MeterReading(
        ts=state.ts,
        power_import_w=max(0.0, net),
        power_export_w=max(0.0, -net),
        current_l1_a=float(extra.get("current_l1_a", current)),
        current_l2_a=float(extra.get("current_l2_a", current if phases > 1 else 0.0)),
        current_l3_a=float(extra.get("current_l3_a", current if phases > 2 else 0.0)),
        voltage_l1_v=float(extra.get("voltage_l1_v", 230.0)),
        voltage_l2_v=float(extra.get("voltage_l2_v", 230.0)),
        voltage_l3_v=float(extra.get("voltage_l3_v", 230.0)),
        import_energy_kwh=float(extra["import_energy_kwh"]) if "import_energy_kwh" in extra else None,
        export_energy_kwh=float(extra["export_energy_kwh"]) if "export_energy_kwh" in extra else None,
        gas_m3=float(extra["gas_m3"]) if "gas_m3" in extra else None,
        phases=phases,
        source=state.extra.get("source", "adapter"),
        extra=extra,
    )


def grid_state(states: list[AssetState]) -> AssetState | None:
    return next((state for state in states if state.kind is AssetKind.GRID_METER), None)
