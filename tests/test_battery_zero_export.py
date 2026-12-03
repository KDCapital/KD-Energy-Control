from __future__ import annotations

from hems.runtime.battery_zero_export import BatteryZeroExportPolicy


def _decide(policy: BatteryZeroExportPolicy, **overrides):
    values = {
        "enabled": True,
        "net_power_w": 300.0,
        "plan_power_w": 0.0,
        "soc_pct": 50.0,
        "reserve_pct": 10.0,
        "min_soc_pct": 5.0,
        "max_soc_pct": 100.0,
        "max_charge_w": 5000.0,
        "max_discharge_w": 5000.0,
        "deadband_w": 40.0,
        "gain": 0.8,
        "export_planned": False,
        "charge_planned": False,
    }
    values.update(overrides)
    return policy.decide(**values)


def test_zero_export_discharges_to_cover_import() -> None:
    decision = _decide(BatteryZeroExportPolicy())
    assert decision is not None
    assert decision.power_w < 0
    assert decision.power_w == -240.0


def test_zero_export_respects_deadband_and_plan() -> None:
    assert _decide(BatteryZeroExportPolicy(), net_power_w=20.0) is None
    assert _decide(BatteryZeroExportPolicy(), export_planned=True) is None
    assert _decide(BatteryZeroExportPolicy(), charge_planned=True) is None


def test_zero_export_stops_at_reserve_soc() -> None:
    decision = _decide(BatteryZeroExportPolicy(), soc_pct=10.2)
    assert decision is None or decision.power_w == 0.0
