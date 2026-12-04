"""Tests voor de MILP/MPC-optimizer.

Alle tests zijn offline en gebruiken uitsluitend synthetische invoer. De
helper bouwt een volledige Nederlandse kwartierdag (92, 96 of 100 slots)
met een PV-bel, baseload en goedkope nacht / dure avondprijzen.
"""

from __future__ import annotations

import asyncio
import math
from datetime import date, timedelta

import pytest

from hems.core.domain import (
    BatteryState,
    EvState,
    OptimizationInput,
    OptimizationParams,
    Plan,
    PlanSlot,
    PriceSlot,
    StrategyName,
    ThermalState,
    TimeSlot,
)
from hems.core.optimizer import (
    OptimizerEngine,
    optimize,
    optimize_async,
)
from hems.core.timeutil import local_day_quarters, to_local

THERMAL_CAPACITY_WH_PER_K = 4000.0
THERMAL_TAU_H = 96.0


def _build_case(
    *,
    day: date = date(2026, 6, 15),
    strategy: StrategyName = StrategyName.COST_MINIMIZATION,
    use_milp: bool = True,
    battery: bool = True,
    ev: bool = False,
    ev_soc: float = 30.0,
    ev_target: float = 80.0,
    ev_departure_index: int = 72,
    pv_scale: float = 1.0,
    export_price: float = 0.06,
    self_weight: float = 0.0,
    peak_penalty: float = 0.0,
    heat_pump: bool = False,
) -> OptimizationInput:
    """Bouw een realistische kwartierhorizon voor één lokale kalenderdag."""
    starts = local_day_quarters(day)
    slots = [TimeSlot(start=start, end=start + timedelta(minutes=15)) for start in starts]
    prices: list[PriceSlot] = []
    pv_w: list[float] = []
    baseload_w: list[float] = []
    for start in starts:
        local = to_local(start)
        hour = local.hour + local.minute / 60.0
        if hour < 7.0:
            import_price = 0.10
        elif 17.0 <= hour < 22.0:
            import_price = 0.35
        else:
            import_price = 0.22
        prices.append(
            PriceSlot(
                start=start,
                end=start + timedelta(minutes=15),
                import_eur_kwh=import_price,
                export_eur_kwh=export_price,
            )
        )
        if 7.0 <= hour < 19.0:
            pv_w.append(max(0.0, pv_scale * 5000.0 * math.sin(math.pi * (hour - 7.0) / 12.0)))
        else:
            pv_w.append(0.0)
        baseload_w.append(300.0 + (300.0 if 7.0 <= hour < 9.0 or 17.0 <= hour < 22.0 else 0.0))

    departure_index = min(max(ev_departure_index, 0), len(starts) - 1)
    params = OptimizationParams(
        strategy=strategy,
        use_milp=use_milp,
        self_consumption_weight_eur_kwh=self_weight,
        peak_penalty_eur_kw=peak_penalty,
        heat_pump_enabled=heat_pump,
        heat_pump_max_w=3000.0,
        heat_pump_min_w=800.0,
        heat_pump_min_run_slots=1,
        heat_pump_min_off_slots=1,
    )
    return OptimizationInput(
        now=starts[0],
        slots=slots,
        prices=prices,
        pv_w=pv_w,
        baseload_w=baseload_w,
        battery=(
            BatteryState(
                soc_pct=50.0,
                capacity_kwh=10.0,
                max_charge_w=5000.0,
                max_discharge_w=5000.0,
                efficiency=0.95,
            )
            if battery
            else None
        ),
        ev=(
            EvState(
                connected=True,
                soc_pct=ev_soc,
                target_soc_pct=ev_target,
                departure=starts[departure_index],
                battery_capacity_kwh=60.0,
            )
            if ev
            else None
        ),
        thermal=(
            ThermalState(
                indoor_temp_c=20.0,
                outdoor_temp_c=8.0,
                setpoint_c=20.0,
            )
            if heat_pump
            else None
        ),
        params=params,
    )


def _fuse_limit(data: OptimizationInput) -> float:
    params = data.params
    return (
        max(0.0, params.grid_fuse_a - params.grid_safety_margin_a)
        * params.grid_phases
        * params.grid_voltage_v
    )


def _assert_valid_plan(plan: Plan, data: OptimizationInput) -> None:
    """Controleer de harde contracten van ``Plan`` en ``PlanSlot``."""
    assert isinstance(plan, Plan)
    assert len(plan.plan_id) == 32
    int(plan.plan_id, 16)
    assert plan.created_at.tzinfo is not None
    assert plan.horizon_start == data.slots[0].start
    assert plan.horizon_end == data.slots[-1].end
    assert plan.strategy == data.params.strategy
    assert plan.solve_ms >= 0.0
    assert len(plan.slots) == len(data.slots)
    assert len(plan.warnings) == len(set(plan.warnings))

    fuse = _fuse_limit(data)
    max_export = fuse
    if data.params.max_grid_export_w is not None:
        max_export = min(max_export, data.params.max_grid_export_w)
    min_ev_power = (
        data.params.ev_min_current_a * data.params.ev_voltage_v * data.params.ev_phases
    )
    degradation = max(0.0, data.params.battery_degradation_eur_kwh)

    for index, (slot, price, planned) in enumerate(
        zip(data.slots, data.prices, plan.slots, strict=True)
    ):
        assert isinstance(planned, PlanSlot)
        assert planned.start == slot.start
        assert planned.end == slot.end
        flows = (
            planned.grid_import_w,
            planned.grid_export_w,
            planned.battery_charge_w,
            planned.battery_discharge_w,
            planned.ev_power_w,
            planned.hp_power_w,
            planned.curtail_w,
        )
        assert all(math.isfinite(value) and value >= 0.0 for value in flows)
        assert planned.grid_import_w <= fuse + 1e-6
        assert planned.grid_export_w <= max_export + 1e-6
        pv = data.pv_w[index] if data.pv_w else 0.0
        assert planned.curtail_w <= pv + 1e-6
        assert min(planned.grid_import_w, planned.grid_export_w) <= 1e-6
        assert min(planned.battery_charge_w, planned.battery_discharge_w) <= 1e-6
        if planned.ev_power_w > 0.0:
            assert planned.ev_power_w >= min_ev_power - 1e-6
        if planned.ev_current_a > 0.0:
            assert planned.ev_current_a >= data.params.ev_min_current_a - 1e-6

        expected_cost = round(
            slot.duration_h
            * (
                planned.grid_import_w / 1000.0 * planned.price_import_eur_kwh
                - planned.grid_export_w / 1000.0 * planned.price_export_eur_kwh
                + degradation * planned.battery_discharge_w / 1000.0
            ),
            6,
        )
        assert planned.cost_eur == pytest.approx(expected_cost, abs=1e-6)
        assert planned.price_import_eur_kwh == pytest.approx(price.import_eur_kwh, abs=1e-6)
        assert planned.price_export_eur_kwh == pytest.approx(price.export_eur_kwh, abs=1e-6)

        left = (
            planned.grid_import_w
            - planned.grid_export_w
            + (pv - planned.curtail_w)
            + planned.battery_discharge_w
        )
        right = (
            planned.baseload_w
            + planned.ev_power_w
            + planned.hp_power_w
            + planned.battery_charge_w
        )
        assert left == pytest.approx(right, abs=1e-3)

        if data.battery is not None and planned.soc_pct is not None:
            assert data.params.battery_min_soc_pct - 1e-6 <= planned.soc_pct
            assert planned.soc_pct <= data.params.battery_max_soc_pct + 1e-6

    assert plan.objective_eur == pytest.approx(
        round(sum(slot.cost_eur for slot in plan.slots), 6), abs=1e-9
    )


def test_battery_arbitrage_saves_cost_and_respects_limits() -> None:
    no_battery = _build_case(battery=False, pv_scale=0.0)
    with_battery = _build_case(battery=True, pv_scale=0.0)
    with_battery.params.battery_allow_grid_charge = True
    with_battery.params.battery_grid_charge_tax_ack = True

    plan_without = optimize(no_battery)
    plan_with = optimize(with_battery)

    assert plan_without.solver == "cvxpy-HIGHS"
    assert plan_with.solver == "cvxpy-HIGHS"
    assert plan_with.objective_eur < plan_without.objective_eur - 0.05
    _assert_valid_plan(plan_without, no_battery)
    _assert_valid_plan(plan_with, with_battery)

    soc_values = [slot.soc_pct for slot in plan_with.slots if slot.soc_pct is not None]
    assert soc_values
    assert min(soc_values) >= with_battery.params.battery_min_soc_pct - 1e-6
    assert max(soc_values) <= with_battery.params.battery_max_soc_pct + 1e-6
    assert any(slot.battery_charge_w > 0.0 for slot in plan_with.slots)
    assert any(slot.battery_discharge_w > 0.0 for slot in plan_with.slots)


def test_battery_export_can_be_disabled() -> None:
    data = _build_case(battery=True, pv_scale=0.0, export_price=0.50)
    with_export = optimize(data)
    assert any(slot.grid_export_w > 0.0 for slot in with_export.slots)

    data.params.battery_allow_export = False
    without_export = optimize(data)
    _assert_valid_plan(without_export, data)
    assert all(slot.grid_export_w == 0.0 for slot in without_export.slots)


def test_dynamic_target_is_reached_and_respects_max_charge_price() -> None:
    data = _build_case(battery=True, pv_scale=0.0, export_price=0.06)
    data.params.battery_allow_grid_charge = True
    data.params.battery_grid_charge_tax_ack = True
    data.params.battery_target_kwh = 8.0
    data.params.battery_target_index = 68
    data.params.battery_target_penalty_eur_kwh = 0.5
    plan = optimize(data)
    _assert_valid_plan(plan, data)
    assert plan.feasible
    assert plan.slots[67].soc_pct is not None
    assert plan.slots[67].soc_pct >= 79.0

    limited = _build_case(battery=True, pv_scale=0.0, export_price=0.06)
    limited.params.battery_allow_grid_charge = True
    limited.params.battery_grid_charge_tax_ack = True
    limited.params.battery_target_kwh = 8.0
    limited.params.battery_target_index = 68
    limited.params.battery_max_charge_price_eur_kwh = 0.05
    plan_limited = optimize(limited)
    _assert_valid_plan(plan_limited, limited)
    assert plan_limited.slots[67].soc_pct is not None
    assert plan_limited.slots[67].soc_pct < 79.0


def test_target_price_cap_blocks_expensive_grid_charge() -> None:
    data = _build_case(battery=True, pv_scale=0.0, export_price=0.06)
    data.params.battery_allow_grid_charge = True
    data.params.battery_grid_charge_tax_ack = True
    data.params.battery_target_kwh = 8.0
    data.params.battery_target_index = 68
    data.params.battery_target_penalty_eur_kwh = 0.5
    data.params.battery_target_max_price_eur_kwh = 0.12
    plan = optimize(data)
    _assert_valid_plan(plan, data)
    for slot, price in zip(plan.slots, data.prices, strict=True):
        if price.import_eur_kwh > 0.12 + 1e-9:
            assert slot.battery_charge_w == 0.0


def test_max_self_consumption_never_exports_battery() -> None:
    data = _build_case(battery=True, pv_scale=0.0, export_price=0.50, strategy=StrategyName.MAX_SELF_CONSUMPTION)
    plan = optimize(data)
    assert plan.feasible
    assert all(slot.grid_export_w == 0.0 for slot in plan.slots)


def test_ev_min_power_and_deadline_target() -> None:
    data = _build_case(ev=True)
    plan = optimize(data)
    _assert_valid_plan(plan, data)

    assert plan.solver == "cvxpy-HIGHS"
    assert plan.feasible
    min_power = data.params.ev_min_current_a * data.params.ev_voltage_v * data.params.ev_phases
    for slot in plan.slots:
        assert slot.ev_power_w == 0.0 or slot.ev_power_w >= min_power - 1e-6

    # Vertrek op de start van slot 72: alle voorgaande slots zijn verbonden.
    assert plan.slots[72].ev_power_w == 0.0
    assert plan.slots[71].ev_soc_pct is not None
    assert plan.slots[71].ev_soc_pct >= data.params.ev_target_soc_pct - 1e-3
    assert sum(slot.ev_connected for slot in plan.slots) == 72


def test_unreachable_ev_deadline_falls_back_safely() -> None:
    data = _build_case(ev=True, ev_soc=10.0, ev_target=100.0, ev_departure_index=4)
    plan = optimize(data)

    assert plan.solver == "heuristic-fallback"
    assert not plan.feasible
    assert plan.warnings
    assert any("EV" in warning or "MILP" in warning for warning in plan.warnings)
    _assert_valid_plan(plan, data)
    assert max(slot.grid_import_w for slot in plan.slots) <= _fuse_limit(data) + 1e-6


def test_self_consumption_exports_less_than_cost_minimization() -> None:
    cost_data = _build_case(
        strategy=StrategyName.COST_MINIMIZATION,
        export_price=0.01,
        battery=True,
    )
    self_data = _build_case(
        strategy=StrategyName.MAX_SELF_CONSUMPTION,
        export_price=0.01,
        battery=True,
    )
    cost_plan = optimize(cost_data)
    self_plan = optimize(self_data)
    _assert_valid_plan(cost_plan, cost_data)
    _assert_valid_plan(self_plan, self_data)

    cost_export = sum(slot.grid_export_w * slot.duration_h for slot in cost_plan.slots)
    self_export = sum(slot.grid_export_w * slot.duration_h for slot in self_plan.slots)
    assert cost_export > 0.0
    assert self_export < cost_export


def test_peak_guard_respects_fuse() -> None:
    data = _build_case(
        strategy=StrategyName.PEAK_GUARD,
        battery=True,
        ev=True,
        pv_scale=0.0,
    )
    plan = optimize(data)
    _assert_valid_plan(plan, data)
    assert plan.feasible
    assert max(slot.grid_import_w for slot in plan.slots) <= _fuse_limit(data) + 1e-6


def test_dst_days_produce_complete_plans() -> None:
    for day, expected_slots in ((date(2026, 3, 29), 92), (date(2026, 10, 25), 100)):
        data = _build_case(day=day, battery=True, ev=False)
        assert len(data.slots) == expected_slots
        plan = optimize(data)
        assert len(plan.slots) == expected_slots
        _assert_valid_plan(plan, data)
        assert plan.feasible


def test_heuristic_fallback_when_milp_disabled() -> None:
    data = _build_case(use_milp=False, battery=True, ev=True)
    plan = optimize(data)

    assert plan.solver == "heuristic-fallback"
    assert plan.feasible
    assert any("MILP uitgeschakeld" in warning for warning in plan.warnings)
    _assert_valid_plan(plan, data)
    assert plan.slots[71].ev_soc_pct is not None
    assert plan.slots[71].ev_soc_pct >= data.params.ev_target_soc_pct - 1e-3


def test_infeasible_milp_returns_safe_plan() -> None:
    data = _build_case(ev=True, battery=False, ev_soc=0.0, ev_target=100.0, ev_departure_index=2)
    plan = optimize(data)

    assert plan.solver == "heuristic-fallback"
    assert plan.warnings
    _assert_valid_plan(plan, data)
    assert len(plan.slots) == len(data.slots)
    assert max(slot.grid_import_w for slot in plan.slots) <= _fuse_limit(data) + 1e-6


def test_heat_pump_bounds_and_temperature_band() -> None:
    data = _build_case(strategy=StrategyName.COMFORT, battery=True, heat_pump=True)
    plan = optimize(data)
    _assert_valid_plan(plan, data)
    assert plan.feasible
    assert any(slot.hp_on for slot in plan.slots)

    min_hp = data.params.heat_pump_min_w
    max_hp = data.params.heat_pump_max_w
    temperature = 20.0
    for slot in plan.slots:
        if slot.hp_power_w > 0.0:
            assert min_hp - 1e-6 <= slot.hp_power_w <= max_hp + 1e-6
        assert slot.hp_on == (slot.hp_power_w > 0.0)
        temperature += (
            slot.duration_h / THERMAL_TAU_H * (8.0 - temperature)
            + slot.duration_h * slot.hp_power_w / THERMAL_CAPACITY_WH_PER_K
        )
        assert data.thermal is not None
        assert (
            data.thermal.setpoint_c - data.params.comfort_band_c - 1e-3
            <= temperature
            <= data.thermal.setpoint_c + data.params.comfort_band_c + 1e-3
        )


def test_engine_module_api_and_async() -> None:
    data = _build_case(ev=False)
    plan_direct = optimize(data)
    plan_engine = OptimizerEngine().optimize(data)
    plan_async = asyncio.run(optimize_async(data))

    for plan in (plan_direct, plan_engine, plan_async):
        _assert_valid_plan(plan, data)
        assert plan.feasible
    assert len({plan_direct.plan_id, plan_engine.plan_id, plan_async.plan_id}) == 3
