"""Deterministische heuristische planner als fallback voor het MILP.

De heuristiek is bewust eenvoudig en altijd bruikbaar:

1. PV gaat eerst naar de vaste lasten (baseload + warmtepomp).
2. PV-overschot laadt de accu tot het maximum.
3. Daarna wordt een EV-laadsessie uit het resterende overschot bediend.
4. De accu laadt in goedkope slots en ontlaadt in dure slots.
5. De EV laadt in de goedkoopste slots vóór vertrek.
6. De warmtepomp preheat in goedkope slots en houdt de temperatuur binnen
   de band met een eenvoudig RC-model.
7. Een strikte zekeringbewaking achteraf voorkomt elke overschrijding.

De planner gebruikt geen randomgetallen en is dus reproduceerbaar.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from numpy.typing import NDArray

from hems.core.domain import OptimizationInput, TimeSlot
from hems.core.optimizer.strategies import DispatchResult, Strategy, StrategyProfile

FloatArray = NDArray[np.float64]
BoolArray = NDArray[np.bool_]

THERMAL_CAPACITY_WH_PER_K = 4000.0
THERMAL_TAU_H = 96.0
DEFAULT_OUTDOOR_C = 8.0
EPS = 1e-9


@dataclass(slots=True)
class _EvPlan:
    power_w: FloatArray
    connected: BoolArray
    active: bool
    initial_soc_kwh: float
    capacity_kwh: float
    efficiency: float
    required_stored_kwh: float
    min_power_w: float
    max_power_w: float
    warnings: list[str] = field(default_factory=list)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _as_float_array(values: list[float], count: int) -> FloatArray:
    if not values:
        return np.zeros(count, dtype=float)
    array = np.asarray(values, dtype=float).reshape(-1)
    array = np.nan_to_num(array, nan=0.0, posinf=0.0, neginf=0.0)
    return np.maximum(array, 0.0)


def _limits(params: Any) -> tuple[float, float]:
    phases = max(1, int(params.grid_phases))
    voltage = max(1.0, float(params.grid_voltage_v))
    fuse_a = max(0.0, float(params.grid_fuse_a) - float(params.grid_safety_margin_a))
    fuse_w = fuse_a * phases * voltage
    max_import = fuse_w
    if params.max_grid_import_w is not None:
        max_import = min(max_import, max(0.0, float(params.max_grid_import_w)))
    max_export = fuse_w
    if params.max_grid_export_w is not None:
        max_export = min(max_export, max(0.0, float(params.max_grid_export_w)))
    return max_import, max_export


def _eligible_ev_slots(slots: list[TimeSlot], departure: Any) -> tuple[BoolArray, int, float]:
    count = len(slots)
    if departure is None:
        return np.ones(count, dtype=bool), count - 1, 1.0
    horizon_start = slots[0].start
    horizon_end = slots[-1].end
    if departure >= horizon_end:
        total_s = (departure - horizon_start).total_seconds()
        horizon_s = (horizon_end - horizon_start).total_seconds()
        fraction = 1.0 if total_s <= 0.0 else _clamp(horizon_s / total_s, 0.0, 1.0)
        return np.ones(count, dtype=bool), count - 1, fraction
    eligible = np.asarray([slot.end <= departure for slot in slots], dtype=bool)
    indices = np.flatnonzero(eligible)
    deadline = int(indices[-1]) if indices.size else -1
    return eligible, deadline, 1.0


def _plan_ev(
    data: OptimizationInput,
    profile: StrategyProfile,
    prices: FloatArray,
) -> _EvPlan:
    params = data.params
    count = len(data.slots)
    ev = data.ev
    zeros = np.zeros(count, dtype=float)
    disconnected = np.zeros(count, dtype=bool)
    if ev is None or not params.ev_enabled or not ev.connected:
        return _EvPlan(
            power_w=zeros,
            connected=disconnected,
            active=False,
            initial_soc_kwh=0.0,
            capacity_kwh=0.0,
            efficiency=1.0,
            required_stored_kwh=0.0,
            min_power_w=0.0,
            max_power_w=0.0,
        )

    capacity = float(params.ev_battery_capacity_kwh)
    if capacity <= 0.0:
        capacity = max(0.1, float(ev.battery_capacity_kwh))
    capacity = max(0.1, capacity)
    efficiency = _clamp(float(params.ev_charge_efficiency), 0.05, 1.0)
    soc_start_pct = _clamp(float(ev.soc_pct or 0.0), 0.0, 100.0)
    target_pct = _clamp(float(params.ev_target_soc_pct), 0.0, 100.0)
    max_power = max(
        0.0,
        float(params.ev_max_current_a)
        * float(params.ev_voltage_v)
        * max(1, int(params.ev_phases)),
    )
    min_power = max(
        0.0,
        float(params.ev_min_current_a)
        * float(params.ev_voltage_v)
        * max(1, int(params.ev_phases)),
    )
    if max_power <= 0.0:
        return _EvPlan(
            power_w=zeros,
            connected=disconnected,
            active=False,
            initial_soc_kwh=soc_start_pct / 100.0 * capacity,
            capacity_kwh=capacity,
            efficiency=efficiency,
            required_stored_kwh=0.0,
            min_power_w=0.0,
            max_power_w=0.0,
        )
    min_power = min(min_power, max_power)
    eligible, _deadline, fraction = _eligible_ev_slots(data.slots, ev.departure)
    needed_stored = max(0.0, (target_pct - soc_start_pct) / 100.0 * capacity)
    required_stored = needed_stored * fraction
    required_grid = required_stored / efficiency
    power = zeros.copy()
    remaining = required_grid
    if remaining > EPS:
        order = sorted(
            (int(index) for index in np.flatnonzero(eligible)),
            key=lambda index: (float(prices[index]), index),
        )
        for index in order:
            if remaining <= EPS:
                break
            dt_h = data.slots[index].duration_h
            if dt_h <= EPS:
                continue
            proposed = min(max_power, remaining / dt_h * 1000.0)
            if proposed < min_power:
                proposed = min_power
            proposed = min(proposed, max_power)
            power[index] = proposed
            remaining -= proposed * dt_h / 1000.0

    warnings: list[str] = []
    if required_stored > EPS and not eligible.any():
        warnings.append("EV-vertrek ligt vóór de horizon; laden binnen deze horizon is onmogelijk.")
    return _EvPlan(
        power_w=power,
        connected=eligible,
        active=True,
        initial_soc_kwh=soc_start_pct / 100.0 * capacity,
        capacity_kwh=capacity,
        efficiency=efficiency,
        required_stored_kwh=required_stored,
        min_power_w=min_power,
        max_power_w=max_power,
        warnings=warnings,
    )


def _enforce_min_run_off(on: BoolArray, min_run: int, min_off: int) -> BoolArray:
    """Pas minimum aan/uit-tijden toe op een deterministische binaire reeks."""
    count = len(on)
    result = on.copy()
    if count == 0:
        return result
    min_run = max(1, int(min_run))
    min_off = max(1, int(min_off))
    for _ in range(8):
        changed = False
        index = 0
        while index < count:
            if not result[index]:
                index += 1
                continue
            end = index
            while end + 1 < count and result[end + 1]:
                end += 1
            length = end - index + 1
            if length < min_run and index > 0 and end < count - 1:
                result[index : end + 1] = False
                changed = True
            index = end + 1
        index = 0
        while index < count:
            if result[index]:
                index += 1
                continue
            end = index
            while end + 1 < count and not result[end + 1]:
                end += 1
            length = end - index + 1
            if length < min_off and index > 0 and end < count - 1:
                result[index : end + 1] = True
                changed = True
            index = end + 1
        if not changed:
            break
    return result


def _schedule_heat_pump(
    data: OptimizationInput,
    profile: StrategyProfile,
    prices: FloatArray,
) -> tuple[FloatArray, BoolArray, list[str]]:
    params = data.params
    count = len(data.slots)
    zeros = np.zeros(count, dtype=float)
    off = np.zeros(count, dtype=bool)
    warnings: list[str] = []
    thermal = data.thermal
    if not params.heat_pump_enabled:
        return zeros, off, warnings
    if thermal is None:
        warnings.append("Warmtepomp ingeschakeld maar thermische toestand ontbreekt; pomp uit.")
        return zeros, off, warnings
    max_power = max(0.0, float(params.heat_pump_max_w))
    min_power = max(0.0, float(params.heat_pump_min_w))
    max_power = max(max_power, min_power)
    if max_power <= 0.0:
        return zeros, off, warnings

    setpoint = float(thermal.setpoint_c)
    band = max(0.1, float(profile.comfort_band_c))
    lower = setpoint - band
    upper = setpoint + band
    outdoor = float(thermal.outdoor_temp_c if thermal.outdoor_temp_c is not None else DEFAULT_OUTDOOR_C)
    temperature = float(thermal.indoor_temp_c if thermal.indoor_temp_c is not None else setpoint)
    cheap = prices <= float(np.quantile(prices, 0.35)) + EPS

    on = np.zeros(count, dtype=bool)
    for index in range(count):
        dt_h = data.slots[index].duration_h
        temperature_off = temperature + dt_h / THERMAL_TAU_H * (outdoor - temperature)
        comfort_risk = temperature_off < setpoint - 0.35 * band
        preheat = bool(cheap[index]) and temperature < setpoint + 0.2 * band
        on[index] = bool(comfort_risk or preheat)
        if on[index]:
            temperature = (
                temperature
                + dt_h / THERMAL_TAU_H * (outdoor - temperature)
                + dt_h * max_power / THERMAL_CAPACITY_WH_PER_K
            )
        else:
            temperature = temperature_off

    on = _enforce_min_run_off(
        on,
        int(params.heat_pump_min_run_slots),
        int(params.heat_pump_min_off_slots),
    )
    power = np.where(on, max_power, 0.0)

    # Temperatuur na de definitieve schakelingen; alleen rapporteren, niet
    # de veiligheid laten blokkeren (comfort is geen netveiligheid).
    temperature = float(thermal.indoor_temp_c if thermal.indoor_temp_c is not None else setpoint)
    violations = 0
    for index in range(count):
        dt_h = data.slots[index].duration_h
        temperature = (
            temperature
            + dt_h / THERMAL_TAU_H * (outdoor - temperature)
            + dt_h * float(power[index]) / THERMAL_CAPACITY_WH_PER_K
        )
        if temperature < lower - 1e-6 or temperature > upper + 1e-6:
            violations += 1
    if violations:
        warnings.append(
            f"Warmtepomp kan de temperatuurband niet in alle {violations} slots handhaven."
        )
    return power, on, warnings


def heuristic_plan(
    data: OptimizationInput,
    strategy: Strategy,
    *,
    reason: str | None = None,
    warnings: Sequence[str] | None = None,
) -> DispatchResult:
    """Maak een veilig, deterministisch plan zonder MILP."""
    params = data.params
    profile = strategy.profile(params)
    count = len(data.slots)
    if count == 0:
        empty = np.zeros(0, dtype=float)
        empty_notes = list(warnings or [])
        if reason:
            empty_notes.append(reason)
        return DispatchResult(
            grid_import_w=empty,
            grid_export_w=empty.copy(),
            battery_charge_w=empty.copy(),
            battery_discharge_w=empty.copy(),
            ev_power_w=empty.copy(),
            hp_power_w=empty.copy(),
            curtail_w=empty.copy(),
            ev_connected=np.zeros(0, dtype=bool),
            hp_on=np.zeros(0, dtype=bool),
            feasible=False,
            solver="heuristic-fallback",
            warnings=empty_notes,
        )

    notes: list[str] = list(warnings or [])
    if reason:
        notes.append(reason)

    dt_h = np.asarray([slot.duration_h for slot in data.slots], dtype=float)
    pv_w = _as_float_array(data.pv_w, count)
    baseload_w = _as_float_array(data.baseload_w, count)
    import_price = np.nan_to_num(
        np.asarray([price.import_eur_kwh for price in data.prices], dtype=float),
        nan=0.0,
        posinf=0.0,
        neginf=0.0,
    )
    export_price = np.nan_to_num(
        np.asarray([price.export_eur_kwh for price in data.prices], dtype=float),
        nan=0.0,
        posinf=0.0,
        neginf=0.0,
    )
    max_import, max_export = _limits(params)
    low_price = float(np.quantile(import_price, 0.30))
    high_price = float(np.quantile(import_price, 0.70))

    # --- EV en warmtepomp vooraf plannen -------------------------------
    ev_plan = _plan_ev(data, profile, import_price)
    notes.extend(ev_plan.warnings)
    hp_power_value, hp_on_value, hp_warnings = _schedule_heat_pump(data, profile, import_price)
    notes.extend(hp_warnings)
    ev_power_value = ev_plan.power_w.copy()

    # Zekeringbewaking vóór de simulatie: een vast last die de zekering al
    # overschrijdt, mag niet nog eens met EV of warmtepomp worden verhoogd.
    hp_limited = False
    for index in range(count):
        if baseload_w[index] + hp_power_value[index] > max_import + EPS:
            hp_power_value[index] = 0.0
            hp_on_value[index] = False
            hp_limited = True
    if hp_limited:
        notes.append("Warmtepomp uitgeschakeld in slots waar baseload + pomp de zekering zou overschrijden.")
    for index in range(count):
        headroom = max(0.0, max_import - baseload_w[index] - hp_power_value[index])
        if ev_power_value[index] > headroom + EPS:
            ev_power_value[index] = headroom
            if 0.0 < ev_power_value[index] < ev_plan.min_power_w:
                ev_power_value[index] = 0.0

    # --- accu-instellingen --------------------------------------------
    battery = data.battery
    use_battery = battery is not None and params.battery_enabled
    grid_charge_allowed = bool(
        params.battery_allow_grid_charge and params.battery_grid_charge_tax_ack
    )
    soc_pct_value: FloatArray | None = None
    battery_charge_value = np.zeros(count, dtype=float)
    battery_discharge_value = np.zeros(count, dtype=float)
    soc_kwh = 0.0
    eta_charge = 1.0
    eta_discharge = 1.0
    capacity = 0.0
    max_charge = 0.0
    max_discharge = 0.0
    soc_min_kwh = 0.0
    soc_max_kwh = 0.0
    floor_kwh = 0.0
    start_pct = 0.0
    if battery is not None:
        start_pct = _clamp(float(battery.soc_pct), 0.0, 100.0)
        capacity = max(0.1, float(battery.capacity_kwh))
        soc_min_pct = _clamp(float(params.battery_min_soc_pct), 0.0, 100.0)
        soc_max_pct = _clamp(float(params.battery_max_soc_pct), soc_min_pct, 100.0)
        reserve_pct = _clamp(float(params.battery_reserve_soc_pct), soc_min_pct, soc_max_pct)
        terminal_pct = reserve_pct
        if profile.terminal_soc_mode == "start":
            terminal_pct = max(terminal_pct, _clamp(start_pct, soc_min_pct, soc_max_pct))
        floor_pct = _clamp(terminal_pct, soc_min_pct, soc_max_pct)
        soc_min_kwh = soc_min_pct / 100.0 * capacity
        soc_max_kwh = soc_max_pct / 100.0 * capacity
        floor_kwh = floor_pct / 100.0 * capacity
        soc_kwh = _clamp(start_pct, soc_min_pct, soc_max_pct) / 100.0 * capacity
        if use_battery:
            efficiency = _clamp(float(battery.efficiency), 0.05, 1.0)
            eta_charge = float(np.sqrt(efficiency))
            eta_discharge = float(np.sqrt(efficiency))
            max_charge = max(0.0, float(battery.max_charge_w))
            max_discharge = max(0.0, float(battery.max_discharge_w))
        soc_pct_value = np.full(count, soc_kwh / capacity * 100.0)

    # --- simulatie per slot -------------------------------------------
    grid_import_value = np.zeros(count, dtype=float)
    grid_export_value = np.zeros(count, dtype=float)
    curtail_value = np.zeros(count, dtype=float)
    feasible = True
    fuse_note_added = False
    forced_export_note_added = False

    for index in range(count):
        dt_slot = dt_h[index]
        if dt_slot <= EPS:
            continue
        fixed_load = baseload_w[index] + hp_power_value[index]
        pv_slot = pv_w[index]

        # 1. PV eerst naar de vaste lasten.
        pv_to_fixed = min(pv_slot, fixed_load)
        deficit = max(0.0, fixed_load - pv_slot)
        surplus = pv_slot - pv_to_fixed

        # 2. PV-overschot naar de accu.
        charge_pv = 0.0
        if use_battery and surplus > EPS and max_charge > 0.0 and soc_kwh < soc_max_kwh - EPS:
            room_kwh = max(0.0, soc_max_kwh - soc_kwh)
            max_by_room = room_kwh / (eta_charge * dt_slot / 1000.0)
            charge_pv = min(surplus, max_charge, max_by_room)
            surplus -= charge_pv

        # 3. Daarna de EV uit het resterende PV-overschot en anders uit het net.
        ev_request = ev_power_value[index]
        ev_from_pv = min(ev_request, surplus)
        surplus -= ev_from_pv
        ev_from_grid = ev_request - ev_from_pv
        need = deficit + ev_from_grid

        # 4. Accu ontladen in dure slots.
        discharge = 0.0
        if (
            use_battery
            and max_discharge > 0.0
            and import_price[index] >= high_price - EPS
            and soc_kwh > floor_kwh + EPS
            and need > EPS
        ):
            deliverable_kwh = max(0.0, soc_kwh - floor_kwh) * eta_discharge
            max_by_energy = deliverable_kwh / (dt_slot / 1000.0)
            discharge = min(need, max_discharge, max_by_energy)
            need -= discharge

        # 5. Accu laden uit het net in goedkope slots (alleen met expliciete ack).
        charge_grid = 0.0
        if (
            use_battery
            and max_charge > 0.0
            and grid_charge_allowed
            and import_price[index] <= low_price + EPS
            and surplus <= EPS
            and discharge <= EPS
            and soc_kwh < soc_max_kwh - EPS
        ):
            room_kwh = max(0.0, soc_max_kwh - soc_kwh)
            max_by_room = room_kwh / (eta_charge * dt_slot / 1000.0)
            headroom = max(0.0, max_import - need)
            charge_grid = min(max_charge, max_by_room, headroom)
            need += charge_grid

        # 6. Zekeringbewaking en export/curtailment.
        if need > max_import + EPS:
            # Eerst de netlaadstroom terugregelen; daarna is de vaste last
            # blijkbaar groter dan de zekering.
            cut = min(charge_grid, need - max_import)
            charge_grid -= cut
            need -= cut
        if need > max_import + EPS:
            feasible = False
            if not fuse_note_added:
                notes.append(
                    "Vaste last overschrijdt de zekering; import is begrensd en niet alle vraag is gedekt."
                )
                fuse_note_added = True
        grid_import_value[index] = min(need, max_import)

        export = surplus
        if export > EPS:
            effective_export_price = (
                export_price[index] * profile.export_price_factor
                - profile.export_penalty_eur_kwh
            )
            if not params.allow_export:
                if not params.allow_curtailment:
                    notes.append(
                        "Export uitgeschakeld en curtailment niet toegestaan; PV-overschot geforceerd afgeregeld."
                    )
                    forced_export_note_added = True
                curtail_value[index] += export
                export = 0.0
            elif params.allow_curtailment and effective_export_price <= 0.0:
                curtail_value[index] += export
                export = 0.0
        if export > max_export + EPS:
            excess = export - max_export
            if params.allow_curtailment:
                curtail_value[index] += excess
                export = max_export
            else:
                feasible = False
                if not forced_export_note_added:
                    notes.append(
                        "Export overschrijdt de exportslimiet zonder curtailment; limiet is hard afgedwongen."
                    )
                    forced_export_note_added = True
                export = max_export
        grid_export_value[index] = export

        # 7. Accu-energie bijwerken.
        charge_total = charge_pv + charge_grid
        battery_charge_value[index] = charge_total
        battery_discharge_value[index] = discharge
        if use_battery:
            soc_kwh += (
                eta_charge * charge_total * dt_slot / 1000.0
                - discharge * dt_slot / 1000.0 / eta_discharge
            )
            soc_kwh = _clamp(soc_kwh, soc_min_kwh, soc_max_kwh)
        if soc_pct_value is not None:
            soc_pct_value[index] = soc_kwh / capacity * 100.0

    # --- EV-SoC en haalbaarheid ---------------------------------------
    ev_soc_value: FloatArray | None = None
    if ev_plan.active:
        ev_soc_kwh = ev_plan.initial_soc_kwh
        ev_soc_value = np.zeros(count, dtype=float)
        for index in range(count):
            ev_soc_kwh += ev_plan.efficiency * ev_power_value[index] * dt_h[index] / 1000.0
            ev_soc_kwh = _clamp(ev_soc_kwh, 0.0, ev_plan.capacity_kwh)
            ev_soc_value[index] = ev_soc_kwh / ev_plan.capacity_kwh * 100.0
        delivered_stored = ev_soc_kwh - ev_plan.initial_soc_kwh
        if (
            profile.ev_deadline_hard
            and ev_plan.required_stored_kwh > EPS
            and delivered_stored + 1e-5 < ev_plan.required_stored_kwh
        ):
            feasible = False
            notes.append(
                "EV-doel is niet haalbaar binnen de deadline; maximaal veilig laadplan geleverd."
            )
        elif ev_plan.required_stored_kwh > EPS and delivered_stored + 1e-5 < ev_plan.required_stored_kwh:
            notes.append("EV-doel is niet volledig gehaald; zacht doel.")
    elif data.ev is not None:
        ev_soc_value = np.full(count, _clamp(float(data.ev.soc_pct or 0.0), 0.0, 100.0))

    notes = list(dict.fromkeys(notes))
    return DispatchResult(
        grid_import_w=grid_import_value,
        grid_export_w=grid_export_value,
        battery_charge_w=battery_charge_value,
        battery_discharge_w=battery_discharge_value,
        ev_power_w=ev_power_value,
        hp_power_w=hp_power_value,
        curtail_w=curtail_value,
        ev_connected=ev_plan.connected & np.asarray(ev_plan.active, dtype=bool),
        hp_on=hp_on_value,
        soc_pct=soc_pct_value,
        ev_soc_pct=ev_soc_value,
        feasible=feasible,
        solver="heuristic-fallback",
        warnings=notes,
    )
