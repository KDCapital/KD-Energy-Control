"""Portable database-laag voor SQLite (standaard) en PostgreSQL (optioneel).

De SQL is bewust eenvoudig en dialect-onafhankelijk gehouden: ISO-8601 UTC-
teksten, geen databasespecifieke datumfuncties en ``ON CONFLICT``-upserts.
Daardoor kan hetzelfde grootboek zonder wijzigingen op SQLite in een Home
Assistant-container of op PostgreSQL in een grotere installatie draaien.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 2


class DatabaseError(RuntimeError):
    pass


def _sqlite_path(url: str) -> str:
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        raise DatabaseError(f"geen SQLite-URL: {url}")
    path = url[len(prefix) :]
    if path in (":memory:", ""):
        return ":memory:"
    if path.startswith("/"):
        return path
    return str(Path(path).expanduser())


def is_postgres(url: str) -> bool:
    return url.startswith("postgres://") or url.startswith("postgresql://")


class Database:
    def __init__(self, url: str) -> None:
        self.url = url
        self.is_postgres = is_postgres(url)
        self._lock = threading.RLock()
        self._conn: Any = None
        self._transaction_depth = 0

    # -- verbinding -----------------------------------------------------------

    def connect(self) -> None:
        if self._conn is not None:
            return
        if self.is_postgres:
            try:
                import psycopg
                from psycopg.rows import dict_row
            except ImportError as exc:  # pragma: no cover - optionele extra
                raise DatabaseError("PostgreSQL vereist de extra 'postgres' (psycopg)") from exc
            self._conn = psycopg.connect(self.url, row_factory=dict_row)
        else:
            path = _sqlite_path(self.url)
            if path != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(path, check_same_thread=False, timeout=10.0)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
        self.init_schema()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _ensure(self) -> Any:
        if self._conn is None:
            self.connect()
        return self._conn

    def _sql(self, statement: str) -> str:
        return statement.replace("?", "%s") if self.is_postgres else statement

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            conn = self._ensure()
            self._transaction_depth += 1
            try:
                yield
                if self._transaction_depth == 1:
                    conn.commit()
            except Exception:
                if self._transaction_depth == 1:
                    conn.rollback()
                raise
            finally:
                self._transaction_depth -= 1

    # -- queries --------------------------------------------------------------

    def execute(self, statement: str, params: Sequence[Any] | None = None) -> int:
        with self._lock:
            conn = self._ensure()
            cursor = conn.execute(self._sql(statement), tuple(params or ()))
            if self._transaction_depth == 0:
                conn.commit()
            return int(cursor.lastrowid or 0)

    def executemany(self, statement: str, rows: Iterable[Sequence[Any]]) -> None:
        with self._lock:
            conn = self._ensure()
            conn.executemany(self._sql(statement), [tuple(row) for row in rows])
            if self._transaction_depth == 0:
                conn.commit()

    def query(self, statement: str, params: Sequence[Any] | None = None) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._ensure()
            cursor = conn.execute(self._sql(statement), tuple(params or ()))
            rows = cursor.fetchall()
            if rows and not isinstance(rows[0], sqlite3.Row) and not self.is_postgres:
                return [dict(row) for row in rows]
            return [dict(row) for row in rows]

    def query_one(self, statement: str, params: Sequence[Any] | None = None) -> dict[str, Any] | None:
        rows = self.query(statement, params)
        return rows[0] if rows else None

    def scalar(self, statement: str, params: Sequence[Any] | None = None, default: Any = None) -> Any:
        row = self.query_one(statement, params)
        if not row:
            return default
        value = next(iter(row.values()), default)
        return default if value is None else value

    # -- schema ---------------------------------------------------------------

    def _table_exists(self, conn: Any, table: str) -> bool:
        if self.is_postgres:
            row = conn.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema() AND table_name = %s",
                (table,),
            ).fetchone()
        else:
            row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
        return row is not None

    def _table_columns(self, conn: Any, table: str) -> set[str]:
        if self.is_postgres:
            rows = conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = %s",
                (table,),
            ).fetchall()
            return {str(row["column_name"]) for row in rows}
        return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}

    def _migrate_legacy_names(self, conn: Any) -> None:
        """Hernoem de oude ERE-grootboeknamen naar laadvergoeding.

        Bestaande databases uit 1.22 en eerder hebben ``ev_sessions.ere_eur``
        en de tabel ``ere_credits``. De waarden en rijen blijven behouden.
        """
        if self._table_exists(conn, "ev_sessions"):
            columns = self._table_columns(conn, "ev_sessions")
            if "ere_eur" in columns and "compensation_eur" not in columns:
                conn.execute("ALTER TABLE ev_sessions RENAME COLUMN ere_eur TO compensation_eur")
                logger.info("Database gemigreerd: ev_sessions.ere_eur -> compensation_eur")
        if self._table_exists(conn, "ere_credits") and not self._table_exists(conn, "compensation_credits"):
            conn.execute("ALTER TABLE ere_credits RENAME TO compensation_credits")
            logger.info("Database gemigreerd: ere_credits -> compensation_credits")

    def init_schema(self) -> None:
        auto = "BIGSERIAL PRIMARY KEY" if self.is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        real = "DOUBLE PRECISION" if self.is_postgres else "REAL"
        statements = [
            """
            CREATE TABLE IF NOT EXISTS schema_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS tariff_slots (
                start_ts TEXT PRIMARY KEY,
                end_ts TEXT NOT NULL,
                import_eur_kwh {real} NOT NULL,
                export_eur_kwh {real} NOT NULL,
                market_eur_kwh {real},
                components_json TEXT NOT NULL,
                source TEXT NOT NULL,
                saldering INTEGER NOT NULL DEFAULT 0,
                confidence {real} NOT NULL DEFAULT 1
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS meter_samples (
                ts TEXT PRIMARY KEY,
                power_import_w {real} NOT NULL,
                power_export_w {real} NOT NULL,
                current_l1_a {real} NOT NULL,
                current_l2_a {real} NOT NULL,
                current_l3_a {real} NOT NULL,
                voltage_l1_v {real} NOT NULL,
                voltage_l2_v {real} NOT NULL,
                voltage_l3_v {real} NOT NULL,
                import_energy_kwh {real},
                export_energy_kwh {real},
                gas_m3 {real},
                tariff_indicator INTEGER,
                phases INTEGER NOT NULL DEFAULT 3,
                source TEXT NOT NULL,
                extra_json TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS asset_samples (
                ts TEXT NOT NULL,
                asset_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                power_w {real} NOT NULL,
                soc_pct {real},
                energy_kwh {real},
                temperature_c {real},
                current_a {real},
                online INTEGER NOT NULL,
                extra_json TEXT NOT NULL,
                PRIMARY KEY (ts, asset_id)
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS energy_intervals (
                interval_start TEXT PRIMARY KEY,
                interval_end TEXT NOT NULL,
                grid_import_kwh {real} NOT NULL,
                grid_export_kwh {real} NOT NULL,
                solar_kwh {real} NOT NULL,
                battery_charge_kwh {real} NOT NULL,
                battery_discharge_kwh {real} NOT NULL,
                ev_kwh {real} NOT NULL,
                heat_pump_kwh {real} NOT NULL,
                baseload_kwh {real} NOT NULL,
                import_price_eur_kwh {real} NOT NULL,
                export_price_eur_kwh {real} NOT NULL,
                cost_eur {real} NOT NULL,
                detail_json TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS interval_allocations (
                interval_start TEXT NOT NULL,
                asset_id TEXT NOT NULL,
                grid_kwh {real} NOT NULL,
                solar_kwh {real} NOT NULL,
                battery_kwh {real} NOT NULL,
                total_kwh {real} NOT NULL,
                cost_eur {real} NOT NULL,
                import_price_eur_kwh {real} NOT NULL,
                detail_json TEXT NOT NULL,
                PRIMARY KEY (interval_start, asset_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS plans (
                plan_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                strategy TEXT NOT NULL,
                horizon_start TEXT NOT NULL,
                horizon_end TEXT NOT NULL,
                objective_eur REAL NOT NULL,
                solver TEXT NOT NULL,
                solve_ms REAL NOT NULL,
                feasible INTEGER NOT NULL,
                warnings_json TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS plan_slots (
                plan_id TEXT NOT NULL,
                start_ts TEXT NOT NULL,
                end_ts TEXT NOT NULL,
                grid_import_w {real} NOT NULL,
                grid_export_w {real} NOT NULL,
                battery_charge_w {real} NOT NULL,
                battery_discharge_w {real} NOT NULL,
                ev_power_w {real} NOT NULL,
                ev_current_a {real} NOT NULL,
                ev_connected INTEGER NOT NULL,
                hp_power_w {real} NOT NULL,
                hp_on INTEGER NOT NULL,
                curtail_w {real} NOT NULL,
                soc_pct {real},
                ev_soc_pct {real},
                baseload_w {real} NOT NULL,
                pv_w {real} NOT NULL,
                price_import_eur_kwh {real} NOT NULL,
                price_export_eur_kwh {real} NOT NULL,
                cost_eur {real} NOT NULL,
                reason TEXT NOT NULL,
                PRIMARY KEY (plan_id, start_ts)
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS ev_sessions (
                session_id TEXT PRIMARY KEY,
                asset_id TEXT NOT NULL,
                tag TEXT NOT NULL,
                vehicle TEXT NOT NULL,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                start_meter_kwh {real},
                end_meter_kwh {real},
                energy_kwh {real} NOT NULL,
                status TEXT NOT NULL,
                compensation_eur {real} NOT NULL,
                cost_json TEXT NOT NULL,
                notes TEXT NOT NULL,
                meter_source TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS ev_meter_values (
                id {auto},
                session_id TEXT NOT NULL,
                ts TEXT NOT NULL,
                meter_kwh {real},
                power_w {real},
                soc_pct {real},
                source TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS compensation_credits (
                credit_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                energy_kwh {real} NOT NULL,
                amount_eur {real} NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS control_commands (
                id {auto},
                ts TEXT NOT NULL,
                asset_id TEXT NOT NULL,
                action TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                source TEXT NOT NULL,
                reason TEXT NOT NULL,
                ok INTEGER NOT NULL,
                message TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS audit_log (
                id {auto},
                ts TEXT NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                detail_json TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS forecasts (
                id {auto},
                created_at TEXT NOT NULL,
                kind TEXT NOT NULL,
                source TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_meter_ts ON meter_samples(ts)",
            "CREATE INDEX IF NOT EXISTS idx_asset_ts ON asset_samples(ts)",
            "CREATE INDEX IF NOT EXISTS idx_asset_id_ts ON asset_samples(asset_id, ts)",
            "CREATE INDEX IF NOT EXISTS idx_energy_start ON energy_intervals(interval_start)",
            "CREATE INDEX IF NOT EXISTS idx_alloc_asset ON interval_allocations(asset_id, interval_start)",
            "CREATE INDEX IF NOT EXISTS idx_session_start ON ev_sessions(started_at)",
            "CREATE INDEX IF NOT EXISTS idx_meter_session ON ev_meter_values(session_id, ts)",
            "CREATE INDEX IF NOT EXISTS idx_forecast_kind ON forecasts(kind, created_at)",
        ]
        with self._lock:
            conn = self._ensure()
            self._migrate_legacy_names(conn)
            for statement in statements:
                conn.execute(statement)
            conn.execute(
                self._sql("INSERT INTO schema_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value"),
                ("version", str(SCHEMA_VERSION)),
            )
            conn.commit()
        logger.info("Database klaar (%s)", "postgresql" if self.is_postgres else "sqlite")
