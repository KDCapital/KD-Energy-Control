from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

from hems.config import APP_DEFAULT_CONFIG
from hems.core.domain import PlanSlot, StrategyName
from hems.core.timeutil import UTC
from hems.runtime.engine import HemsRuntime


def _runtime(floor: float):
    runtime = HemsRuntime.__new__(HemsRuntime)
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.ev.battery_discharge_floor_pct = floor
    runtime.config = config
    return runtime


def _slot(**kwargs) -> PlanSlot:
    start = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    return PlanSlot(start=start, end=start + timedelta(minutes=15), **kwargs)


def test_deye_native_hold_when_ev_would_cross_floor() -> None:
    runtime = _runtime(70)
    runtime.house = SimpleNamespace(
        battery=SimpleNamespace(soc_pct=65.0),
        ev=SimpleNamespace(connected=True, charging=True),
    )
    mode, payload = runtime._native_battery_request(_slot(ev_power_w=5000))
    assert mode == 2
    assert payload == {}


def test_deye_native_allows_ev_above_floor() -> None:
    runtime = _runtime(70)
    runtime.house = SimpleNamespace(
        battery=SimpleNamespace(soc_pct=80.0),
        ev=SimpleNamespace(connected=True, charging=True),
    )
    mode, payload = runtime._native_battery_request(_slot(ev_power_w=5000))
    assert mode == 1
    assert payload == {}


def test_deye_native_charge_when_plan_uses_grid() -> None:
    runtime = _runtime(70)
    runtime.house = SimpleNamespace(
        battery=SimpleNamespace(soc_pct=40.0),
        ev=None,
    )
    mode, payload = runtime._native_battery_request(
        _slot(battery_charge_w=2000, grid_import_w=2500, soc_pct=55.0)
    )
    assert mode == 3
    assert payload["target_soc"] == 55.0
    assert payload["charge_power_w"] == 2000


def test_deye_native_tou_discharge_window() -> None:
    runtime = _runtime(70)
    runtime.config.battery.reserve_soc_pct = 15
    runtime.house = SimpleNamespace(
        battery=SimpleNamespace(soc_pct=80.0),
        ev=None,
    )
    start = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    slots = [
        PlanSlot(start=start, end=start + timedelta(minutes=15), battery_discharge_w=2000, grid_export_w=1500, price_export_eur_kwh=0.2),
        PlanSlot(start=start + timedelta(minutes=15), end=start + timedelta(minutes=30), battery_discharge_w=2500, grid_export_w=2000, price_export_eur_kwh=0.2),
        PlanSlot(start=start + timedelta(minutes=30), end=start + timedelta(minutes=45), battery_discharge_w=0, grid_export_w=0, price_export_eur_kwh=0.2),
    ]
    plan = SimpleNamespace(strategy=StrategyName.COST_MINIMIZATION, slots=slots)
    mode, payload = runtime._native_battery_request(slots[0], plan)
    assert mode == 4
    assert payload["end"] == slots[1].end.isoformat()
    assert payload["power_w"] == 2500
    assert payload["floor_soc"] == 15
