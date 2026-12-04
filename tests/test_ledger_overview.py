from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from hems.core.ledger import LedgerStore
from hems.core.ledger.overview import build_overview
from hems.core.timeutil import UTC
from hems.storage.database import Database


def _interval(store: LedgerStore, start: datetime, import_kwh: float, price: float) -> None:
    store.save_energy_interval(
        {
            "interval_start": start,
            "interval_end": start + timedelta(minutes=15),
            "grid_import_kwh": import_kwh,
            "grid_export_kwh": 0.0,
            "solar_kwh": 0.0,
            "battery_charge_kwh": 0.0,
            "battery_discharge_kwh": 0.0,
            "ev_kwh": 0.0,
            "heat_pump_kwh": 0.0,
            "baseload_kwh": import_kwh,
            "import_price_eur_kwh": price,
            "export_price_eur_kwh": 0.0,
            "cost_eur": import_kwh * price,
            "detail": {},
        },
        [],
    )


def test_overview_groups_days_and_computes_totals(tmp_path) -> None:
    store = LedgerStore(Database(f"sqlite:///{tmp_path / 'overview.db'}"))
    start = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    _interval(store, start, 1.0, 0.20)
    _interval(store, start + timedelta(minutes=15), 2.0, 0.20)
    _interval(store, start + timedelta(days=1), 1.0, 0.40)

    data = build_overview(
        store,
        start,
        start + timedelta(days=2),
        "day",
        ZoneInfo("Europe/Amsterdam"),
        1.0,
        {},
    )

    assert len(data["series"]) == 2
    assert data["series"][0]["import_kwh"] == 3.0
    assert data["series"][0]["total_eur"] == 1.2667
    assert data["totals"]["total_eur"] == 2.0
    assert data["insights"]["most_expensive"]["label"] == "12-01"
    assert data["data_quality"]["intervals"] == 3
