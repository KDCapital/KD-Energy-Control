"""Orkestratie van de optimizer: MILP met heuristische fallback.

De engine is de enige plek die beleid kiest (MILP of heuristiek), fouten
afvangt en het uiteindelijke :class:`Plan` bouwt. Aanroepers krijgen nooit
een solver-exceptie te zien; bij problemen volgt een veilig plan met
waarschuwingen.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from time import perf_counter
from uuid import uuid4

import numpy as np

from hems.core.domain import (
    OptimizationInput,
    OptimizerStatus,
    Plan,
    PlanReason,
    PlanSlot,
    StrategyName,
)
from hems.core.optimizer.heuristic import heuristic_plan
from hems.core.optimizer.milp import solve_milp
from hems.core.optimizer.strategies import (
    DispatchResult,
    Strategy,
    get_strategy,
)
from hems.core.timeutil import UTC


def _q(value: float) -> float:
    """Rond af op zes decimalen en vermijd negatief nul."""
    rounded = round(float(value), 6)
    return 0.0 if rounded == 0.0 else rounded


def _nonneg(value: float) -> float:
    return max(0.0, float(value))


def _fuse_limits(data: OptimizationInput) -> tuple[float, float]:
    params = data.params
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


def _slot_reason(
    index: int,
    data: OptimizationInput,
    result: DispatchResult,
    strategy: StrategyName,
) -> PlanReason:
    """Kies een begrijpelijke reden voor de sturing in dit slot."""
    import_w = _nonneg(result.grid_import_w[index])
    export_w = _nonneg(result.grid_export_w[index])
    charge_w = _nonneg(result.battery_charge_w[index])
    discharge_w = _nonneg(result.battery_discharge_w[index])
    ev_w = _nonneg(result.ev_power_w[index])
    hp_w = _nonneg(result.hp_power_w[index])
    curtail_w = _nonneg(result.curtail_w[index])
    pv_w = float(data.pv_w[index]) if data.pv_w else 0.0
    baseload_w = float(data.baseload_w[index]) if data.baseload_w else 0.0

    if curtail_w > 1e-6 and export_w <= 1e-6:
        return PlanReason.CURTAIL
    if strategy == StrategyName.COMFORT and (ev_w > 1e-6 or hp_w > 1e-6):
        return PlanReason.COMFORT
    if strategy == StrategyName.PEAK_GUARD and discharge_w > 1e-6:
        return PlanReason.PEAK
    if charge_w > 1e-6:
        if import_w > 1e-6 and pv_w <= baseload_w + 1e-6:
            return PlanReason.GRID_CHARGE
        return PlanReason.SELF_CONSUMPTION
    if discharge_w > 1e-6:
        return PlanReason.PRICE
    if ev_w > 1e-6:
        if strategy == StrategyName.MAX_SELF_CONSUMPTION and pv_w > 0.0:
            return PlanReason.SELF_CONSUMPTION
        return PlanReason.PRICE
    if hp_w > 1e-6:
        return PlanReason.COMFORT if strategy == StrategyName.COMFORT else PlanReason.PRICE
    if export_w > 1e-6:
        if strategy == StrategyName.MAX_SELF_CONSUMPTION:
            return PlanReason.SELF_CONSUMPTION
        return PlanReason.PRICE
    soc = result.soc_pct[index] if result.soc_pct is not None else None
    if (
        soc is not None
        and data.battery is not None
        and soc <= float(data.params.battery_reserve_soc_pct) + 0.05
    ):
        return PlanReason.RESERVE
    return PlanReason.IDLE


def _build_plan(data: OptimizationInput, result: DispatchResult, solve_ms: float) -> Plan:
    """Zet een dispatch om naar het exacte domeinmodel ``Plan``."""
    params = data.params
    strategy = params.strategy
    max_import, max_export = _fuse_limits(data)
    voltage = max(1.0, float(params.ev_voltage_v))
    phases = max(1, int(params.ev_phases))
    degradation = max(0.0, float(params.battery_degradation_eur_kwh))
    plan_slots: list[PlanSlot] = []
    for index, (slot, price) in enumerate(zip(data.slots, data.prices, strict=True)):
        dt_h = slot.duration_h
        grid_import = _q(min(_nonneg(result.grid_import_w[index]), max_import))
        grid_export = _q(min(_nonneg(result.grid_export_w[index]), max_export))
        battery_charge = _q(_nonneg(result.battery_charge_w[index]))
        battery_discharge = _q(_nonneg(result.battery_discharge_w[index]))
        ev_power = _q(_nonneg(result.ev_power_w[index]))
        hp_power = _q(_nonneg(result.hp_power_w[index]))
        curtail = _q(min(_nonneg(result.curtail_w[index]), max(0.0, float(data.pv_w[index]) if data.pv_w else 0.0)))
        cost_eur = _q(
            dt_h
            * (
                grid_import / 1000.0 * price.import_eur_kwh
                - grid_export / 1000.0 * price.export_eur_kwh
                + degradation * battery_discharge / 1000.0
            )
        )
        soc_pct = None
        if result.soc_pct is not None:
            soc_pct = _q(_nonneg(result.soc_pct[index]))
        ev_soc_pct = None
        if result.ev_soc_pct is not None:
            ev_soc_pct = _q(_nonneg(result.ev_soc_pct[index]))
        ev_current = 0.0
        if ev_power > 0.0:
            ev_current = _q(ev_power / (voltage * phases))
        plan_slots.append(
            PlanSlot(
                start=slot.start,
                end=slot.end,
                grid_import_w=grid_import,
                grid_export_w=grid_export,
                battery_charge_w=battery_charge,
                battery_discharge_w=battery_discharge,
                ev_power_w=ev_power,
                ev_current_a=ev_current,
                ev_connected=bool(result.ev_connected[index]),
                hp_power_w=hp_power,
                hp_on=bool(result.hp_on[index]),
                curtail_w=curtail,
                soc_pct=soc_pct,
                ev_soc_pct=ev_soc_pct,
                baseload_w=_q(_nonneg(data.baseload_w[index]) if data.baseload_w else 0.0),
                pv_w=_q(_nonneg(data.pv_w[index]) if data.pv_w else 0.0),
                price_import_eur_kwh=_q(float(price.import_eur_kwh)),
                price_export_eur_kwh=_q(float(price.export_eur_kwh)),
                cost_eur=cost_eur,
                reason=_slot_reason(index, data, result, strategy),
            )
        )
    return Plan(
        plan_id=uuid4().hex,
        created_at=datetime.now(UTC),
        strategy=strategy,
        horizon_start=data.slots[0].start,
        horizon_end=data.slots[-1].end,
        slots=plan_slots,
        objective_eur=_q(sum(slot.cost_eur for slot in plan_slots)),
        solver=result.solver,
        solve_ms=_q(solve_ms),
        feasible=bool(result.feasible),
        warnings=list(dict.fromkeys(result.warnings)),
    )


def _empty_plan(data: OptimizationInput, message: str = "Lege horizon: geen slots om te optimaliseren.") -> Plan:
    now = data.now
    return Plan(
        plan_id=uuid4().hex,
        created_at=datetime.now(UTC),
        strategy=data.params.strategy,
        horizon_start=now,
        horizon_end=now,
        slots=[],
        objective_eur=0.0,
        solver="none",
        solve_ms=0.0,
        feasible=False,
        warnings=[message],
    )


def _emergency_result(data: OptimizationInput, message: str) -> DispatchResult:
    """Laatste veilige redmiddel: geen flexibiliteit, import begrensd."""
    count = len(data.slots)
    max_import, _max_export = _fuse_limits(data)
    zeros = np.zeros(count, dtype=float)
    grid_import = np.minimum(
        np.asarray(data.baseload_w if data.baseload_w else [0.0] * count, dtype=float),
        max_import,
    )
    soc = None
    if data.battery is not None:
        soc = np.full(count, max(0.0, min(100.0, float(data.battery.soc_pct))))
    ev_soc = None
    if data.ev is not None:
        ev_soc = np.full(count, max(0.0, min(100.0, float(data.ev.soc_pct or 0.0))))
    return DispatchResult(
        grid_import_w=np.maximum(0.0, grid_import),
        grid_export_w=zeros.copy(),
        battery_charge_w=zeros.copy(),
        battery_discharge_w=zeros.copy(),
        ev_power_w=zeros.copy(),
        hp_power_w=zeros.copy(),
        curtail_w=zeros.copy(),
        ev_connected=np.zeros(count, dtype=bool),
        hp_on=np.zeros(count, dtype=bool),
        soc_pct=soc,
        ev_soc_pct=ev_soc,
        feasible=False,
        solver="emergency-fallback",
        warnings=[message],
    )


class OptimizerEngine:
    """Kies en voer de optimizer uit; nooit een exception naar de aanroeper."""

    def __init__(self, strategy: Strategy | None = None) -> None:
        self._strategy = strategy

    def _dispatch(self, data: OptimizationInput, strategy: Strategy) -> DispatchResult:
        if not data.params.use_milp:
            return heuristic_plan(
                data,
                strategy,
                reason="MILP uitgeschakeld (use_milp=False); deterministische heuristiek gebruikt.",
            )
        try:
            return solve_milp(data, strategy)
        except Exception as exc:
            reason = (
                f"MILP niet bruikbaar ({type(exc).__name__}: {exc}); "
                "heuristische fallback met veilig plan."
            )
            result = heuristic_plan(data, strategy, reason=reason)
            result.solver = "heuristic-fallback"
            return result

    def optimize(self, data: OptimizationInput) -> Plan:
        """Optimaliseer één horizon en geef altijd een ``Plan`` terug."""
        started = perf_counter()
        if not data.slots:
            return _empty_plan(data)
        strategy = self._strategy or get_strategy(data.params.strategy)
        try:
            result = self._dispatch(data, strategy)
        except Exception as exc:
            try:
                result = heuristic_plan(
                    data,
                    strategy,
                    reason=(
                        f"Onverwachte optimizerfout ({type(exc).__name__}: {exc}); "
                        "heuristische fallback gebruikt."
                    ),
                )
            except Exception as exc_fallback:
                result = _emergency_result(
                    data,
                    f"Ook de heuristiek faalde ({type(exc_fallback).__name__}: {exc_fallback}); "
                    "veilig noodplan zonder flexibiliteit.",
                )
        solve_ms = (perf_counter() - started) * 1000.0
        try:
            return _build_plan(data, result, solve_ms)
        except Exception as exc:
            try:
                emergency = _emergency_result(data, f"Planbouw faalde ({type(exc).__name__}: {exc}).")
                return _build_plan(data, emergency, solve_ms)
            except Exception as exc_emergency:
                return _empty_plan(
                    data,
                    f"Geen bruikbaar plan ({type(exc_emergency).__name__}: {exc_emergency}).",
                )

    async def optimize_async(self, data: OptimizationInput) -> Plan:
        """Asynchrone variant die het rekenwerk in een thread uitvoert."""
        return await asyncio.to_thread(self.optimize, data)

    def status(self, plan: Plan) -> OptimizerStatus:
        """Bouw een compacte statusregel voor de runtime/API."""
        return OptimizerStatus(
            last_run=plan.created_at,
            last_solve_ms=plan.solve_ms,
            solver=plan.solver,
            feasible=plan.feasible,
            objective_eur=plan.objective_eur,
            strategy=plan.strategy,
            error="; ".join(plan.warnings),
            dry_run=True,
        )


def optimize(data: OptimizationInput) -> Plan:
    """Modulefunctie met een nieuwe engine; de verwachte publieke ingang."""
    return OptimizerEngine().optimize(data)


async def optimize_async(data: OptimizationInput) -> Plan:
    """Async-wrapper rond :func:`optimize` via ``asyncio.to_thread``."""
    return await asyncio.to_thread(optimize, data)
