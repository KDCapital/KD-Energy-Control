"""Meerdere batterijen als één logische batterij.

De optimizer kent één batterij. Fysiek kunnen er meerdere units hangen,
bijvoorbeeld drie Marstek Venus E 3.0's op drie fasen. Deze module:

* bepaalt welke assets samen de batterijgroep vormen;
* aggregeert hun toestand naar één :class:`BatteryState` voor de planner;
* verdeelt een geaggregeerd setpoint over de units, rekening houdend met
  SOC-ruimte, vermogensgrenzen en de fase waarop een unit is aangesloten;
* stuurt de resulterende commando's naar de adapters.

De veiligheidslaag werkt bewust **niet** met deze verdeler: die grijpt per
unit en per fase in, zodat een overbelaste fase nooit een unit op een andere
fase raakt.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..config import HemsConfig
from ..core.domain import (
    AssetConfig,
    AssetKind,
    AssetState,
    BatteryState,
    Capability,
    CommandAction,
    CommandResult,
    ControlCommand,
    ControlSource,
)
from ..core.limits import effective_grid_limit_a
from ..core.timeutil import UTC

MIN_ALLOCATION_W = 5.0


@dataclass(frozen=True)
class BatteryUnit:
    """Eén fysieke batterij binnen de groep."""

    asset: AssetConfig
    state: AssetState | None

    @property
    def phase(self) -> int | None:
        if self.asset.phase is not None:
            return self.asset.phase
        if self.state is not None and self.state.phase is not None:
            return self.state.phase
        return None

    @property
    def online(self) -> bool:
        return bool(self.state is not None and self.state.online)

    @property
    def soc_pct(self) -> float:
        if self.state is not None and self.state.soc_pct is not None:
            return max(0.0, min(100.0, float(self.state.soc_pct)))
        return 50.0

    @property
    def capacity_kwh(self) -> float:
        value = float(self.asset.limits.capacity_kwh or 0.0)
        if value <= 0.0 and self.state is not None:
            value = float(self.state.extra.get("capacity_kwh") or 0.0)
        return max(0.0, value)

    @property
    def max_charge_w(self) -> float:
        return max(0.0, float(self.asset.limits.max_charge_w or 0.0))

    @property
    def max_discharge_w(self) -> float:
        return max(0.0, float(self.asset.limits.max_discharge_w or 0.0))

    def supports_control(self) -> bool:
        return Capability.SET_POWER in set(self.asset.capabilities)


def group_assets(config: HemsConfig) -> list[AssetConfig]:
    """Batterij-assets die samen de groep vormen."""
    battery_assets = [
        asset
        for asset in config.assets
        if asset.kind is AssetKind.BATTERY and asset.enabled
    ]
    selected_ids = [asset_id for asset_id in config.battery.asset_ids if asset_id]
    if selected_ids:
        by_id = {asset.id: asset for asset in battery_assets}
        selected = [by_id[asset_id] for asset_id in selected_ids if asset_id in by_id]
        if selected:
            return selected
    return battery_assets


def battery_units(config: HemsConfig, states: list[AssetState]) -> list[BatteryUnit]:
    by_id = {state.asset_id: state for state in states if state.kind is AssetKind.BATTERY}
    return [BatteryUnit(asset=asset, state=by_id.get(asset.id)) for asset in group_assets(config)]


def aggregate_battery_state(
    config: HemsConfig,
    states: list[AssetState],
) -> BatteryState | None:
    """Bouw één :class:`BatteryState` uit alle units van de groep."""
    if not config.battery.enabled:
        return None

    units = battery_units(config, states)
    if not units:
        # Geen assets geconfigureerd: val terug op de oude route (bijv. tests
        # of een losse adapter zonder AssetConfig).
        state = next(
            (item for item in states if item.asset_id == config.battery.asset_id),
            None,
        )
        if state is None:
            state = next((item for item in states if item.kind is AssetKind.BATTERY), None)
        if state is None:
            return None
        return BatteryState(
            asset_id=state.asset_id,
            soc_pct=state.soc_pct if state.soc_pct is not None else 50.0,
            capacity_kwh=config.battery.capacity_kwh,
            power_w=state.power_w,
            temperature_c=state.temperature_c,
            online=state.online,
            reserve_soc_pct=config.battery.reserve_soc_pct,
            max_charge_w=config.battery.max_charge_w,
            max_discharge_w=config.battery.max_discharge_w,
            efficiency=config.battery.efficiency,
            cycles_total=float(state.extra.get("cycles_total", 0.0)),
        )

    online_units = [unit for unit in units if unit.online]
    # Alleen online units tellen mee voor de planner: een offline unit mag
    # geen capaciteit of SOC bijdragen die de optimizer vervolgens gebruikt.
    effective_units = online_units or units
    total_capacity = sum(unit.capacity_kwh for unit in effective_units)
    if total_capacity <= 0.0:
        total_capacity = max(0.1, float(config.battery.capacity_kwh))

    weighted_soc = 0.0
    weight_total = 0.0
    for unit in effective_units:
        weight = unit.capacity_kwh
        if weight <= 0.0:
            weight = 1.0
        weighted_soc += unit.soc_pct * weight
        weight_total += weight
    soc_pct = weighted_soc / weight_total if weight_total > 0.0 else 50.0
    max_charge = sum(unit.max_charge_w for unit in online_units)
    max_discharge = sum(unit.max_discharge_w for unit in online_units)
    if not online_units:
        max_charge = max_charge or float(config.battery.max_charge_w)
        max_discharge = max_discharge or float(config.battery.max_discharge_w)
    if max_charge <= 0.0:
        max_charge = float(config.battery.max_charge_w)
    if max_discharge <= 0.0:
        max_discharge = float(config.battery.max_discharge_w)

    temperatures = [
        float(unit.state.temperature_c)
        for unit in units
        if unit.state is not None and unit.state.temperature_c is not None
    ]
    cycles = sum(float(unit.state.extra.get("cycles_total", 0.0)) for unit in units if unit.state)

    return BatteryState(
        asset_id=config.battery.asset_id,
        soc_pct=max(0.0, min(100.0, soc_pct)),
        capacity_kwh=total_capacity,
        power_w=sum(unit.state.power_w for unit in units if unit.state is not None),
        temperature_c=(sum(temperatures) / len(temperatures)) if temperatures else None,
        online=bool(online_units),
        reserve_soc_pct=config.battery.reserve_soc_pct,
        max_charge_w=max_charge,
        max_discharge_w=max_discharge,
        efficiency=config.battery.efficiency,
        cycles_total=cycles,
    )


def phase_power_limits(config: HemsConfig) -> dict[int, float]:
    """Maximaal batterijvermogen per fase, inclusief veiligheidsmarge.

    Dezelfde marge als de veiligheidslus (``fuse_a - fuse_margin_a``), zodat
    de verdeler en de DLB niet met verschillende zekeringwaarden rekenen.
    """
    voltage = max(1.0, float(config.grid.voltage_v))
    limit_a = effective_grid_limit_a(config)
    return dict.fromkeys((1, 2, 3), limit_a * voltage)


def _headroom_fraction(unit: BatteryUnit, *, charging: bool, config: HemsConfig) -> float:
    min_soc = max(0.0, min(100.0, float(config.battery.min_soc_pct)))
    max_soc = max(min_soc, min(100.0, float(config.battery.max_soc_pct)))
    reserve = max(min_soc, min(max_soc, float(config.battery.reserve_soc_pct)))
    span = max(1.0, max_soc - min_soc)
    room = (
        max_soc - unit.soc_pct
        if charging
        else unit.soc_pct - max(min_soc, reserve)
    )
    # Pas bij de laatste 10 procentpunt van de SOC-ruimte hoeft het vermogen
    # te taperen; bij 50% SOC mag een unit gewoon zijn volle vermogen leveren.
    taper = max(1.0, min(10.0, span))
    return max(0.0, min(1.0, room / taper))


def split_power(
    config: HemsConfig,
    units: list[BatteryUnit],
    total_w: float,
    *,
    phase_limits: dict[int, float] | None = None,
) -> dict[str, float]:
    """Verdeel een geaggregeerd setpoint over de units.

    Positief = laden, negatief = ontladen. De verdeling is proportioneel aan
    de beschikbare ruimte per unit en wordt begrensd door het maximaal
    vermogen, de SOC-ruimte en het faseplafond.
    """
    usable = [unit for unit in units if unit.online and unit.supports_control()]
    if not usable or abs(total_w) < MIN_ALLOCATION_W:
        return {}

    charging = total_w > 0.0
    capacities: dict[str, float] = {}
    for unit in usable:
        headroom = _headroom_fraction(unit, charging=charging, config=config)
        base = unit.max_charge_w if charging else unit.max_discharge_w
        capacities[unit.asset.id] = max(0.0, base * headroom)
    if sum(capacities.values()) < MIN_ALLOCATION_W:
        return {}

    remaining = abs(float(total_w))
    allocation = dict.fromkeys(capacities, 0.0)
    pending = {asset_id: cap for asset_id, cap in capacities.items() if cap > 0.0}
    # Water-filling: vul proportioneel en clip units die hun maximum raken.
    while pending and remaining >= MIN_ALLOCATION_W:
        weight = sum(pending.values())
        if weight <= 0.0:
            break
        shares = {
            asset_id: remaining * cap / weight for asset_id, cap in pending.items()
        }
        capped = [
            asset_id
            for asset_id, share in shares.items()
            if share >= pending[asset_id] - 1e-6
        ]
        if not capped:
            for asset_id, share in shares.items():
                allocation[asset_id] = share
            remaining = 0.0
            break
        for asset_id in capped:
            value = pending.pop(asset_id)
            allocation[asset_id] = value
            remaining = max(0.0, remaining - value)

    # Faseplafond: nooit meer vermogen op één fase dan de aansluiting aankan.
    limits = phase_limits or phase_power_limits(config)
    by_phase: dict[int, list[str]] = {}
    for unit in usable:
        phase = unit.phase
        if phase in (1, 2, 3):
            by_phase.setdefault(int(phase), []).append(unit.asset.id)
    for phase, asset_ids in by_phase.items():
        limit = limits.get(phase)
        if limit is None or limit <= 0.0:
            continue
        total = sum(allocation.get(asset_id, 0.0) for asset_id in asset_ids)
        if total > limit:
            scale = limit / total
            for asset_id in asset_ids:
                allocation[asset_id] *= scale

    sign = 1.0 if charging else -1.0
    result: dict[str, float] = {}
    for asset_id, value in allocation.items():
        value = round(sign * value, 1)
        if abs(value) >= MIN_ALLOCATION_W:
            result[asset_id] = value
    return result


class BatteryGroupController:
    """Verdeelt geaggregeerde batterijcommando's over de units."""

    def __init__(self, config: HemsConfig, adapters: Any) -> None:
        self.config = config
        self.adapters = adapters

    @property
    def asset_ids(self) -> list[str]:
        return [asset.id for asset in group_assets(self.config)]

    def units(self, states: list[AssetState]) -> list[BatteryUnit]:
        return battery_units(self.config, states)

    async def apply_power(
        self,
        power_w: float,
        *,
        states: list[AssetState],
        valid_until: datetime | None = None,
        source: ControlSource = ControlSource.OPTIMIZER,
        reason: str = "",
        mode: str = "setpoint",
        payload: dict[str, Any] | None = None,
    ) -> list[CommandResult]:
        """Verdeel *power_w* en pas het per unit toe."""
        units = self.units(states)
        if not units:
            return []
        targets = split_power(self.config, units, float(power_w))
        return await self.apply_targets(
            targets,
            valid_until=valid_until,
            source=source,
            reason=reason,
            mode=mode,
            payload=payload,
        )

    async def apply_targets(
        self,
        targets: dict[str, float],
        *,
        valid_until: datetime | None = None,
        source: ControlSource = ControlSource.OPTIMIZER,
        reason: str = "",
        mode: str = "setpoint",
        payload: dict[str, Any] | None = None,
    ) -> list[CommandResult]:
        now = datetime.now(UTC)
        commands: list[ControlCommand] = []
        for asset_id, power_w in targets.items():
            if abs(power_w) < MIN_ALLOCATION_W:
                continue
            commands.append(
                ControlCommand(
                    asset_id=asset_id,
                    action=CommandAction.SET_POWER,
                    value=round(float(power_w), 1),
                    mode=mode,  # type: ignore[arg-type]
                    payload=dict(payload or {}),
                    source=source,
                    reason=reason,
                    created_at=now,
                    valid_until=valid_until,
                )
            )
        if not commands:
            return []
        return list(await asyncio.gather(*(self.adapters.apply(command) for command in commands)))

    async def release(
        self,
        *,
        source: ControlSource = ControlSource.DEADMAN,
        reason: str = "",
        mode: str = "setpoint",
    ) -> list[CommandResult]:
        """Zet alle units op 0 W (release naar de lokale/veilige stand)."""
        commands = [
            ControlCommand(
                asset_id=asset_id,
                action=CommandAction.SET_POWER,
                value=0.0,
                mode=mode,  # type: ignore[arg-type]
                source=source,
                reason=reason or "batterijgroep release",
                created_at=datetime.now(UTC),
            )
            for asset_id in self.asset_ids
        ]
        if not commands:
            return []
        return list(await asyncio.gather(*(self.adapters.apply(command) for command in commands)))
