from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pytest

from hems.config import DEFAULT_CONFIG, HemsConfig
from hems.core.domain import (
    AssetKind,
    AssetState,
    EvSession,
    MeterReading,
    PriceSeries,
    PriceSlot,
)
from hems.core.ledger import (
    EvCostService,
    IntervalFlows,
    LedgerRecorder,
    LedgerStore,
    allocate,
    declaration_to_csv,
    declaration_to_pdf,
    period_bounds,
)
from hems.core.ledger.allocation import AllocationRule
from hems.core.timeutil import UTC
from hems.storage.database import Database


def make_config(**updates) -> HemsConfig:
    data = DEFAULT_CONFIG.model_dump(mode="json")
    for section, values in updates.items():
        data[section].update(values)
    return HemsConfig.model_validate(data)


def make_store(tmp_path) -> LedgerStore:
    return LedgerStore(Database(f"sqlite:///{tmp_path / 'ledger.db'}"))


def test_proportional_allocation_reconciles_kwh() -> None:
    start = datetime(2027, 1, 1, 12, tzinfo=UTC)
    flows = IntervalFlows(
        start=start,
        end=start + timedelta(minutes=15),
        grid_import_kwh=2.0,
        grid_export_kwh=0.0,
        solar_kwh=2.0,
        battery_charge_kwh=0.0,
        battery_discharge_kwh=1.0,
        loads={"ev_charger": 3.0, "heat_pump": 2.0},
        import_price_eur_kwh=0.30,
        export_price_eur_kwh=0.05,
    )
    summary, allocations = allocate(flows, AllocationRule.PROPORTIONAL, pv_cost_eur_kwh=0.02, battery_cost_eur_kwh=0.01)
    assert summary["total_load_kwh"] == pytest.approx(5.0)
    assert sum(item.total_kwh for item in allocations) == pytest.approx(5.0)
    ev = next(item for item in allocations if item.asset_id == "ev_charger")
    hp = next(item for item in allocations if item.asset_id == "heat_pump")
    assert ev.solar_kwh == pytest.approx(1.2)
    assert hp.solar_kwh == pytest.approx(0.8)
    assert ev.battery_kwh == pytest.approx(0.6)
    assert hp.battery_kwh == pytest.approx(0.4)
    assert ev.grid_kwh == pytest.approx(1.2)
    assert hp.grid_kwh == pytest.approx(0.8)
    assert ev.cost_eur == pytest.approx(1.2 * 0.30 + 1.2 * 0.02 + 0.6 * 0.01)


def test_priority_allocation_prefers_low_priority_number() -> None:
    start = datetime(2027, 1, 1, tzinfo=UTC)
    flows = IntervalFlows(
        start=start,
        end=start + timedelta(minutes=15),
        grid_import_kwh=2.5,
        grid_export_kwh=0.0,
        solar_kwh=1.5,
        battery_charge_kwh=0.0,
        battery_discharge_kwh=0.0,
        loads={"ev_charger": 2.0, "heat_pump": 2.0},
    )
    _, allocations = allocate(flows, AllocationRule.PRIORITY, priorities={"ev_charger": 10, "heat_pump": 20})
    ev = next(item for item in allocations if item.asset_id == "ev_charger")
    hp = next(item for item in allocations if item.asset_id == "heat_pump")
    assert ev.solar_kwh == pytest.approx(1.5)
    assert hp.solar_kwh == pytest.approx(0.0)
    assert ev.grid_kwh == pytest.approx(0.5)
    assert hp.grid_kwh == pytest.approx(2.0)


def test_recorder_builds_interval_from_meter_and_assets(tmp_path) -> None:
    config = make_config()
    store = make_store(tmp_path)
    start = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
    end = start + timedelta(minutes=15)
    store.save_prices(
        PriceSeries(
            slots=[
                PriceSlot(start=start, end=end, import_eur_kwh=0.30, export_eur_kwh=0.05)
            ]
        )
    )
    meter_start = MeterReading(
        ts=start,
        power_import_w=6000.0,
        import_energy_kwh=100.0,
        export_energy_kwh=50.0,
        current_l1_a=8.0,
        current_l2_a=8.0,
        current_l3_a=8.0,
        source="test",
    )
    meter_end = MeterReading(
        ts=end,
        power_import_w=6000.0,
        import_energy_kwh=101.5,
        export_energy_kwh=50.0,
        current_l1_a=8.0,
        current_l2_a=8.0,
        current_l3_a=8.0,
        source="test",
    )
    store.add_meter_reading(meter_start)
    store.add_meter_reading(meter_end)
    store.add_asset_states(
        [
            AssetState(asset_id="pv", kind=AssetKind.PV_INVERTER, ts=start, power_w=2000.0),
            AssetState(asset_id="pv", kind=AssetKind.PV_INVERTER, ts=end, power_w=2000.0),
            AssetState(asset_id="ev_charger", kind=AssetKind.EV_CHARGER, ts=start, power_w=3000.0),
            AssetState(asset_id="ev_charger", kind=AssetKind.EV_CHARGER, ts=end, power_w=3000.0),
        ]
    )
    recorder = LedgerRecorder(store, config)
    written = recorder.finalize(now=end + timedelta(minutes=1))
    assert written == 1
    interval = store.energy_intervals(start, end)[0]
    assert float(interval["grid_import_kwh"]) == pytest.approx(1.5)
    assert float(interval["solar_kwh"]) == pytest.approx(0.5)
    assert float(interval["ev_kwh"]) == pytest.approx(0.75)
    assert float(interval["baseload_kwh"]) == pytest.approx(1.25)
    assert float(interval["cost_eur"]) == pytest.approx(0.45)
    allocations = store.allocations_between(start, end)
    assert sum(float(row["total_kwh"]) for row in allocations) == pytest.approx(2.0)
    ev = next(row for row in allocations if row["asset_id"] == "ev_charger")
    assert float(ev["total_kwh"]) == pytest.approx(0.75)
    assert float(ev["grid_kwh"]) == pytest.approx(0.5625)
    assert float(ev["solar_kwh"]) == pytest.approx(0.1875)
    # Idempotent: opnieuw finaliseren schrijft hetzelfde interval niet dubbel.
    assert recorder.finalize(now=end + timedelta(minutes=1)) == 0
    assert len(store.energy_intervals(start, end)) == 1


def test_ev_session_cost_with_ere_and_without_allocations(tmp_path) -> None:
    config = make_config(compensation={"enabled": True, "mode": "fixed", "rate_eur_kwh": 0.05, "require_mid_meter": True})
    store = make_store(tmp_path)
    start = datetime(2027, 2, 1, 22, 0, tzinfo=UTC)
    end = start + timedelta(hours=2)
    store.save_prices(
        PriceSeries(
            slots=[
                PriceSlot(start=start + timedelta(minutes=15 * i), end=start + timedelta(minutes=15 * (i + 1)), import_eur_kwh=0.25, export_eur_kwh=0.05)
                for i in range(8)
            ]
        )
    )
    session = EvSession(
        session_id="s1",
        asset_id="ev_charger",
        tag="RFID-1",
        vehicle="Tesla",
        started_at=start,
        ended_at=end,
        start_meter_kwh=1000.0,
        end_meter_kwh=1010.0,
        energy_kwh=10.0,
        meter_source="ocpp_mid",
    )
    store.upsert_ev_session(session)
    service = EvCostService(store, config)
    result = service.finalize_session("s1")
    assert result is not None
    assert result.cost.energy_cost_eur == pytest.approx(2.5)
    assert result.compensation_eur == pytest.approx(0.5)
    assert result.cost.total_eur == pytest.approx(2.5)
    assert result.cost.net_eur == pytest.approx(2.0)
    assert result.cost.detail["mid_meter"] == 1.0


def test_ev_session_without_mid_gets_no_ere(tmp_path) -> None:
    config = make_config(compensation={"enabled": True, "mode": "fixed", "rate_eur_kwh": 0.05, "require_mid_meter": True})
    store = make_store(tmp_path)
    start = datetime(2027, 2, 1, 22, 0, tzinfo=UTC)
    session = EvSession(
        session_id="s2",
        asset_id="unconfigured_ev",
        started_at=start,
        ended_at=start + timedelta(hours=1),
        energy_kwh=5.0,
        meter_source="ocpp_session",
    )
    store.upsert_ev_session(session)
    service = EvCostService(store, config)
    result = service.finalize_session("s2")
    assert result is not None
    assert result.compensation_eur == 0.0
    assert "MID" in result.notes


def test_declaration_csv_and_pdf(tmp_path) -> None:
    config = make_config(compensation={"enabled": True, "mode": "fixed", "rate_eur_kwh": 0.05})
    store = make_store(tmp_path)
    start = datetime(2027, 2, 1, 22, 0, tzinfo=UTC)
    session = EvSession(
        session_id="s3",
        asset_id="ev_charger",
        tag="TAG",
        vehicle="Auto",
        started_at=start,
        ended_at=start + timedelta(hours=1),
        energy_kwh=4.0,
        meter_source="ocpp_mid",
    )
    store.upsert_ev_session(session)
    service = EvCostService(store, config)
    service.finalize_session("s3")
    report = service.declaration("2027-02", employee="Jan", vehicle="Auto")
    assert report.total_kwh == pytest.approx(4.0)
    csv_bytes = declaration_to_csv(report)
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    assert "laaddeclaratie" in csv_bytes.decode("utf-8-sig")
    assert "Integrale kostprijs" in csv_bytes.decode("utf-8-sig")
    pdf_bytes = declaration_to_pdf(report)
    assert pdf_bytes.startswith(b"%PDF")
    assert len(pdf_bytes) > 1000


def test_period_bounds_month_and_custom_range() -> None:
    start, end = period_bounds("2027-03")
    assert start == datetime(2027, 2, 28, 23, 0, tzinfo=UTC)
    assert end == datetime(2027, 3, 31, 22, 0, tzinfo=UTC)
    start2, end2 = period_bounds("2027-03-01..2027-03-02")
    assert end2 - start2 == timedelta(days=2)


def test_ocpp_events_reach_ledger_and_finalize_session(tmp_path) -> None:
    from hems.adapters.base import AdapterEvent

    config = make_config(compensation={"enabled": True, "mode": "fixed", "rate_eur_kwh": 0.05})
    store = make_store(tmp_path)
    start = datetime(2027, 2, 1, 22, 0, tzinfo=UTC)
    store.save_prices(
        PriceSeries(
            slots=[
                PriceSlot(
                    start=start + timedelta(minutes=15 * i),
                    end=start + timedelta(minutes=15 * (i + 1)),
                    import_eur_kwh=0.25,
                    export_eur_kwh=0.05,
                )
                for i in range(8)
            ]
        )
    )
    recorder = LedgerRecorder(store, config)
    recorder.handle_event(
        AdapterEvent(
            kind="ev_session_started",
            asset_id="cp-1",
            ts=start,
            data={
                "session_id": "cp-1-7",
                "asset_id": "ev_charger",
                "meter_start_kwh": 1000.0,
                "tag": "RFID",
                "vehicle": "Auto",
            },
        )
    )
    recorder.handle_event(
        AdapterEvent(
            kind="ev_meter",
            asset_id="cp-1",
            ts=start + timedelta(minutes=15),
            data={"session_id": "cp-1-7", "asset_id": "ev_charger", "meter_wh": 1004000.0, "energy_kwh": 4.0},
        )
    )
    recorder.handle_event(
        AdapterEvent(
            kind="ev_session_stopped",
            asset_id="cp-1",
            ts=start + timedelta(hours=2),
            data={
                "session_id": "cp-1-7",
                "asset_id": "ev_charger",
                "meter_stop_kwh": 1010.0,
                "energy_kwh": 10.0,
            },
        )
    )
    session = store.get_ev_session("cp-1-7")
    assert session is not None
    assert session.asset_id == "ev_charger"
    assert session.energy_kwh == pytest.approx(10.0)
    assert session.status.value == "completed"
    assert session.cost.total_eur > 0


def test_database_migrates_legacy_ere_names(tmp_path) -> None:
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE ev_sessions (
            session_id TEXT PRIMARY KEY,
            asset_id TEXT NOT NULL,
            tag TEXT NOT NULL,
            vehicle TEXT NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            start_meter_kwh REAL,
            end_meter_kwh REAL,
            energy_kwh REAL NOT NULL,
            status TEXT NOT NULL,
            ere_eur REAL NOT NULL,
            cost_json TEXT NOT NULL,
            notes TEXT NOT NULL,
            meter_source TEXT NOT NULL
        );
        CREATE TABLE ere_credits (
            credit_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            energy_kwh REAL NOT NULL,
            amount_eur REAL NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        INSERT INTO ev_sessions VALUES (
            's1', 'ev', 'TAG', 'Auto', '2027-01-01T00:00:00+00:00', NULL, NULL, NULL,
            1.0, 'completed', 0.25, '{}', '', ''
        );
        INSERT INTO ere_credits VALUES ('ere-s1', 's1', 1.0, 0.25, 'registered', '2027-01-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()

    Database(f"sqlite:///{path}").connect()

    conn = sqlite3.connect(path)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(ev_sessions)")}
    assert "compensation_eur" in columns
    assert "ere_eur" not in columns
    assert conn.execute("SELECT compensation_eur FROM ev_sessions").fetchone()[0] == 0.25
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "compensation_credits" in tables
    assert "ere_credits" not in tables
    assert conn.execute("SELECT amount_eur FROM compensation_credits").fetchone()[0] == 0.25
    conn.close()
