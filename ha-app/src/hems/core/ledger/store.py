"""Tijdreeksgrootboek en kostentoerekening.

Het grootboek bewaart vier soorten feiten:

1. ruwe meter- en apparaatmetingen (voor audit en herberekening),
2. afgesloten kwartierintervallen met de werkelijke energiestromen,
3. de toerekening daarvan per apparaat naar herkomst (net, zon, batterij),
4. plannen, EV-sessies, ERE-credits en besturingen.

Alle bedragen worden bijgeschreven op het moment dat een interval sluit. Een
latere herberekening kan het interval vervangen zonder dubbel te tellen.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from ...storage.database import Database
from ..domain import (
    AssetState,
    CommandResult,
    CompensationCredit,
    ControlCommand,
    CostSummary,
    EvCostBreakdown,
    EvSession,
    ForecastSeries,
    LedgerInterval,
    MeterReading,
    Plan,
    PlanSlot,
    PriceSeries,
    PriceSlot,
    PriceSource,
    SessionStatus,
)
from ..timeutil import DEFAULT_TZ, UTC, ensure_utc, iso_z, parse_datetime

logger = logging.getLogger(__name__)

_TS_FMT = "%Y-%m-%dT%H:%M:%S"


def _ts(value: datetime) -> str:
    return iso_z(ensure_utc(value))


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return parse_datetime(value)


def _required_dt(value: str | None) -> datetime:
    if not value:
        raise ValueError("verplicht tijdstempel ontbreekt in database")
    return parse_datetime(value)


class LedgerStore:
    def __init__(self, database: Database) -> None:
        self.db = database
        self.db.connect()

    # -- instellingen en audit ------------------------------------------------

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.db.query_one("SELECT value FROM settings WHERE key = ?", (key,))
        return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO settings(key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, _ts(datetime.now(UTC))),
        )

    def audit(self, actor: str, action: str, detail: dict[str, Any] | None = None) -> None:
        self.db.execute(
            "INSERT INTO audit_log(ts, actor, action, detail_json) VALUES (?, ?, ?, ?)",
            (_ts(datetime.now(UTC)), actor, action, json.dumps(detail or {}, ensure_ascii=False)),
        )

    def log_command(self, command: ControlCommand, result: CommandResult) -> None:
        self.db.execute(
            "INSERT INTO control_commands(ts, asset_id, action, payload_json, source, reason, ok, message) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _ts(command.created_at),
                command.asset_id,
                command.action.value,
                json.dumps({"value": command.value, **command.payload}, ensure_ascii=False),
                command.source.value,
                command.reason,
                int(result.ok),
                result.message,
            ),
        )

    def recent_commands(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM control_commands ORDER BY id DESC LIMIT ?", (limit,))

    # -- prijzen --------------------------------------------------------------

    def save_prices(self, series: PriceSeries) -> None:
        rows = [
            (
                _ts(slot.start),
                _ts(slot.end),
                slot.import_eur_kwh,
                slot.export_eur_kwh,
                slot.market_eur_kwh,
                json.dumps(slot.components, ensure_ascii=False),
                slot.source.value,
                int(slot.saldering),
                slot.confidence,
            )
            for slot in series.slots
        ]
        if not rows:
            return
        with self.db.transaction():
            self.db.executemany(
                "INSERT INTO tariff_slots(start_ts, end_ts, import_eur_kwh, export_eur_kwh, market_eur_kwh, "
                "components_json, source, saldering, confidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(start_ts) DO UPDATE SET end_ts=excluded.end_ts, import_eur_kwh=excluded.import_eur_kwh, "
                "export_eur_kwh=excluded.export_eur_kwh, market_eur_kwh=excluded.market_eur_kwh, "
                "components_json=excluded.components_json, source=excluded.source, saldering=excluded.saldering, "
                "confidence=excluded.confidence",
                rows,
            )
        self.set_setting("prices_last_saved", _ts(datetime.now(UTC)))

    def price_series(self, start: datetime, end: datetime) -> PriceSeries:
        rows = self.db.query(
            "SELECT * FROM tariff_slots WHERE start_ts >= ? AND start_ts < ? ORDER BY start_ts",
            (_ts(start), _ts(end)),
        )
        slots = [
            PriceSlot(
                start=_required_dt(row["start_ts"]),
                end=_required_dt(row["end_ts"]),
                import_eur_kwh=float(row["import_eur_kwh"]),
                export_eur_kwh=float(row["export_eur_kwh"]),
                market_eur_kwh=float(row["market_eur_kwh"]) if row["market_eur_kwh"] is not None else None,
                components=json.loads(row["components_json"] or "{}"),
                source=row["source"],
                saldering=bool(row["saldering"]),
                confidence=float(row["confidence"]),
            )
            for row in rows
        ]
        return PriceSeries(slots=slots, source=PriceSource.MANUAL)

    def price_at(self, moment: datetime) -> PriceSlot | None:
        row = self.db.query_one(
            "SELECT * FROM tariff_slots WHERE start_ts <= ? AND end_ts > ? ORDER BY start_ts DESC LIMIT 1",
            (_ts(moment), _ts(moment)),
        )
        if not row:
            return None
        return PriceSlot(
            start=_required_dt(row["start_ts"]),
            end=_required_dt(row["end_ts"]),
            import_eur_kwh=float(row["import_eur_kwh"]),
            export_eur_kwh=float(row["export_eur_kwh"]),
            market_eur_kwh=float(row["market_eur_kwh"]) if row["market_eur_kwh"] is not None else None,
            components=json.loads(row["components_json"] or "{}"),
            source=row["source"],
            saldering=bool(row["saldering"]),
        )

    # -- metingen -------------------------------------------------------------

    def add_meter_reading(self, reading: MeterReading) -> None:
        self.db.execute(
            "INSERT INTO meter_samples(ts, power_import_w, power_export_w, current_l1_a, current_l2_a, current_l3_a, "
            "voltage_l1_v, voltage_l2_v, voltage_l3_v, import_energy_kwh, export_energy_kwh, gas_m3, tariff_indicator, "
            "phases, source, extra_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(ts) DO UPDATE SET power_import_w=excluded.power_import_w, "
            "power_export_w=excluded.power_export_w, current_l1_a=excluded.current_l1_a, "
            "current_l2_a=excluded.current_l2_a, current_l3_a=excluded.current_l3_a, import_energy_kwh=excluded.import_energy_kwh, "
            "export_energy_kwh=excluded.export_energy_kwh, gas_m3=excluded.gas_m3, source=excluded.source, extra_json=excluded.extra_json",
            (
                _ts(reading.ts),
                reading.power_import_w,
                reading.power_export_w,
                reading.current_l1_a,
                reading.current_l2_a,
                reading.current_l3_a,
                reading.voltage_l1_v,
                reading.voltage_l2_v,
                reading.voltage_l3_v,
                reading.import_energy_kwh,
                reading.export_energy_kwh,
                reading.gas_m3,
                reading.tariff_indicator,
                reading.phases,
                reading.source,
                json.dumps(reading.extra, ensure_ascii=False),
            ),
        )

    def latest_meter(self) -> MeterReading | None:
        row = self.db.query_one("SELECT * FROM meter_samples ORDER BY ts DESC LIMIT 1")
        if not row:
            return None
        return MeterReading(
            ts=_required_dt(row["ts"]),
            power_import_w=float(row["power_import_w"]),
            power_export_w=float(row["power_export_w"]),
            current_l1_a=float(row["current_l1_a"]),
            current_l2_a=float(row["current_l2_a"]),
            current_l3_a=float(row["current_l3_a"]),
            voltage_l1_v=float(row["voltage_l1_v"]),
            voltage_l2_v=float(row["voltage_l2_v"]),
            voltage_l3_v=float(row["voltage_l3_v"]),
            import_energy_kwh=float(row["import_energy_kwh"]) if row["import_energy_kwh"] is not None else None,
            export_energy_kwh=float(row["export_energy_kwh"]) if row["export_energy_kwh"] is not None else None,
            gas_m3=float(row["gas_m3"]) if row["gas_m3"] is not None else None,
            tariff_indicator=int(row["tariff_indicator"]) if row["tariff_indicator"] is not None else None,
            phases=int(row["phases"]),
            source=str(row["source"]),
            extra=json.loads(row["extra_json"] or "{}"),
        )

    def meter_between(self, start: datetime, end: datetime) -> list[MeterReading]:
        rows = self.db.query(
            "SELECT * FROM meter_samples WHERE ts >= ? AND ts <= ? ORDER BY ts",
            (_ts(start), _ts(end)),
        )
        readings: list[MeterReading] = []
        for row in rows:
            readings.append(
                MeterReading(
                    ts=_required_dt(row["ts"]),
                    power_import_w=float(row["power_import_w"]),
                    power_export_w=float(row["power_export_w"]),
                    current_l1_a=float(row["current_l1_a"]),
                    current_l2_a=float(row["current_l2_a"]),
                    current_l3_a=float(row["current_l3_a"]),
                    voltage_l1_v=float(row["voltage_l1_v"]),
                    voltage_l2_v=float(row["voltage_l2_v"]),
                    voltage_l3_v=float(row["voltage_l3_v"]),
                    import_energy_kwh=float(row["import_energy_kwh"]) if row["import_energy_kwh"] is not None else None,
                    export_energy_kwh=float(row["export_energy_kwh"]) if row["export_energy_kwh"] is not None else None,
                    gas_m3=float(row["gas_m3"]) if row["gas_m3"] is not None else None,
                    tariff_indicator=int(row["tariff_indicator"]) if row["tariff_indicator"] is not None else None,
                    phases=int(row["phases"]),
                    source=str(row["source"]),
                    extra=json.loads(row["extra_json"] or "{}"),
                )
            )
        return readings

    def add_asset_states(self, states: list[AssetState]) -> None:
        if not states:
            return
        rows = [
            (
                _ts(state.ts),
                state.asset_id,
                state.kind.value,
                state.power_w,
                state.soc_pct,
                state.energy_kwh,
                state.temperature_c,
                state.current_a,
                int(state.online),
                json.dumps({"detail": state.detail, **state.extra}, ensure_ascii=False),
            )
            for state in states
        ]
        with self.db.transaction():
            self.db.executemany(
                "INSERT INTO asset_samples(ts, asset_id, kind, power_w, soc_pct, energy_kwh, temperature_c, current_a, "
                "online, extra_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(ts, asset_id) DO UPDATE SET power_w=excluded.power_w, soc_pct=excluded.soc_pct, "
                "energy_kwh=excluded.energy_kwh, temperature_c=excluded.temperature_c, current_a=excluded.current_a, "
                "online=excluded.online, extra_json=excluded.extra_json",
                rows,
            )

    def latest_asset_states(self) -> dict[str, AssetState]:
        rows = self.db.query(
            "SELECT a.* FROM asset_samples a JOIN (SELECT asset_id, MAX(ts) AS max_ts FROM asset_samples GROUP BY asset_id) m "
            "ON a.asset_id = m.asset_id AND a.ts = m.max_ts"
        )
        result: dict[str, AssetState] = {}
        for row in rows:
            state = AssetState(
                asset_id=row["asset_id"],
                kind=row["kind"],
                ts=_required_dt(row["ts"]),
                online=bool(row["online"]),
                power_w=float(row["power_w"]),
                soc_pct=float(row["soc_pct"]) if row["soc_pct"] is not None else None,
                energy_kwh=float(row["energy_kwh"]) if row["energy_kwh"] is not None else None,
                temperature_c=float(row["temperature_c"]) if row["temperature_c"] is not None else None,
                current_a=float(row["current_a"]) if row["current_a"] is not None else None,
                extra=json.loads(row["extra_json"] or "{}"),
            )
            result[state.asset_id] = state
        return result

    def asset_samples_between(self, start: datetime, end: datetime, asset_id: str | None = None) -> list[dict[str, Any]]:
        if asset_id:
            return self.db.query(
                "SELECT * FROM asset_samples WHERE asset_id = ? AND ts >= ? AND ts <= ? ORDER BY ts",
                (asset_id, _ts(start), _ts(end)),
            )
        return self.db.query(
            "SELECT * FROM asset_samples WHERE ts >= ? AND ts <= ? ORDER BY ts, asset_id",
            (_ts(start), _ts(end)),
        )

    # -- intervallen en toerekening ------------------------------------------

    def save_energy_interval(self, interval: dict[str, Any], allocations: list[LedgerInterval]) -> None:
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO energy_intervals(interval_start, interval_end, grid_import_kwh, grid_export_kwh, solar_kwh, "
                "battery_charge_kwh, battery_discharge_kwh, ev_kwh, heat_pump_kwh, baseload_kwh, import_price_eur_kwh, "
                "export_price_eur_kwh, cost_eur, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(interval_start) DO UPDATE SET interval_end=excluded.interval_end, "
                "grid_import_kwh=excluded.grid_import_kwh, grid_export_kwh=excluded.grid_export_kwh, solar_kwh=excluded.solar_kwh, "
                "battery_charge_kwh=excluded.battery_charge_kwh, battery_discharge_kwh=excluded.battery_discharge_kwh, "
                "ev_kwh=excluded.ev_kwh, heat_pump_kwh=excluded.heat_pump_kwh, baseload_kwh=excluded.baseload_kwh, "
                "import_price_eur_kwh=excluded.import_price_eur_kwh, export_price_eur_kwh=excluded.export_price_eur_kwh, "
                "cost_eur=excluded.cost_eur, detail_json=excluded.detail_json",
                (
                    _ts(interval["interval_start"]),
                    _ts(interval["interval_end"]),
                    interval["grid_import_kwh"],
                    interval["grid_export_kwh"],
                    interval["solar_kwh"],
                    interval["battery_charge_kwh"],
                    interval["battery_discharge_kwh"],
                    interval["ev_kwh"],
                    interval["heat_pump_kwh"],
                    interval["baseload_kwh"],
                    interval["import_price_eur_kwh"],
                    interval["export_price_eur_kwh"],
                    interval["cost_eur"],
                    json.dumps(interval.get("detail", {}), ensure_ascii=False),
                ),
            )
            self.db.execute(
                "DELETE FROM interval_allocations WHERE interval_start = ?",
                (_ts(interval["interval_start"]),),
            )
            self.db.executemany(
                "INSERT INTO interval_allocations(interval_start, asset_id, grid_kwh, solar_kwh, battery_kwh, total_kwh, "
                "cost_eur, import_price_eur_kwh, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(interval_start, asset_id) DO UPDATE SET grid_kwh=excluded.grid_kwh, solar_kwh=excluded.solar_kwh, "
                "battery_kwh=excluded.battery_kwh, total_kwh=excluded.total_kwh, cost_eur=excluded.cost_eur, "
                "import_price_eur_kwh=excluded.import_price_eur_kwh, detail_json=excluded.detail_json",
                [
                    (
                        _ts(item.interval_start),
                        item.asset_id,
                        item.grid_kwh,
                        item.solar_kwh,
                        item.battery_kwh,
                        item.total_kwh,
                        item.cost_eur,
                        item.import_price_eur_kwh,
                        json.dumps(item.detail, ensure_ascii=False),
                    )
                    for item in allocations
                ],
            )

    def energy_intervals(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM energy_intervals WHERE interval_start >= ? AND interval_start < ? ORDER BY interval_start",
            (_ts(start), _ts(end)),
        )

    def allocations_between(
        self, start: datetime, end: datetime, asset_id: str | None = None
    ) -> list[dict[str, Any]]:
        if asset_id:
            return self.db.query(
                "SELECT * FROM interval_allocations WHERE asset_id = ? AND interval_start >= ? AND interval_start < ? "
                "ORDER BY interval_start",
                (asset_id, _ts(start), _ts(end)),
            )
        return self.db.query(
            "SELECT * FROM interval_allocations WHERE interval_start >= ? AND interval_start < ? ORDER BY interval_start, asset_id",
            (_ts(start), _ts(end)),
        )

    def last_interval_end(self) -> datetime | None:
        row = self.db.query_one("SELECT MAX(interval_end) AS value FROM energy_intervals")
        return _dt(row["value"]) if row and row["value"] else None

    def summary(self, start: datetime, end: datetime, standing_charges_eur: float = 0.0) -> CostSummary:
        totals = self.db.query_one(
            "SELECT COALESCE(SUM(grid_import_kwh),0) AS grid_import, COALESCE(SUM(grid_export_kwh),0) AS grid_export, "
            "COALESCE(SUM(solar_kwh),0) AS solar, COALESCE(SUM(battery_charge_kwh),0) AS battery_charge, "
            "COALESCE(SUM(battery_discharge_kwh),0) AS battery_discharge, "
            "COALESCE(SUM(grid_import_kwh * import_price_eur_kwh),0) AS import_cost, "
            "COALESCE(SUM(grid_export_kwh * export_price_eur_kwh),0) AS export_revenue, "
            "COALESCE(SUM(cost_eur),0) AS cost "
            "FROM energy_intervals WHERE interval_start >= ? AND interval_start < ?",
            (_ts(start), _ts(end)),
        ) or {}
        by_asset = self.db.query(
            "SELECT asset_id, SUM(total_kwh) AS kwh, SUM(grid_kwh) AS grid_kwh, SUM(solar_kwh) AS solar_kwh, "
            "SUM(battery_kwh) AS battery_kwh, SUM(cost_eur) AS cost FROM interval_allocations "
            "WHERE interval_start >= ? AND interval_start < ? GROUP BY asset_id",
            (_ts(start), _ts(end)),
        )
        per_asset = {str(row["asset_id"]): round(float(row["cost"] or 0), 6) for row in by_asset}
        per_asset_kwh = {str(row["asset_id"]): round(float(row["kwh"] or 0), 6) for row in by_asset}
        grid_import = float(totals.get("grid_import", 0.0))
        grid_export = float(totals.get("grid_export", 0.0))
        cost = float(totals.get("cost", 0.0))
        return CostSummary(
            period_start=start,
            period_end=end,
            total_eur=round(cost + standing_charges_eur, 6),
            grid_import_eur=round(float(totals.get("import_cost", 0.0)), 6),
            grid_export_eur=round(float(totals.get("export_revenue", 0.0)), 6),
            standing_charges_eur=round(standing_charges_eur, 6),
            energy_kwh=round(grid_import - grid_export, 6),
            grid_import_kwh=round(grid_import, 6),
            grid_export_kwh=round(grid_export, 6),
            solar_kwh=round(float(totals.get("solar", 0.0)), 6),
            battery_kwh=round(float(totals.get("battery_discharge", 0.0)), 6),
            per_asset=per_asset,
            per_asset_kwh=per_asset_kwh,
            notes=[
                "Per-apparaatkosten zijn een toerekening op basis van herkomst (net/zon/batterij) en kunnen "
                "afwijken van de meterrekening; de meterkosten staan in total_eur.",
                "Batterijverliezen en niet-toegerekende laadkosten zitten in de systeemkosten.",
            ],
        )

    def daily_costs(self, start: datetime, end: datetime, tz=DEFAULT_TZ) -> list[dict[str, Any]]:
        rows = self.energy_intervals(start, end)
        buckets: dict[str, dict[str, float]] = {}
        for row in rows:
            moment = _required_dt(row["interval_start"]).astimezone(tz)
            day = moment.date().isoformat()
            bucket = buckets.setdefault(day, {"cost_eur": 0.0, "grid_import_kwh": 0.0, "grid_export_kwh": 0.0, "solar_kwh": 0.0})
            for key in bucket:
                bucket[key] += float(row[key])
        return [{"day": day, **{key: round(value, 6) for key, value in values.items()}} for day, values in sorted(buckets.items())]

    # -- plannen --------------------------------------------------------------

    def save_plan(self, plan: Plan) -> None:
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO plans(plan_id, created_at, strategy, horizon_start, horizon_end, objective_eur, solver, "
                "solve_ms, feasible, warnings_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(plan_id) DO UPDATE SET created_at=excluded.created_at, strategy=excluded.strategy, "
                "horizon_start=excluded.horizon_start, horizon_end=excluded.horizon_end, objective_eur=excluded.objective_eur, "
                "solver=excluded.solver, solve_ms=excluded.solve_ms, feasible=excluded.feasible, warnings_json=excluded.warnings_json",
                (
                    plan.plan_id,
                    _ts(plan.created_at),
                    plan.strategy.value,
                    _ts(plan.horizon_start),
                    _ts(plan.horizon_end),
                    plan.objective_eur,
                    plan.solver,
                    plan.solve_ms,
                    int(plan.feasible),
                    json.dumps(plan.warnings, ensure_ascii=False),
                ),
            )
            self.db.execute("DELETE FROM plan_slots WHERE plan_id = ?", (plan.plan_id,))
            self.db.executemany(
                "INSERT INTO plan_slots(plan_id, start_ts, end_ts, grid_import_w, grid_export_w, battery_charge_w, "
                "battery_discharge_w, ev_power_w, ev_current_a, ev_connected, hp_power_w, hp_on, curtail_w, soc_pct, "
                "ev_soc_pct, baseload_w, pv_w, price_import_eur_kwh, price_export_eur_kwh, cost_eur, reason) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(plan_id, start_ts) DO UPDATE SET grid_import_w=excluded.grid_import_w, "
                "grid_export_w=excluded.grid_export_w, battery_charge_w=excluded.battery_charge_w, "
                "battery_discharge_w=excluded.battery_discharge_w, ev_power_w=excluded.ev_power_w, "
                "ev_current_a=excluded.ev_current_a, ev_connected=excluded.ev_connected, hp_power_w=excluded.hp_power_w, "
                "hp_on=excluded.hp_on, curtail_w=excluded.curtail_w, soc_pct=excluded.soc_pct, ev_soc_pct=excluded.ev_soc_pct, "
                "baseload_w=excluded.baseload_w, pv_w=excluded.pv_w, price_import_eur_kwh=excluded.price_import_eur_kwh, "
                "price_export_eur_kwh=excluded.price_export_eur_kwh, cost_eur=excluded.cost_eur, reason=excluded.reason",
                [
                    (
                        plan.plan_id,
                        _ts(slot.start),
                        _ts(slot.end),
                        slot.grid_import_w,
                        slot.grid_export_w,
                        slot.battery_charge_w,
                        slot.battery_discharge_w,
                        slot.ev_power_w,
                        slot.ev_current_a,
                        int(slot.ev_connected),
                        slot.hp_power_w,
                        int(slot.hp_on),
                        slot.curtail_w,
                        slot.soc_pct,
                        slot.ev_soc_pct,
                        slot.baseload_w,
                        slot.pv_w,
                        slot.price_import_eur_kwh,
                        slot.price_export_eur_kwh,
                        slot.cost_eur,
                        slot.reason.value,
                    )
                    for slot in plan.slots
                ],
            )
        self.set_setting("last_plan_id", plan.plan_id)
        self.db.execute(
            "DELETE FROM plans WHERE plan_id NOT IN (SELECT plan_id FROM plans ORDER BY created_at DESC LIMIT 500)"
        )
        self.db.execute("DELETE FROM plan_slots WHERE plan_id NOT IN (SELECT plan_id FROM plans)")

    def latest_plan(self) -> Plan | None:
        plan_id = self.get_setting("last_plan_id")
        row = None
        if plan_id:
            row = self.db.query_one("SELECT * FROM plans WHERE plan_id = ?", (plan_id,))
        if row is None:
            row = self.db.query_one("SELECT * FROM plans ORDER BY created_at DESC LIMIT 1")
        if not row:
            return None
        return self._plan_from_row(row)

    def _plan_from_row(self, row: dict[str, Any]) -> Plan:
        slot_rows = self.db.query("SELECT * FROM plan_slots WHERE plan_id = ? ORDER BY start_ts", (row["plan_id"],))
        slots = [
            PlanSlot(
                start=_required_dt(item["start_ts"]),
                end=_required_dt(item["end_ts"]),
                grid_import_w=float(item["grid_import_w"]),
                grid_export_w=float(item["grid_export_w"]),
                battery_charge_w=float(item["battery_charge_w"]),
                battery_discharge_w=float(item["battery_discharge_w"]),
                ev_power_w=float(item["ev_power_w"]),
                ev_current_a=float(item["ev_current_a"]),
                ev_connected=bool(item["ev_connected"]),
                hp_power_w=float(item["hp_power_w"]),
                hp_on=bool(item["hp_on"]),
                curtail_w=float(item["curtail_w"]),
                soc_pct=float(item["soc_pct"]) if item["soc_pct"] is not None else None,
                ev_soc_pct=float(item["ev_soc_pct"]) if item["ev_soc_pct"] is not None else None,
                baseload_w=float(item["baseload_w"]),
                pv_w=float(item["pv_w"]),
                price_import_eur_kwh=float(item["price_import_eur_kwh"]),
                price_export_eur_kwh=float(item["price_export_eur_kwh"]),
                cost_eur=float(item["cost_eur"]),
                reason=item["reason"],
            )
            for item in slot_rows
        ]
        return Plan(
            plan_id=row["plan_id"],
            created_at=_required_dt(row["created_at"]),
            strategy=row["strategy"],
            horizon_start=_required_dt(row["horizon_start"]),
            horizon_end=_required_dt(row["horizon_end"]),
            slots=slots,
            objective_eur=float(row["objective_eur"]),
            solver=row["solver"],
            solve_ms=float(row["solve_ms"]),
            feasible=bool(row["feasible"]),
            warnings=json.loads(row["warnings_json"] or "[]"),
        )

    def plan_history(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM plans ORDER BY created_at DESC LIMIT ?", (limit,))

    # -- voorspellingen -------------------------------------------------------

    def save_forecast(self, forecast: ForecastSeries) -> None:
        self.db.execute(
            "INSERT INTO forecasts(created_at, kind, source, payload_json) VALUES (?, ?, ?, ?)",
            (
                _ts(forecast.generated_at),
                forecast.kind,
                forecast.source,
                json.dumps(forecast.model_dump(mode="json"), ensure_ascii=False),
            ),
        )

    def latest_forecast(self, kind: str) -> ForecastSeries | None:
        row = self.db.query_one("SELECT payload_json FROM forecasts WHERE kind = ? ORDER BY id DESC LIMIT 1", (kind,))
        if not row:
            return None
        try:
            return ForecastSeries.model_validate(json.loads(row["payload_json"]))
        except (ValueError, TypeError):
            return None

    # -- EV-sessies -----------------------------------------------------------

    def upsert_ev_session(self, session: EvSession) -> None:
        self.db.execute(
            "INSERT INTO ev_sessions(session_id, asset_id, tag, vehicle, started_at, ended_at, start_meter_kwh, "
            "end_meter_kwh, energy_kwh, status, compensation_eur, cost_json, notes, meter_source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET ended_at=excluded.ended_at, end_meter_kwh=excluded.end_meter_kwh, "
            "energy_kwh=excluded.energy_kwh, status=excluded.status, compensation_eur=excluded.compensation_eur, cost_json=excluded.cost_json, "
            "tag=excluded.tag, vehicle=excluded.vehicle, notes=excluded.notes, meter_source=excluded.meter_source",
            (
                session.session_id,
                session.asset_id,
                session.tag,
                session.vehicle,
                _ts(session.started_at),
                _ts(session.ended_at) if session.ended_at else None,
                session.start_meter_kwh,
                session.end_meter_kwh,
                session.energy_kwh,
                session.status.value,
                session.compensation_eur,
                json.dumps(session.cost.model_dump(mode="json"), ensure_ascii=False),
                session.notes,
                session.meter_source,
            ),
        )

    def get_ev_session(self, session_id: str) -> EvSession | None:
        row = self.db.query_one("SELECT * FROM ev_sessions WHERE session_id = ?", (session_id,))
        return self._ev_session(row) if row else None

    def _ev_session(self, row: dict[str, Any]) -> EvSession:
        return EvSession(
            session_id=row["session_id"],
            asset_id=row["asset_id"],
            tag=row["tag"],
            vehicle=row["vehicle"],
            started_at=_required_dt(row["started_at"]),
            ended_at=_dt(row["ended_at"]),
            start_meter_kwh=float(row["start_meter_kwh"]) if row["start_meter_kwh"] is not None else None,
            end_meter_kwh=float(row["end_meter_kwh"]) if row["end_meter_kwh"] is not None else None,
            energy_kwh=float(row["energy_kwh"]),
            status=row["status"],
            cost=EvCostBreakdown.model_validate(json.loads(row["cost_json"] or "{}")),
            compensation_eur=float(row["compensation_eur"]),
            notes=row["notes"],
            meter_source=row["meter_source"],
        )

    def add_ev_meter_value(self, session_id: str, ts: datetime, meter_kwh: float | None, power_w: float | None, soc_pct: float | None, source: str) -> None:
        self.db.execute(
            "INSERT INTO ev_meter_values(session_id, ts, meter_kwh, power_w, soc_pct, source) VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, _ts(ts), meter_kwh, power_w, soc_pct, source),
        )

    def ev_sessions_between(self, start: datetime, end: datetime) -> list[EvSession]:
        rows = self.db.query(
            "SELECT * FROM ev_sessions WHERE started_at >= ? AND started_at < ? ORDER BY started_at",
            (_ts(start), _ts(end)),
        )
        return [self._ev_session(row) for row in rows]

    def recent_ev_sessions(self, limit: int = 50) -> list[EvSession]:
        rows = self.db.query("SELECT * FROM ev_sessions ORDER BY started_at DESC LIMIT ?", (limit,))
        return [self._ev_session(row) for row in rows]

    def active_ev_sessions(self) -> list[EvSession]:
        rows = self.db.query("SELECT * FROM ev_sessions WHERE status = ? ORDER BY started_at", (SessionStatus.ACTIVE.value,))
        return [self._ev_session(row) for row in rows]

    def ev_meter_values(self, session_id: str) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM ev_meter_values WHERE session_id = ? ORDER BY ts", (session_id,))

    def save_compensation_credit(self, credit: CompensationCredit) -> None:
        self.db.execute(
            "INSERT INTO compensation_credits(credit_id, session_id, energy_kwh, amount_eur, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(credit_id) DO UPDATE SET amount_eur=excluded.amount_eur, status=excluded.status",
            (credit.credit_id, credit.session_id, credit.energy_kwh, credit.amount_eur, credit.status, _ts(credit.created_at)),
        )

    def compensation_credits_between(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM compensation_credits WHERE created_at >= ? AND created_at < ? ORDER BY created_at",
            (_ts(start), _ts(end)),
        )
