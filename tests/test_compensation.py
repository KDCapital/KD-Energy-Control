from __future__ import annotations

from datetime import datetime, timedelta

from hems.core.domain import PriceSlot
from hems.core.ledger.compensation import average_rate, per_kwh
from hems.core.timeutil import UTC


def test_fixed_compensation() -> None:
    assert per_kwh(
        "fixed",
        market_price_eur_kwh=0.30,
        fixed_rate_eur_kwh=0.25,
        surcharge_eur_kwh=0.10,
        surcharge_pct=21,
        backup_rate_eur_kwh=0.20,
    ) == 0.25


def test_dynamic_compensation_matches_e_flux_formula() -> None:
    rate = per_kwh(
        "dynamic",
        market_price_eur_kwh=0.113,
        fixed_rate_eur_kwh=0.0,
        surcharge_eur_kwh=0.1015,
        surcharge_pct=21,
        backup_rate_eur_kwh=0.20,
    )
    assert round(rate, 4) == 0.2595


def test_dynamic_compensation_negative_price_uses_zero_energy() -> None:
    rate = per_kwh(
        "dynamic",
        market_price_eur_kwh=-0.10,
        fixed_rate_eur_kwh=0.0,
        surcharge_eur_kwh=0.10,
        surcharge_pct=21,
        backup_rate_eur_kwh=0.20,
    )
    assert round(rate, 4) == 0.121


def test_dynamic_compensation_uses_backup_when_price_missing_or_zero() -> None:
    for price in (None, 0.0):
        rate = per_kwh(
            "dynamic",
            market_price_eur_kwh=price,
            fixed_rate_eur_kwh=0.0,
            surcharge_eur_kwh=0.10,
            surcharge_pct=21,
            backup_rate_eur_kwh=0.20,
        )
        assert rate == 0.20


def test_average_compensation_is_time_weighted() -> None:
    start = datetime(2026, 11, 29, 0, 0, tzinfo=UTC)
    slots = [
        PriceSlot(start=start, end=start + timedelta(minutes=15), import_eur_kwh=0.3, export_eur_kwh=0.1, market_eur_kwh=0.10),
        PriceSlot(start=start + timedelta(minutes=15), end=start + timedelta(minutes=30), import_eur_kwh=0.3, export_eur_kwh=0.1, market_eur_kwh=0.20),
    ]
    rate = average_rate(
        slots,
        mode="dynamic",
        fixed_rate_eur_kwh=0.0,
        surcharge_eur_kwh=0.10,
        surcharge_pct=21,
        backup_rate_eur_kwh=0.20,
    )
    assert rate is not None
    assert round(rate, 4) == 0.3025


def test_hour_vs_quarter_market_interval() -> None:
    start = datetime(2026, 11, 29, 0, 0, tzinfo=UTC)
    slots = [
        PriceSlot(start=start, end=start + timedelta(minutes=15), import_eur_kwh=0.3, export_eur_kwh=0.1, market_eur_kwh=0.0),
        PriceSlot(start=start + timedelta(minutes=15), end=start + timedelta(minutes=30), import_eur_kwh=0.3, export_eur_kwh=0.1, market_eur_kwh=0.20),
    ]
    common = {
        "mode": "dynamic",
        "fixed_rate_eur_kwh": 0.0,
        "surcharge_eur_kwh": 0.10,
        "surcharge_pct": 21,
        "backup_rate_eur_kwh": 0.20,
    }
    hourly = average_rate(slots, interval="hour", **common)
    quarterly = average_rate(slots, interval="quarter", **common)
    assert hourly is not None and round(hourly, 4) == 0.242
    assert quarterly is not None and round(quarterly, 4) == 0.2815
