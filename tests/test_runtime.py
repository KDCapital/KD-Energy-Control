from __future__ import annotations

from datetime import datetime

import pytest

from hems.config import DEFAULT_CONFIG, Settings
from hems.core.domain import (
    ForecastPoint,
    ForecastSeries,
    MeterReading,
    PriceSlot,
)
from hems.core.forecasting.service import ForecastBundle
from hems.core.ledger import LedgerStore
from hems.core.timeutil import UTC
from hems.runtime.engine import HemsRuntime
from hems.storage.database import Database


@pytest.mark.asyncio
async def test_runtime_produces_plan_with_simulator(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'runtime.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.optimizer.dry_run = True
    config.setup_completed = True
    config.optimizer.time_limit_s = 10.0
    runtime = HemsRuntime(settings, config, store)
    await runtime.adapters.start_all()
    try:
        await runtime.refresh_house(force=True)
        slots = runtime._horizon_slots(datetime.now(UTC))
        runtime.prices = __import__("hems.core.domain", fromlist=["PriceSeries"]).PriceSeries(
            slots=[
                PriceSlot(
                    start=slot.start,
                    end=slot.end,
                    import_eur_kwh=0.30 if slot.start.hour < 12 else 0.10,
                    export_eur_kwh=0.05,
                )
                for slot in slots
            ]
        )
        runtime.refresh_forecast = _fake_forecast  # type: ignore[method-assign]
        plan = await runtime.run_optimizer()
        assert plan is not None
        assert len(plan.slots) >= 96
        assert plan.solver == "cvxpy-HIGHS"
        assert plan.feasible is True
        assert plan.slots[0].start == slots[0].start
        assert store.latest_plan() is not None
        assert runtime.optimizer_status.last_run is not None
    finally:
        await runtime.adapters.stop_all()


async def _fake_forecast(slots):
    count = len(slots)
    starts = [slot.start for slot in slots]
    pv = [0.0] * count
    base = [400.0] * count
    pv_series = ForecastSeries(kind="pv", points=[ForecastPoint(ts=start, value=0.0) for start in starts], source="test")
    base_series = ForecastSeries(kind="baseload", points=[ForecastPoint(ts=start, value=400.0) for start in starts], source="test")
    return ForecastBundle(
        slots=starts,
        pv_w=pv,
        baseload_w=base,
        temperature_c=[10.0] * count,
        pv_series=pv_series,
        baseload_series=base_series,
        weather_source="test",
    )


def test_safety_controller_reduces_ev_current(tmp_path) -> None:
    from hems.core.domain import EvState
    from hems.runtime.safety import SafetyController

    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.grid.fuse_a = 25
    controller = SafetyController(config)
    now = datetime.now(UTC)
    meter = MeterReading(
        ts=now,
        power_import_w=8000.0,
        current_l1_a=30.0,
        current_l2_a=20.0,
        current_l3_a=20.0,
        phases=3,
    )
    ev = EvState(asset_id="ev_charger", connected=True, current_a=16.0, phases=3, soc_pct=50)
    status, commands = controller.evaluate(meter, ev, None, now=now)
    assert status.dlb_active is True
    assert commands
    assert commands[0].asset_id == "ev_charger"
    assert commands[0].value is not None and commands[0].value < 16.0


@pytest.mark.asyncio
async def test_optimizer_is_blocked_until_setup_completed(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'gate.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = False
    runtime = HemsRuntime(settings, config, store)
    result = await runtime.run_optimizer()
    assert result is None
    assert runtime.optimizer_status.feasible is False
    assert "Setup" in runtime.optimizer_status.error
    assert runtime.status().setup_required is True


def test_effective_grid_limit_uses_inverter_limit() -> None:
    from types import SimpleNamespace

    from hems.config import AdapterConfig
    from hems.core.limits import (
        effective_grid_limit_a,
        inverter_grid_limit_a,
        inverter_grid_limit_w,
    )
    from hems.core.optimizer.milp import _limits

    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.grid.fuse_a = 25
    config.grid.safety_margin_a = 1
    config.adapters = [
        AdapterConfig(
            id="deye", type="deye", enabled=True,
            options={
                "inverter_grid_fuse_a": 16,
                "inverter_grid_limit_a": 15,
                "inverter_load_fuse_a": 20,
                "inverter_load_limit_a": 18,
                "inverter_load_phases": 3,
            },
        )
    ]
    assert inverter_grid_limit_a(config) == 15
    assert effective_grid_limit_a(config) == 15
    assert inverter_grid_limit_w(config) == 15 * 3 * 230
    limits = _limits(
        SimpleNamespace(
            grid_phases=3,
            grid_voltage_v=230,
            grid_fuse_a=25,
            grid_safety_margin_a=1,
            inverter_grid_limit_w=15 * 3 * 230,
            max_grid_import_w=None,
            max_grid_export_w=None,
        )
    )
    assert limits.max_import_w == 15 * 3 * 230
    assert limits.max_export_w == 15 * 3 * 230


def test_safety_uses_effective_inverter_limit_per_phase() -> None:
    from hems.config import AdapterConfig
    from hems.runtime.safety import SafetyController

    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.grid.fuse_a = 25
    config.grid.safety_margin_a = 1
    config.adapters = [
        AdapterConfig(
            id="deye", type="deye", enabled=True,
            options={"inverter_grid_fuse_a": 16, "inverter_grid_limit_a": 15},
        )
    ]
    controller = SafetyController(config)
    meter = MeterReading(
        ts=datetime.now(UTC),
        power_import_w=5000.0,
        current_l1_a=16.0,
        current_l2_a=10.0,
        current_l3_a=10.0,
        phases=3,
    )
    status, _ = controller.evaluate(meter, None, None, now=meter.ts)
    assert status.effective_limit_a == 15
    assert status.fuse_limit_a == 24
    assert status.dlb_active is True
