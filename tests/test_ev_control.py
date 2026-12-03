from __future__ import annotations

from datetime import datetime

from hems.config import DEFAULT_CONFIG
from hems.core.domain import BatteryState, EvState, HouseState, MeterReading
from hems.core.timeutil import UTC
from hems.runtime.ev_control import EvLoadpointPolicy, desired_phases


def _house(*, pv: float, baseload: float, net: float | None = None, battery: float = 0.0) -> HouseState:
    return HouseState(
        now=datetime.now(UTC),
        meter=MeterReading(
            power_import_w=max(0.0, net if net is not None else baseload - pv),
            power_export_w=max(0.0, -(net if net is not None else baseload - pv)),
        ),
        pv_power_w=pv,
        baseload_w=baseload,
        battery=BatteryState(soc_pct=50.0, power_w=battery) if battery else None,
        ev=EvState(connected=True, soc_pct=50.0, target_soc_pct=80.0, phases=3),
    )


def _config(mode: str):
    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.ev.enabled = True
    config.ev.mode = mode
    config.ev.min_current_a = 6.0
    config.ev.max_current_a = 16.0
    config.ev.phases = 3
    config.ev.voltage_v = 230.0
    config.grid.fuse_a = 25.0
    config.grid.safety_margin_a = 1.0
    config.grid.phases = 3
    config.grid.voltage_v = 230.0
    return config


def test_pv_mode_waits_for_surplus_then_tracks_it() -> None:
    policy = EvLoadpointPolicy()
    config = _config("pv")
    house = _house(pv=7000.0, baseload=1000.0)
    assert policy.decide(config=config, house=house, ev=house.ev).current_a == 0.0
    started = policy.decide(config=config, house=house, ev=house.ev)
    assert started.current_a == 6.0
    tracked = policy.decide(config=config, house=house, ev=house.ev)
    assert tracked.current_a == 8.0  # 6000 W / (230 * 3) = 8.7 A, ramp 2 A


def test_min_pv_always_uses_minimum_current() -> None:
    policy = EvLoadpointPolicy()
    config = _config("min_pv")
    house = _house(pv=0.0, baseload=500.0)
    decision = policy.decide(config=config, house=house, ev=house.ev)
    assert decision.current_a == 6.0
    assert "minimum" in decision.reason


def test_fast_uses_max_current_and_stops_at_target() -> None:
    policy = EvLoadpointPolicy()
    config = _config("fast")
    house = _house(pv=0.0, baseload=1000.0)
    assert policy.decide(config=config, house=house, ev=house.ev).current_a == 16.0
    house.ev = house.ev.model_copy(update={"soc_pct": 80.0})
    assert policy.decide(config=config, house=house, ev=house.ev).current_a == 0.0


def test_fuse_headroom_blocks_charging() -> None:
    policy = EvLoadpointPolicy()
    config = _config("fast")
    house = _house(pv=0.0, baseload=15000.0)
    decision = policy.decide(config=config, house=house, ev=house.ev)
    assert decision.current_a == 0.0
    assert "hoofdzekering" in decision.reason


def test_pv_priority_can_give_surplus_to_battery_first() -> None:
    house = _house(pv=7000.0, baseload=1000.0, battery=2000.0)
    ev_first = EvLoadpointPolicy()
    config = _config("pv")
    config.ev.pv_priority = "ev_first"
    first = ev_first.decide(config=config, house=house, ev=house.ev)
    second = ev_first.decide(config=config, house=house, ev=house.ev)
    assert first.current_a == 0.0
    assert second.current_a == 6.0

    battery_first = EvLoadpointPolicy()
    config.ev.pv_priority = "battery_first"
    for _ in range(2):
        decision = battery_first.decide(config=config, house=house, ev=house.ev)
    assert decision.current_a == 0.0



def test_auto_phase_selection_falls_back_to_one_phase() -> None:
    assert desired_phases("pv", 1000.0, 6.0, 230.0) == 1
    assert desired_phases("pv", 5000.0, 6.0, 230.0) == 3
    assert desired_phases("min_pv", 3000.0, 6.0, 230.0) == 1
    assert desired_phases("min_pv", 4200.0, 6.0, 230.0) == 3
    assert desired_phases("fast", 0.0, 6.0, 230.0) == 3
