"""Realtime laadpuntregeling voor de EV, naar het voorbeeld van EVCC.

De optimizer plant alleen in de modus ``smart``. In de modi ``pv``,
``min_pv`` en ``fast`` stuurt deze policy de laadstroom op basis van de
actuele meterstand, met hysterese en een begrensde ramp.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..config import HemsConfig
from ..core.domain import EvState, HouseState

EV_MODES = ("off", "pv", "min_pv", "fast", "smart")
START_MARGIN_A = 0.5
STOP_MARGIN_A = 0.5
DWELL_CYCLES = 2
RAMP_A_PER_CYCLE = 2.0


@dataclass(frozen=True)
class EvDecision:
    current_a: float
    reason: str


class EvLoadpointPolicy:
    def __init__(self) -> None:
        self._mode = ""
        self._running = False
        self._start_streak = 0
        self._stop_streak = 0
        self._last_current = 0.0

    def reset(self) -> None:
        self._mode = ""
        self._running = False
        self._start_streak = 0
        self._stop_streak = 0
        self._last_current = 0.0

    def decide(self, *, config: HemsConfig, house: HouseState, ev: EvState | None) -> EvDecision:
        mode = config.ev.mode
        if mode != self._mode:
            self.reset()
            self._mode = mode
        if ev is None or not config.ev.enabled or not ev.connected:
            self.reset_running()
            return EvDecision(0.0, "niet aangesloten")
        if mode == "off":
            self.reset_running()
            return EvDecision(0.0, "uit")
        if mode == "smart":
            # De planner stuurt in deze modus; de policy grijpt niet in.
            self.reset_running()
            return EvDecision(0.0, "planning")
        target = float(ev.target_soc_pct or config.ev.target_soc_pct)
        if ev.soc_pct is not None and float(ev.soc_pct) >= target - 0.5:
            self.reset_running()
            return EvDecision(0.0, "doel-SoC bereikt")

        phases = max(1, int(ev.phases or config.ev.phases))
        voltage = max(1.0, float(config.ev.voltage_v))
        fuse_a = max(1.0, float(config.grid.fuse_a) - float(config.grid.safety_margin_a))
        fuse_w = fuse_a * max(1, int(config.grid.phases)) * max(1.0, float(config.grid.voltage_v))
        headroom_w = max(0.0, fuse_w - max(0.0, float(house.baseload_w)))
        max_by_fuse = headroom_w / (voltage * phases)
        max_current = min(float(config.ev.max_current_a), max_by_fuse)
        min_current = max(0.0, float(config.ev.min_current_a))
        if max_current + 1e-6 < min_current:
            self.reset_running()
            return EvDecision(0.0, "geen ruimte onder de hoofdzekering")

        surplus_w = self._surplus_w(config, house)
        surplus_a = max(0.0, surplus_w / (voltage * phases))
        if mode == "fast":
            return EvDecision(round(max_current, 1), "snel laden")
        if mode == "min_pv":
            target_a = min(max_current, min_current + surplus_a)
            return EvDecision(self._ramp(max(min_current, target_a)), "minimum + PV-overschot")
        if mode == "pv":
            return self._pv_decision(min_current, max_current, surplus_a)
        return EvDecision(0.0, "onbekende modus")

    def surplus_w(self, config: HemsConfig, house: HouseState) -> float:
        return self._surplus_w(config, house)

    def _surplus_w(self, config: HemsConfig, house: HouseState) -> float:
        pv = max(0.0, float(house.pv_power_w))
        baseload = max(0.0, float(house.baseload_w))
        if pv > 0.0:
            available = pv - baseload
            if config.ev.pv_priority == "battery_first" and house.battery is not None:
                available -= max(0.0, float(house.battery.power_w))
            return max(0.0, available)
        if house.meter is not None:
            export = max(0.0, -float(house.meter.net_power_w))
            discharge = (
                max(0.0, -float(house.battery.power_w))
                if house.battery is not None
                else 0.0
            )
            return max(0.0, export - discharge)
        return 0.0

    def _pv_decision(self, min_current: float, max_current: float, surplus_a: float) -> EvDecision:
        if not self._running:
            if surplus_a >= min_current + START_MARGIN_A:
                self._start_streak += 1
                if self._start_streak >= DWELL_CYCLES:
                    self._running = True
                    self._start_streak = 0
                    self._stop_streak = 0
                    return EvDecision(self._ramp(min_current), "PV-overschot")
                return EvDecision(0.0, "wacht op PV-overschot")
            self._start_streak = 0
            return EvDecision(0.0, "wacht op PV-overschot")
        if surplus_a < min_current - STOP_MARGIN_A:
            self._stop_streak += 1
            if self._stop_streak >= DWELL_CYCLES:
                self.reset_running()
                return EvDecision(0.0, "onvoldoende PV-overschot")
            return EvDecision(self._last_current, "PV-overschot neemt af")
        self._stop_streak = 0
        target = min(max_current, max(min_current, surplus_a))
        return EvDecision(self._ramp(target), "PV-overschot")

    def _ramp(self, target: float) -> float:
        target = max(0.0, target)
        if target <= 0.0:
            self.reset_running()
            return 0.0
        if self._last_current <= 0.0:
            self._last_current = target
            self._running = True
            return round(target, 1)
        delta = target - self._last_current
        if abs(delta) > RAMP_A_PER_CYCLE:
            target = self._last_current + (RAMP_A_PER_CYCLE if delta > 0 else -RAMP_A_PER_CYCLE)
        self._last_current = max(0.0, target)
        self._running = self._last_current > 0.0
        return round(self._last_current, 1)

    def reset_running(self) -> None:
        self._running = False
        self._start_streak = 0
        self._stop_streak = 0
        self._last_current = 0.0


def desired_phases(
    mode: str,
    surplus_w: float,
    min_current_a: float,
    voltage_v: float,
    current_phases: int = 3,
) -> int:
    """Kies 1 of 3 fase op basis van het beschikbare PV-overschot.

    Zodra het overschot de 3-fase minimumstroom haalt, is 3 fase het hoogst
    mogelijke vermogen; daaronder valt de lader terug op 1 fase om toch met
    een lage minimumstroom te kunnen laden.
    """
    if mode == "fast":
        return 3
    if mode in ("pv", "min_pv"):
        threshold = max(0.0, float(min_current_a)) * max(1.0, float(voltage_v)) * 3.0
        return 3 if surplus_w >= threshold else 1
    return max(1, min(3, int(current_phases or 3)))


__all__ = ["EV_MODES", "EvDecision", "EvLoadpointPolicy", "desired_phases"]
