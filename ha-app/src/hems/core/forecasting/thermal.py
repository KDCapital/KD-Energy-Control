"""Eenvoudige thermische modellen voor gebouw en tapwaterbuffer.

De optimizer gebruikt deze modellen om warmtepompvermogen te verschuiven
zonder comfortverlies. De parameters zijn bewust conservatief en per woning
configureerbaar; ze zijn geen vervanging voor een formele warmteverliesberekening.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...config import HemsConfig


@dataclass(slots=True)
class ThermalModel:
    building_heat_capacity_kwh_per_k: float = 8.0
    heat_loss_w_per_k: float = 180.0
    cop: float = 3.3
    buffer_volume_l: float = 200.0
    buffer_setpoint_c: float = 45.0
    dhw_setpoint_c: float = 55.0

    @classmethod
    def from_config(cls, config: HemsConfig) -> ThermalModel:
        heat = config.heat_pump
        return cls(
            building_heat_capacity_kwh_per_k=heat.building_thermal_capacity_kwh_per_k,
            heat_loss_w_per_k=heat.building_heat_loss_w_per_k,
            cop=heat.cop,
            buffer_volume_l=heat.buffer_volume_l,
        )

    def indoor_step(self, indoor_c: float, outdoor_c: float, hp_electric_kw: float, hours: float) -> float:
        """Eerste-orde RC-model voor de gebouwtemperatuur."""
        heat_in_kwh = hp_electric_kw * self.cop * hours
        loss_kwh = self.heat_loss_w_per_k * max(0.0, indoor_c - outdoor_c) / 1000.0 * hours
        return indoor_c + (heat_in_kwh - loss_kwh) / self.building_heat_capacity_kwh_per_k

    def buffer_step(self, buffer_c: float, hp_electric_kw: float, draw_kwh: float, hours: float) -> float:
        """Buffer als watermassa: 1 liter water ≈ 1,163 Wh/K."""
        capacity_kwh_per_k = self.buffer_volume_l * 1.163 / 1000.0
        if capacity_kwh_per_k <= 0:
            return buffer_c
        thermal_in = hp_electric_kw * self.cop * hours
        return buffer_c + (thermal_in - draw_kwh) / capacity_kwh_per_k

    def heat_demand_kwh(self, indoor_c: float, outdoor_c: float, hours: float) -> float:
        return self.heat_loss_w_per_k * max(0.0, indoor_c - outdoor_c) / 1000.0 * hours

    def hp_electric_for_demand_kw(self, demand_kwh: float, hours: float) -> float:
        if hours <= 0:
            return 0.0
        return demand_kwh / (self.cop * hours)

    def simulate_indoor(
        self,
        start_c: float,
        outdoor_c: list[float],
        hp_electric_kw: list[float],
        slot_hours: float = 0.25,
    ) -> list[float]:
        temperatures = [start_c]
        current = start_c
        for index, outdoor in enumerate(outdoor_c):
            power = hp_electric_kw[index] if index < len(hp_electric_kw) else 0.0
            current = self.indoor_step(current, outdoor, power, slot_hours)
            temperatures.append(current)
        return temperatures


def comfortable_hp_schedule(
    model: ThermalModel,
    start_indoor_c: float,
    outdoor_c: list[float],
    setpoint_c: float,
    band_c: float,
    max_power_kw: float,
    slot_hours: float = 0.25,
) -> list[float]:
    """Eenvoudige thermostatische planning: stook alleen onder de onderband."""
    schedule: list[float] = []
    indoor = start_indoor_c
    for outdoor in outdoor_c:
        lower = setpoint_c - band_c
        upper = setpoint_c + band_c
        power = 0.0
        if indoor < lower:
            power = max_power_kw
        elif indoor > upper:
            power = 0.0
        else:
            demand = model.heat_demand_kwh(indoor, outdoor, slot_hours)
            power = min(max_power_kw, model.hp_electric_for_demand_kw(demand, slot_hours))
        schedule.append(power)
        indoor = model.indoor_step(indoor, outdoor, power, slot_hours)
    return schedule


__all__ = ["ThermalModel", "comfortable_hp_schedule"]
