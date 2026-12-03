"""Generieke zero-exportregeling voor batterijen zonder eigen CT-lus.

De planner levert een kwartiersetpoint op basis van voorspellingen. Deze
regelaar corrigeert binnen het kwartier op de werkelijke P1-meter:

    gewenst = planvermogen - netafname * gain

Positief vermogen = laden, negatief = ontladen. De regelaar is alleen actief
in kwartieren waarin de planner geen export of netlading wil; anders zou hij
het plan tegenwerken.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ZeroExportDecision:
    power_w: float
    reason: str


class BatteryZeroExportPolicy:
    def __init__(self) -> None:
        self._last_power = 0.0

    def reset(self) -> None:
        self._last_power = 0.0

    def decide(
        self,
        *,
        enabled: bool,
        net_power_w: float,
        plan_power_w: float,
        soc_pct: float,
        reserve_pct: float,
        min_soc_pct: float,
        max_soc_pct: float,
        max_charge_w: float,
        max_discharge_w: float,
        deadband_w: float,
        gain: float,
        export_planned: bool,
        charge_planned: bool,
    ) -> ZeroExportDecision | None:
        if not enabled or export_planned or charge_planned:
            self._last_power = 0.0
            return None
        error = float(net_power_w)
        if abs(error) <= max(0.0, deadband_w):
            return None
        target = float(plan_power_w) - error * max(0.1, min(1.5, gain))
        target = max(-max(0.0, max_discharge_w), min(max(0.0, max_charge_w), target))
        if target < 0.0 and soc_pct <= max(min_soc_pct, reserve_pct) + 0.5:
            target = 0.0
        if target > 0.0 and soc_pct >= max_soc_pct - 0.5:
            target = 0.0
        target = round(target, 1)
        if abs(target - self._last_power) < 25.0:
            return None
        self._last_power = target
        if target < 0:
            return ZeroExportDecision(target, f"net {error:.0f} W; ontladen bijsturen")
        if target > 0:
            return ZeroExportDecision(target, f"net {error:.0f} W; laden bijsturen")
        return ZeroExportDecision(0.0, "zero-export: binnen SOC-grens")


__all__ = ["BatteryZeroExportPolicy", "ZeroExportDecision"]
