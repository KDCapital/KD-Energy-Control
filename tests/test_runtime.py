from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from hems.config import APP_DEFAULT_CONFIG, DEFAULT_CONFIG, Settings
from hems.core.domain import (
    AssetConfig,
    AssetKind,
    AssetState,
    BatteryState,
    Capability,
    CommandAction,
    ControlCommand,
    ControlSource,
    ForecastPoint,
    ForecastSeries,
    MeterReading,
    OptimizationInput,
    OptimizationParams,
    Plan,
    PlanSlot,
    PriceSlot,
    TimeSlot,
)
from hems.core.forecasting.service import ForecastBundle
from hems.core.ledger import LedgerStore
from hems.core.timeutil import UTC, floor_to
from hems.runtime.engine import HemsRuntime
from hems.runtime.manager import AdapterManager
from hems.storage.database import Database


@pytest.mark.asyncio
async def test_runtime_produces_plan_with_simulator(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'runtime.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.optimizer.dry_run = True
    config.setup_completed = True
    config.optimizer.time_limit_s = 10.0
    # Maak de test tijdsonafhankelijk: een harde 80%-deadline kan 's ochtends
    # onhaalbaar zijn en dan terecht op de heuristische fallback uitkomen.
    config.ev.vehicles[0].target_soc_pct = 50.0
    config.ev.vehicles[0].deadline_hard = False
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


def test_safety_controller_reduces_battery_charge_when_ev_does_not_follow() -> None:
    from datetime import timedelta

    from hems.core.domain import EvState
    from hems.runtime.safety import SafetyController

    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.grid.fuse_a = 25
    config.grid.safety_margin_a = 1
    config.safety.ev_throttle_grace_s = 3.0
    if not any(asset.id == "battery" for asset in config.assets):
        config.assets.append(
            AssetConfig(
                id="battery",
                name="Batterij",
                kind=AssetKind.BATTERY,
                adapter="deye",
                capabilities=[Capability.SET_POWER],
            )
        )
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
    battery = AssetState(
        asset_id="battery",
        kind=AssetKind.BATTERY,
        online=True,
        power_w=5000.0,
        soc_pct=50.0,
    )
    controller.evaluate(meter, ev, None, [battery], now=now)
    _, commands = controller.evaluate(
        meter, ev, None, [battery], now=now + timedelta(seconds=4)
    )
    battery_commands = [
        command for command in commands if command.asset_id == "battery" and command.action is CommandAction.SET_POWER
    ]
    assert battery_commands
    assert battery_commands[0].value is not None and battery_commands[0].value < 5000.0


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


def test_effective_grid_limit_uses_provider_fuse() -> None:
    from hems.core.limits import effective_grid_limit_a
    from hems.runtime.safety import SafetyController

    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.grid.fuse_a = 25
    config.grid.safety_margin_a = 1
    assert effective_grid_limit_a(config) == 24

    controller = SafetyController(config)
    meter = MeterReading(
        ts=datetime.now(UTC),
        power_import_w=5000.0,
        current_l1_a=23.0,
        current_l2_a=10.0,
        current_l3_a=10.0,
        phases=3,
    )
    status, _ = controller.evaluate(meter, None, None, now=meter.ts)
    assert status.fuse_limit_a == 24
    assert status.effective_limit_a == 24


@pytest.mark.asyncio
async def test_read_only_battery_is_not_planned(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'gate-battery.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    battery_asset = next(asset for asset in config.assets if asset.kind is AssetKind.BATTERY)
    battery_asset.capabilities = [Capability.MEASURE_POWER, Capability.READ_SOC]
    runtime = HemsRuntime(settings, config, store)
    await runtime.adapters.start_all()
    try:
        await runtime.refresh_house(force=True)
        assert runtime.house.battery is not None
        params = runtime._optimizer_params(runtime.house.ev)
        assert params.battery_enabled is False
        runtime.house.battery = runtime.house.battery.model_copy(update={"online": False})
        params = runtime._optimizer_params(runtime.house.ev)
        assert params.battery_enabled is False
    finally:
        await runtime.adapters.stop_all()


@pytest.mark.asyncio
async def test_thermal_state_works_for_read_only_heat_pump(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'thermal.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.heat_pump.enabled = True
    config.assets.append(
        AssetConfig(
            id="heat_pump",
            name="Weheat",
            kind=AssetKind.HEAT_PUMP,
            adapter="ha_bridge_x",
            capabilities=[Capability.MEASURE_POWER, Capability.READ_TEMPERATURE],
        )
    )
    runtime = HemsRuntime(settings, config, store)
    state = AssetState(
        asset_id="heat_pump",
        kind=AssetKind.HEAT_PUMP,
        power_w=900.0,
        extra={
            "indoor_temp_c": 20.5,
            "outdoor_temp_c": 4.0,
            "buffer_temp_c": 38.0,
            "dhw_temp_c": 50.0,
            "setpoint_c": 21.0,
            "on": True,
        },
    )
    thermal = runtime._thermal_state([state])
    assert thermal is not None
    assert thermal.power_w == 900.0
    assert thermal.indoor_temp_c == 20.5
    assert thermal.outdoor_temp_c == 4.0

    # Alleen meten: de optimizer mag de pomp niet inplannen zonder schrijfcapability.
    params = runtime._optimizer_params(None)
    assert params.heat_pump_enabled is False



@pytest.mark.asyncio
async def test_quarter_dispatcher_applies_new_slot_without_waiting_for_mpc(
    tmp_path, monkeypatch
) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'dispatch.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.optimizer.dry_run = False
    runtime = HemsRuntime(settings, config, store)
    start = floor_to(datetime.now(UTC), 15)
    plan = Plan(
        plan_id="a" * 32,
        horizon_start=start,
        horizon_end=start + timedelta(minutes=30),
        slots=[
            PlanSlot(start=start, end=start + timedelta(minutes=15)),
            PlanSlot(
                start=start + timedelta(minutes=15),
                end=start + timedelta(minutes=30),
            ),
        ],
    )
    runtime.plan = plan
    applied: list[datetime] = []

    async def fake_apply(_plan: Plan, slot: PlanSlot, *, force: bool = False) -> None:
        applied.append(slot.start)

    monkeypatch.setattr(runtime, "_apply_slot", fake_apply)
    await runtime._dispatch_quarter(start + timedelta(seconds=5))
    await runtime._dispatch_quarter(start + timedelta(seconds=20))
    assert applied == [start]
    await runtime._dispatch_quarter(start + timedelta(minutes=16))
    assert applied == [start, start + timedelta(minutes=15)]



def test_dynamic_target_picks_most_expensive_window(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'target.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.battery.dynamic_target = True
    config.battery.target_window_h = 4.0
    config.battery.target_margin_pct = 15.0
    runtime = HemsRuntime(settings, config, store)
    start = floor_to(datetime.now(UTC), 15)
    slots = [
        TimeSlot(start=start + timedelta(minutes=15 * index), end=start + timedelta(minutes=15 * (index + 1)))
        for index in range(96)
    ]
    prices = [
        PriceSlot(
            start=slot.start,
            end=slot.end,
            import_eur_kwh=0.50 if 68 <= index < 84 else 0.10,
            export_eur_kwh=0.05,
        )
        for index, slot in enumerate(slots)
    ]
    data = OptimizationInput(
        now=start,
        slots=slots,
        prices=prices,
        pv_w=[0.0] * 96,
        baseload_w=[500.0] * 96,
        battery=BatteryState(soc_pct=50.0, capacity_kwh=10.0, efficiency=0.95),
        params=OptimizationParams(),
    )
    runtime._apply_dynamic_target(data)
    assert data.params.battery_target_index == 68
    assert data.params.battery_target_kwh > 3.0
    assert runtime._battery_target_info is not None
    assert runtime._battery_target_info["start_label"] == slots[68].start.astimezone(runtime.tz).strftime("%H:%M")



def test_safe_mode_blocks_all_adapter_writes() -> None:
    import asyncio

    manager = AdapterManager(DEFAULT_CONFIG.model_copy(deep=True))
    manager.set_safe_mode(True)
    result = asyncio.run(
        manager.apply(
            ControlCommand(
                asset_id="battery",
                action=CommandAction.SET_POWER,
                value=0.0,
                source=ControlSource.OPTIMIZER,
            )
        )
    )
    assert result.ok is False
    assert "Veilige modus" in result.message


def test_horizon_stops_at_last_known_price(tmp_path) -> None:
    from hems.core.domain import PriceSeries, PriceSource

    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'horizon.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    runtime = HemsRuntime(settings, DEFAULT_CONFIG.model_copy(deep=True), store)
    start = floor_to(datetime.now(UTC), 15)
    slots = []
    for index in range(96):
        slot_start = start + timedelta(minutes=15 * index)
        slots.append(
            PriceSlot(
                start=slot_start,
                end=slot_start + timedelta(minutes=15),
                import_eur_kwh=0.20,
                export_eur_kwh=0.05,
                source=PriceSource.EPEXPRIJZEN if index < 8 else PriceSource.FALLBACK,
            )
        )
    runtime.prices = PriceSeries(slots=slots)
    horizon = runtime._horizon_slots(start)
    assert len(horizon) == 8
    assert horizon[-1].end == slots[7].end
