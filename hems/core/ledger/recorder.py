"""Van metingen naar afgesloten kwartierintervallen.

De recorder integreert vermogens naar energie, gebruikt cumulatieve
meterstanden wanneer die betrouwbaar zijn en schrijft per interval één
``energy_intervals``-rij plus de toerekening per apparaat. Dezelfde functie
wordt gebruikt voor live bedrijf en voor het later herberekenen van historie.
"""

from __future__ import annotations

import itertools
import logging
from datetime import datetime, timedelta
from typing import Any

from ...config import HemsConfig
from ..domain import (
    AssetKind,
    AssetState,
    EvSession,
    MeterReading,
    PriceSeries,
    SessionStatus,
)
from ..timeutil import UTC, ensure_utc, floor_to
from .allocation import IntervalFlows, allocate
from .ev import EvCostService
from .store import LedgerStore

logger = logging.getLogger(__name__)

INTERVAL_MINUTES = 15
MAX_BACKFILL_HOURS = 72


def _trapezoid(samples: list[tuple[datetime, float]], start: datetime, end: datetime) -> float:
    """Integreer een vermogensreeks naar kWh met stapfunctie-randen."""
    if not samples:
        return 0.0
    points = sorted(samples, key=lambda item: item[0])
    total = 0.0
    for (t0, v0), (t1, v1) in itertools.pairwise(points):
        if t1 <= start or t0 >= end:
            continue
        left = max(t0, start)
        right = min(t1, end)
        if right <= left:
            continue
        total += (v0 + v1) / 2.0 * (right - left).total_seconds() / 3600.0 / 1000.0
    return total


class LedgerRecorder:
    def __init__(self, store: LedgerStore, config: HemsConfig) -> None:
        self.store = store
        self.config = config
        self.ev_costs = EvCostService(store, config)
        self._last_attempt: datetime | None = None

    # -- metingen -------------------------------------------------------------

    def record_snapshot(self, meter: MeterReading | None, states: list[AssetState]) -> None:
        if meter is not None:
            self.store.add_meter_reading(meter)
        if states:
            self.store.add_asset_states(states)

    # -- intervallen ----------------------------------------------------------

    def _start_moment(self, now: datetime) -> datetime | None:
        last_end = self.store.last_interval_end()
        earliest_sample = self.store.db.query_one("SELECT MIN(ts) AS value FROM meter_samples")
        earliest = None
        if earliest_sample and earliest_sample.get("value"):
            try:
                earliest = ensure_utc(datetime.fromisoformat(str(earliest_sample["value"]).replace("Z", "+00:00")))
            except ValueError:
                earliest = None
        candidate = last_end
        if self._last_attempt is not None:
            candidate = max(candidate, self._last_attempt) if candidate else self._last_attempt
        if candidate is None:
            candidate = earliest or (now - timedelta(minutes=INTERVAL_MINUTES))
        candidate = floor_to(candidate, INTERVAL_MINUTES)
        if candidate < now - timedelta(hours=MAX_BACKFILL_HOURS):
            candidate = now - timedelta(hours=MAX_BACKFILL_HOURS)
            candidate = floor_to(candidate, INTERVAL_MINUTES)
        return candidate

    def finalize(self, now: datetime | None = None) -> int:
        """Sluit alle volledige intervallen tot *now*. Retourneert het aantal."""
        now = ensure_utc(now or datetime.now(UTC))
        current = self._start_moment(now)
        if current is None:
            return 0
        horizon = floor_to(now, INTERVAL_MINUTES)
        written = 0
        guard = 0
        while current + timedelta(minutes=INTERVAL_MINUTES) <= horizon and guard < 4 * 72:
            guard += 1
            interval_end = current + timedelta(minutes=INTERVAL_MINUTES)
            meter_rows = self.store.meter_between(current, interval_end)
            if meter_rows:
                self._finalize_interval(current, interval_end, meter_rows)
                written += 1
            self._last_attempt = current
            current = interval_end
        return written

    def _finalize_interval(self, start: datetime, end: datetime, meter_rows: list[MeterReading]) -> None:
        meters = [(row.ts, row) for row in meter_rows]
        import_kwh = self._meter_energy(meters, start, end, "import")
        export_kwh = self._meter_energy(meters, start, end, "export")

        asset_rows = self.store.asset_samples_between(start, end)
        pv_power: list[tuple[datetime, float]] = []
        battery_charge: list[tuple[datetime, float]] = []
        battery_discharge: list[tuple[datetime, float]] = []
        loads: dict[str, float] = {}
        for row in asset_rows:
            ts = ensure_utc(datetime.fromisoformat(str(row["ts"]).replace("Z", "+00:00")))
            power = float(row["power_w"])
            kind = str(row["kind"])
            asset_id = str(row["asset_id"])
            if kind == AssetKind.PV_INVERTER.value:
                pv_power.append((ts, abs(power)))
            elif kind == AssetKind.BATTERY.value:
                battery_charge.append((ts, max(0.0, power)))
                battery_discharge.append((ts, max(0.0, -power)))
            elif kind in (AssetKind.EV_CHARGER.value, AssetKind.HEAT_PUMP.value, AssetKind.SMART_PLUG.value) and power > 0:
                loads[asset_id] = loads.get(asset_id, 0.0) + max(0.0, power)

        solar = _trapezoid(pv_power, start, end)
        charge = _trapezoid(battery_charge, start, end)
        discharge = _trapezoid(battery_discharge, start, end)
        load_samples = {
            asset_id: samples
            for asset_id, samples in _group(asset_rows).items()
            if self._kind(asset_rows, asset_id) in (
                AssetKind.EV_CHARGER.value,
                AssetKind.HEAT_PUMP.value,
                AssetKind.SMART_PLUG.value,
            )
        }
        load_energy = {asset_id: _trapezoid(samples, start, end) for asset_id, samples in load_samples.items()}
        ev_kwh = sum(value for asset_id, value in load_energy.items() if self._kind(asset_rows, asset_id) == AssetKind.EV_CHARGER.value)
        hp_kwh = sum(value for asset_id, value in load_energy.items() if self._kind(asset_rows, asset_id) == AssetKind.HEAT_PUMP.value)
        for asset_id, value in load_energy.items():
            if value > 1e-9:
                loads[asset_id] = value

        measured_load = import_kwh + solar + discharge - export_kwh - charge
        baseload = max(0.0, measured_load - ev_kwh - hp_kwh)
        if baseload > 1e-9:
            loads["baseload"] = baseload

        price = self.store.price_at(start + (end - start) / 2)
        import_price = price.import_eur_kwh if price else self.config.tariffs.fixed_import_eur_kwh
        export_price = price.export_eur_kwh if price else self.config.tariffs.fixed_export_eur_kwh

        flows = IntervalFlows(
            start=start,
            end=end,
            grid_import_kwh=import_kwh,
            grid_export_kwh=export_kwh,
            solar_kwh=solar,
            battery_charge_kwh=charge,
            battery_discharge_kwh=discharge,
            loads=loads,
            import_price_eur_kwh=import_price,
            export_price_eur_kwh=export_price,
        )
        priorities = {asset.id: asset.priority for asset in self.config.assets}
        detail, allocations = allocate(
            flows,
            rule=self.config.ledger.allocation_rule,
            pv_cost_eur_kwh=self.config.ledger.pv_marginal_cost_eur_kwh,
            battery_cost_eur_kwh=self.config.ledger.battery_marginal_cost_eur_kwh,
            priorities=priorities,
        )
        interval = {
            "interval_start": start,
            "interval_end": end,
            "grid_import_kwh": round(import_kwh, 6),
            "grid_export_kwh": round(export_kwh, 6),
            "solar_kwh": round(solar, 6),
            "battery_charge_kwh": round(charge, 6),
            "battery_discharge_kwh": round(discharge, 6),
            "ev_kwh": round(ev_kwh, 6),
            "heat_pump_kwh": round(hp_kwh, 6),
            "baseload_kwh": round(baseload, 6),
            "import_price_eur_kwh": import_price,
            "export_price_eur_kwh": export_price,
            "cost_eur": round(import_kwh * import_price - export_kwh * export_price, 6),
            "detail": {
                "meter_samples": len(meter_rows),
                "asset_samples": len(asset_rows),
                "price_source": price.source.value if price else "fallback",
                **{key: value for key, value in detail.items() if key.endswith("_kwh")},
            },
        }
        self.store.save_energy_interval(interval, allocations)
        self.store.audit(
            "ledger",
            "interval_finalized",
            {"start": start.isoformat(), "import_kwh": interval["grid_import_kwh"], "cost_eur": interval["cost_eur"]},
        )

    def _meter_energy(
        self,
        meters: list[tuple[datetime, MeterReading]],
        start: datetime,
        end: datetime,
        direction: str,
    ) -> float:
        counters = [
            (ts, reading.import_energy_kwh if direction == "import" else reading.export_energy_kwh)
            for ts, reading in meters
        ]
        valid = [(ts, value) for ts, value in counters if value is not None]
        if len(valid) >= 2 and valid[-1][1] >= valid[0][1]:  # type: ignore[operator]
            difference = float(valid[-1][1] - valid[0][1])  # type: ignore[operator]
            if 0 <= difference <= 50:
                return difference
        field = "power_import_w" if direction == "import" else "power_export_w"
        samples = [(ts, max(0.0, float(getattr(reading, field)))) for ts, reading in meters]
        return _trapezoid(samples, start, end)

    @staticmethod
    def _kind(rows: list[dict[str, Any]], asset_id: str) -> str:
        for row in rows:
            if str(row["asset_id"]) == asset_id:
                return str(row["kind"])
        return ""

    # -- EV-events ------------------------------------------------------------

    def handle_event(self, event: Any) -> None:
        kind = getattr(event, "kind", "")
        data: dict[str, Any] = dict(getattr(event, "data", {}) or {})
        now = ensure_utc(getattr(event, "ts", datetime.now(UTC)))
        if kind == "ev_session_started":
            session_id = str(data.get("session_id") or data.get("transaction_id") or "")
            if not session_id:
                return
            existing = self.store.get_ev_session(session_id)
            meter_start = _optional_float(data.get("meter_start_kwh"))
            session = EvSession(
                session_id=session_id,
                asset_id=str(data.get("asset_id", "ev_charger")),
                tag=str(data.get("tag", "")),
                vehicle=str(data.get("vehicle", "")),
                started_at=now,
                start_meter_kwh=meter_start,
                energy_kwh=0.0,
                status=SessionStatus.ACTIVE,
                meter_source=str(data.get("meter_source", "ocpp_session")),
                notes=str(data.get("notes", "")),
            )
            if existing and existing.status == SessionStatus.ACTIVE:
                session = existing
            self.store.upsert_ev_session(session)
            self.store.audit("ocpp", "ev_session_started", {"session_id": session_id, **data})
        elif kind == "ev_meter":
            session_id = str(data.get("session_id") or "")
            if not session_id:
                return
            meter_session = self.store.get_ev_session(session_id)
            if meter_session is None:
                return
            meter_kwh = _optional_float(data.get("meter_kwh"))
            if meter_kwh is None:
                meter_wh = _optional_float(data.get("meter_wh"))
                if meter_wh is not None:
                    meter_kwh = meter_wh / 1000.0
            if meter_kwh is not None and meter_session.start_meter_kwh is not None:
                meter_session.energy_kwh = max(
                    meter_session.energy_kwh, round(meter_kwh - meter_session.start_meter_kwh, 6)
                )
            elif "energy_kwh" in data:
                meter_session.energy_kwh = max(
                    meter_session.energy_kwh, _optional_float(data.get("energy_kwh")) or 0.0
                )
            self.store.add_ev_meter_value(
                session_id,
                now,
                meter_kwh,
                _optional_float(data.get("power_w")),
                _optional_float(data.get("soc_pct")),
                str(data.get("source", "ocpp")),
            )
            self.store.upsert_ev_session(meter_session)
        elif kind == "ev_session_stopped":
            session_id = str(data.get("session_id") or "")
            stopped_session = self.store.get_ev_session(session_id)
            if stopped_session is None:
                return
            stopped_session.ended_at = now
            stopped_session.end_meter_kwh = (
                _optional_float(data.get("meter_stop_kwh")) or stopped_session.end_meter_kwh
            )
            if stopped_session.start_meter_kwh is not None and stopped_session.end_meter_kwh is not None:
                stopped_session.energy_kwh = max(
                    stopped_session.energy_kwh,
                    round(stopped_session.end_meter_kwh - stopped_session.start_meter_kwh, 6),
                )
            stopped_session.status = SessionStatus.COMPLETED
            if data.get("tag"):
                stopped_session.tag = str(data["tag"])
            self.store.upsert_ev_session(stopped_session)
            self.ev_costs.finalize_session(session_id, prices_from_ledger=True)
            self.store.audit(
                "ocpp", "ev_session_stopped", {"session_id": session_id, "energy_kwh": stopped_session.energy_kwh}
            )


def _group(rows: list[dict[str, Any]]) -> dict[str, list[tuple[datetime, float]]]:
    grouped: dict[str, list[tuple[datetime, float]]] = {}
    for row in rows:
        ts = ensure_utc(datetime.fromisoformat(str(row["ts"]).replace("Z", "+00:00")))
        asset_id = str(row["asset_id"])
        grouped.setdefault(asset_id, []).append((ts, float(row["power_w"])))
    return grouped


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _price_series_or_none(store: LedgerStore, start: datetime, end: datetime) -> PriceSeries | None:
    series = store.price_series(start, end)
    return series if series.slots else None
