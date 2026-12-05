"""Snelle veiligheidsregelaar (Dynamic Load Balancing).

Deze laag is bewust onafhankelijk van de optimizer. Elke seconde vergelijkt zij
de hoogste fasecurrent van de P1-meter met de hoofdzekering en grijpt direct in
op de EV-lader. Als dat niet genoeg is, worden niet-kritieke lasten geschakeld
en pas als laatste redmiddel de batterij aangesproken. De optimizer plant in
kwartieren; deze regelaar voorkomt dat een inductiekookplaat of waterkoker
binnen een kwartier de zekering laat aanspreken.
"""

from __future__ import annotations

import logging
from datetime import datetime

from ..config import HemsConfig
from ..core.domain import (
    AssetConfig,
    AssetKind,
    AssetState,
    Capability,
    CommandAction,
    ControlCommand,
    ControlSource,
    EvState,
    MeterReading,
    Plan,
    PlanSlot,
    SafetyStatus,
)
from ..core.limits import effective_grid_limit_a
from ..core.timeutil import UTC, ensure_utc

logger = logging.getLogger(__name__)


class SafetyController:
    def __init__(self, config: HemsConfig) -> None:
        self.config = config
        self._ev_limit: float | None = None
        self._dlb_since: datetime | None = None
        self._ev_throttle_target = 0.0
        self._dlb_active = False
        self._last_action = ""
        self._shed: dict[str, datetime] = {}

    def _battery_units(
        self, states: list[AssetState]
    ) -> list[tuple[AssetState, AssetConfig, int | None]]:
        units: list[tuple[AssetState, AssetConfig, int | None]] = []
        for state in states:
            if state.kind is not AssetKind.BATTERY or not state.online:
                continue
            asset = self.config.asset(state.asset_id)
            if asset is None or not asset.enabled:
                continue
            if Capability.SET_POWER not in asset.capabilities:
                continue
            phase = asset.phase if asset.phase is not None else state.phase
            units.append((state, asset, phase))
        return units

    def _phase_voltage(
        self,
        asset: AssetConfig,
        units: list[tuple[AssetState, AssetConfig, int | None]],
    ) -> float:
        """Spanning waarmee één ampère fase-excess naar batterijvermogen gaat.

        Een enkelfase-unit op een bekende fase: 230 V. Een symmetrische
        batterij (Deye, fase onbekend)verdeelt over alle fasen: 3 x 230 V.
        """
        voltage = max(1.0, float(self.config.grid.voltage_v))
        if asset.phase is not None:
            return voltage
        adapter = next(
            (item for item in self.config.adapters if item.id == asset.adapter),
            None,
        )
        if adapter is not None and adapter.type == "marstek":
            # Marstek is een enkelfase-accu; zonder faseconfiguratie mogen we
            # niet met 3 x 230 V rekenen, anders wordt er 3x te veel gevraagd.
            return voltage
        if units and all(unit[2] is None for unit in units):
            return voltage * max(1, int(self.config.grid.phases))
        return voltage

    @staticmethod
    def _phase_candidates(
        units: list[tuple[AssetState, AssetConfig, int | None]], phase: int
    ) -> list[tuple[AssetState, AssetConfig, int | None]]:
        """Units op de overbelaste fase; val terug op alle units als fasen
        nog niet geconfigureerd zijn."""
        known = [unit for unit in units if unit[2] is not None]
        if not known:
            return units
        return [unit for unit in units if unit[2] == phase]

    @property
    def fuse_limit_a(self) -> float:
        return max(1.0, self.config.grid.fuse_a - self.config.safety.fuse_margin_a)

    @property
    def effective_limit_a(self) -> float:
        return effective_grid_limit_a(self.config)

    def evaluate(
        self,
        meter: MeterReading | None,
        ev_state: EvState | None,
        plan: Plan | None,
        states: list[AssetState] | None = None,
        now: datetime | None = None,
    ) -> tuple[SafetyStatus, list[ControlCommand]]:
        now = ensure_utc(now or datetime.now(UTC))
        limit = self.effective_limit_a
        commands: list[ControlCommand] = []
        actions: list[str] = []
        states = states or []

        if meter is None:
            return (
                SafetyStatus(
                    last_check=now,
                    fuse_limit_a=self.fuse_limit_a,
                    effective_limit_a=limit,
                    watchdog_ok=True,
                    last_action=self._last_action,
                ),
                commands,
            )

        currents = meter.per_phase_current()
        max_current = max(currents) if currents else 0.0
        overloaded_phase = (
            max(range(len(currents)), key=lambda index: currents[index]) + 1
            if currents
            else 1
        )
        headroom = limit - max_current
        tripped = False
        ev_asset = self.config.ev.asset_id
        plan_slot: PlanSlot | None = plan.first_slot if plan else None
        plan_ev = plan_slot.ev_current_a if plan_slot else 0.0
        ev_connected = bool(ev_state and ev_state.connected)
        current_ev = float(ev_state.current_a or 0.0) if ev_state else 0.0
        min_current = self.config.ev.min_current_a
        max_current_limit = self.config.ev.max_current_a
        voltage = self.config.grid.voltage_v
        phases = max(1, int(ev_state.phases or self.config.ev.phases)) if ev_state else max(1, self.config.ev.phases)
        remaining_excess = 0.0

        if max_current > limit + 0.05:
            self._dlb_active = True
            if self._dlb_since is None:
                self._dlb_since = now
            excess = max_current - limit
            remaining_excess = excess
            actions.append(f"Fasecurrent {max_current:.1f} A boven grens {limit:.1f} A.")
            ev_not_following = (
                (now - self._dlb_since).total_seconds()
                >= max(1.0, float(self.config.safety.ev_throttle_grace_s))
                and current_ev > self._ev_throttle_target + 0.5
            )

            if ev_connected and current_ev > 0:
                target = max(0.0, current_ev - excess - 0.2)
                if target < min_current:
                    target = 0.0
                target = min(target, max_current_limit)
                if target != current_ev:
                    commands.append(
                        ControlCommand(
                            asset_id=ev_asset,
                            action=CommandAction.SET_CURRENT,
                            value=round(target, 1),
                            source=ControlSource.SAFETY,
                            reason="DLB: hoofdzekering ontlasten",
                            created_at=now,
                        )
                    )
                    self._ev_limit = target
                    self._ev_throttle_target = target
                    actions.append(f"EV-laadstroom verlaagd naar {target:.1f} A.")
                    if ev_not_following:
                        actions.append("EV volgt de verlaging niet; batterijlaadstroom wordt begrensd.")
                    else:
                        remaining_excess = max(0.0, excess - (current_ev - target))

            if remaining_excess > 0.05 and not ev_connected:
                remaining_excess = excess

            # Niet-kritieke lasten: slimme stekkers en warmtepomp.
            if remaining_excess > 0.05:
                for state in states:
                    if state.kind not in (AssetKind.SMART_PLUG, AssetKind.HEAT_PUMP):
                        continue
                    if state.power_w <= 0:
                        continue
                    asset = self.config.asset(state.asset_id)
                    if asset is None or not asset.enabled:
                        continue
                    commands.append(
                        ControlCommand(
                            asset_id=state.asset_id,
                            action=CommandAction.SET_ON_OFF,
                            value=0.0,
                            source=ControlSource.SAFETY,
                            reason="DLB: niet-kritieke last uitschakelen",
                            created_at=now,
                        )
                    )
                    actions.append(f"{state.asset_id} uitgeschakeld wegens netbelasting.")
                    remaining_excess = max(0.0, remaining_excess - state.power_w / (phases * voltage))
                    self._shed[state.asset_id] = now
                    if remaining_excess <= 0.05:
                        break

            battery_charge_reduced = False
            if remaining_excess > 0.05:
                units = self._battery_units(states)
                candidates = self._phase_candidates(units, overloaded_phase)
                for battery_state, battery_asset, _phase in candidates:
                    if battery_state.power_w <= 0:
                        continue
                    phase_voltage = self._phase_voltage(battery_asset, units)
                    reduce_w = min(
                        float(battery_state.power_w),
                        remaining_excess * phase_voltage,
                    )
                    new_power = max(0.0, float(battery_state.power_w) - reduce_w)
                    if new_power >= float(battery_state.power_w) - 0.1:
                        continue
                    commands.append(
                        ControlCommand(
                            asset_id=battery_state.asset_id,
                            action=CommandAction.SET_POWER,
                            value=round(new_power, 1),
                            source=ControlSource.SAFETY,
                            reason="DLB: batterijlaadstroom verlagen",
                            created_at=now,
                        )
                    )
                    actions.append(
                        f"Batterij {battery_state.asset_id} laadstroom verlaagd naar {new_power:.0f} W."
                    )
                    remaining_excess = max(
                        0.0,
                        remaining_excess
                        - (float(battery_state.power_w) - new_power) / phase_voltage,
                    )
                    battery_charge_reduced = True
                    if remaining_excess <= 0.05:
                        break

            # Laatste redmiddel: batterij op de overbelaste fase ontladen.
            if remaining_excess > 0.05 and not battery_charge_reduced:
                units = self._battery_units(states)
                candidates = self._phase_candidates(units, overloaded_phase)
                for battery_state, battery_asset, _phase in candidates:
                    soc = float(battery_state.soc_pct or 0.0)
                    floor = max(
                        float(self.config.battery.reserve_soc_pct),
                        float(self.config.battery.min_soc_pct),
                    )
                    if soc <= floor:
                        continue
                    phase_voltage = self._phase_voltage(battery_asset, units)
                    max_discharge = max(
                        0.0,
                        float(
                            battery_asset.limits.max_discharge_w
                            or self.config.battery.max_discharge_w
                        ),
                    )
                    current_discharge = max(0.0, -float(battery_state.power_w))
                    extra_w = min(
                        max(0.0, max_discharge - current_discharge),
                        remaining_excess * phase_voltage,
                    )
                    if extra_w <= 0.1:
                        continue
                    discharge_w = current_discharge + extra_w
                    commands.append(
                        ControlCommand(
                            asset_id=battery_state.asset_id,
                            action=CommandAction.SET_POWER,
                            value=-round(discharge_w, 1),
                            source=ControlSource.SAFETY,
                            reason="DLB: batterij ondersteunt hoofdzekering",
                            created_at=now,
                        )
                    )
                    actions.append(
                        f"Batterij {battery_state.asset_id} ontlaadt {discharge_w:.0f} W voor netontlasting."
                    )
                    remaining_excess = max(0.0, remaining_excess - extra_w / phase_voltage)
                    if remaining_excess <= 0.05:
                        break

            tripped = remaining_excess > 2.0
            if tripped:
                actions.append("Grens ook na EV, lastafschakeling en batterij overschreden; controleer de installatie.")
            self._last_action = actions[-1] if actions else self._last_action
        else:
            # Herstel langzaam richting het kwartierplan, met dode band.
            if ev_connected and headroom > 1.5 and plan_ev > current_ev + 0.4:
                target = min(plan_ev, current_ev + self.config.safety.ev_reduction_step_a)
                target = min(target, max_current_limit)
                if target >= min_current and target != current_ev:
                    commands.append(
                        ControlCommand(
                            asset_id=ev_asset,
                            action=CommandAction.SET_CURRENT,
                            value=round(target, 1),
                            source=ControlSource.SAFETY,
                            reason="DLB: laadstroom herstellen binnen plan",
                            created_at=now,
                        )
                    )
                    self._ev_limit = target
                    actions.append(f"EV-laadstroom hersteld naar {target:.1f} A.")
            if max_current < limit - 2.0:
                self._dlb_active = False
                self._dlb_since = None
                self._ev_throttle_target = 0.0
            if self._ev_limit is not None and plan_ev <= 0 and current_ev > 0:
                commands.append(
                    ControlCommand(
                        asset_id=ev_asset,
                        action=CommandAction.SET_CURRENT,
                        value=0.0,
                        source=ControlSource.SAFETY,
                        reason="Plan vraagt geen EV-lading",
                        created_at=now,
                    )
                )
                self._ev_limit = 0.0
                actions.append("EV-laden gestopt volgens plan.")
            self._last_action = actions[-1] if actions else self._last_action

        status = SafetyStatus(
            last_check=now,
            fuse_limit_a=self.fuse_limit_a,
            effective_limit_a=limit,
            phase_currents_a=[round(value, 2) for value in currents],
            max_current_a=round(max_current, 2),
            headroom_a=round(headroom, 2),
            dlb_active=self._dlb_active,
            tripped=tripped,
            actions=actions,
            last_action=self._last_action,
            watchdog_ok=True,
        )
        if commands:
            logger.warning("Veiligheidsingreep: %s", "; ".join(actions))
        return status, commands

    def reset(self) -> None:
        self._ev_limit = None
        self._dlb_active = False
        self._last_action = ""
        self._shed.clear()


class CommandGate:
    """Write-throttling en hysteresis voor trage/EEPROM-gevoelige apparaten."""

    def __init__(self, min_interval_s: float = 30.0, hysteresis: float = 0.1, max_per_hour: int = 120) -> None:
        self.min_interval_s = min_interval_s
        self.hysteresis = hysteresis
        self.max_per_hour = max_per_hour
        self._last_value: dict[tuple[str, str], float] = {}
        self._last_time: dict[tuple[str, str], datetime] = {}
        self._writes: dict[tuple[str, str], list[datetime]] = {}

    def allow(self, asset_id: str, action: str, value: float, now: datetime, force: bool = False) -> bool:
        key = (asset_id, action)
        now = ensure_utc(now)
        previous = self._last_value.get(key)
        last_time = self._last_time.get(key)
        if force:
            self._record(key, value, now)
            return True
        if previous is not None and abs(value - previous) < self.hysteresis:
            return False
        if last_time is not None and (now - last_time).total_seconds() < self.min_interval_s:
            return False
        writes = [moment for moment in self._writes.get(key, []) if (now - moment).total_seconds() < 3600]
        self._writes[key] = writes
        if len(writes) >= self.max_per_hour:
            return False
        self._record(key, value, now)
        return True

    def _record(self, key: tuple[str, str], value: float, now: datetime) -> None:
        self._last_value[key] = value
        self._last_time[key] = now
        self._writes.setdefault(key, []).append(now)

    def mark(self, asset_id: str, action: str, value: float, now: datetime | None = None) -> None:
        self._record((asset_id, action), value, ensure_utc(now or datetime.now(UTC)))
