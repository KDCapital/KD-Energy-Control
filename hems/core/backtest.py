"""Perfect-optimization backtest op historische grootboekdata.

De benchmark herspeelt een periode met de werkelijke PV-productie, baseload en
kwartierprijzen. De EV en warmtepomp worden als vaste last meegenomen (hun
werkelijke gedrag), terwijl de batterij met volledige voorkennis optimaal wordt
ingezet. Zo ontstaat een bovengrens van de haalbare besparing.
"""

from __future__ import annotations

import logging
from datetime import datetime

from ..config import HemsConfig
from .domain import (
    BacktestResult,
    BatteryState,
    OptimizationInput,
    OptimizationParams,
    PriceSlot,
    TimeSlot,
)
from .ledger.store import LedgerStore
from .optimizer import optimize
from .pricing.engine import TariffEngine
from .timeutil import ensure_utc, floor_to

logger = logging.getLogger(__name__)


def run_backtest(store: LedgerStore, config: HemsConfig, start: datetime, end: datetime) -> BacktestResult:
    start, end = floor_to(ensure_utc(start), 15), floor_to(ensure_utc(end), 15)
    rows = store.energy_intervals(start, end)
    if not rows:
        return BacktestResult(
            period_start=start,
            period_end=end,
            notes=["Geen afgesloten kwartierintervallen in deze periode."],
        )
    slots: list[TimeSlot] = []
    prices: list[PriceSlot] = []
    pv_w: list[float] = []
    fixed_load_w: list[float] = []
    actual_cost = 0.0
    engine = TariffEngine(config)
    for row in rows:
        slot_start = ensure_utc(datetime.fromisoformat(str(row["interval_start"]).replace("Z", "+00:00")))
        slot_end = ensure_utc(datetime.fromisoformat(str(row["interval_end"]).replace("Z", "+00:00")))
        price = store.price_at(slot_start + (slot_end - slot_start) / 2)
        if price is None:
            price = engine.price_for(slot_start, slot_end, max(0.0, config.tariffs.fixed_import_eur_kwh / 1.21))
        slots.append(TimeSlot(start=slot_start, end=slot_end))
        prices.append(price)
        pv_w.append(max(0.0, float(row["solar_kwh"]) * 4.0 * 1000.0))
        fixed_load_w.append(
            max(0.0, (float(row["baseload_kwh"]) + float(row["ev_kwh"]) + float(row["heat_pump_kwh"])) * 4.0 * 1000.0)
        )
        actual_cost += float(row["cost_eur"])

    params = OptimizationParams(
        strategy=config.optimizer.strategy,
        battery_enabled=config.battery.enabled,
        battery_degradation_eur_kwh=config.battery.degradation_cost_eur_kwh,
        ev_enabled=False,
        heat_pump_enabled=False,
        grid_fuse_a=config.grid.fuse_a,
        grid_phases=config.grid.phases,
        grid_voltage_v=config.grid.voltage_v,
        time_limit_s=max(10.0, config.optimizer.time_limit_s),
        use_milp=config.optimizer.use_milp,
    )
    data = OptimizationInput(
        slots=slots,
        prices=prices,
        pv_w=pv_w,
        baseload_w=fixed_load_w,
        battery=BatteryState(
            soc_pct=50.0,
            capacity_kwh=config.battery.capacity_kwh,
            max_charge_w=config.battery.max_charge_w,
            max_discharge_w=config.battery.max_discharge_w,
            efficiency=config.battery.efficiency,
            reserve_soc_pct=config.battery.reserve_soc_pct,
        ),
        params=params,
    )
    try:
        plan = optimize(data)
        optimized = plan.objective_eur
        solver = plan.solver
        notes = [
            "Benchmark met volledige voorkennis; EV en warmtepomp zijn als vaste last meegenomen.",
            f"Batterij start op 50% SoC en heeft {config.battery.capacity_kwh:.1f} kWh capaciteit.",
        ]
        if not plan.feasible:
            notes.extend(plan.warnings[:3])
    except Exception as exc:  # pragma: no cover - solver-omgeving
        logger.exception("Backtest-optimalisatie mislukt")
        optimized = actual_cost
        solver = "mislukt"
        notes = [f"Optimalisatie mislukt: {exc}"]
    savings = actual_cost - optimized
    result = BacktestResult(
        period_start=start,
        period_end=end,
        actual_cost_eur=round(actual_cost, 6),
        optimized_cost_eur=round(optimized, 6),
        savings_eur=round(savings, 6),
        savings_pct=round((savings / actual_cost * 100.0) if actual_cost else 0.0, 2),
        actual_import_kwh=round(sum(float(row["grid_import_kwh"]) for row in rows), 6),
        optimized_import_kwh=round(sum(float(slot.grid_import_w) for slot in plan.slots) * 0.25 / 1000.0, 6),
        actual_export_kwh=round(sum(float(row["grid_export_kwh"]) for row in rows), 6),
        optimized_export_kwh=round(sum(float(slot.grid_export_w) for slot in plan.slots) * 0.25 / 1000.0, 6),
        slots=len(slots),
        solver=solver,
        notes=notes,
    )
    return result


__all__ = ["run_backtest"]
