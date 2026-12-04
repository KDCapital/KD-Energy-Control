from __future__ import annotations

from datetime import datetime, timedelta

from hems.config import DEFAULT_CONFIG
from hems.core.domain import EvSession, SessionStatus
from hems.core.ledger import LedgerStore
from hems.core.ledger.ev_merge import merge_fragmented_sessions
from hems.core.timeutil import UTC
from hems.storage.database import Database


def _session(session_id: str, start: datetime, end: datetime, start_kwh: float, end_kwh: float) -> EvSession:
    return EvSession(
        session_id=session_id,
        asset_id="ev_charger",
        started_at=start,
        ended_at=end,
        start_meter_kwh=start_kwh,
        end_meter_kwh=end_kwh,
        energy_kwh=round(end_kwh - start_kwh, 3),
        status=SessionStatus.COMPLETED,
        meter_source="raedian_mid",
    )


def test_merge_fragmented_sessions(tmp_path) -> None:
    store = LedgerStore(Database(f"sqlite:///{tmp_path / 'merge.db'}"))
    start = datetime(2026, 12, 3, 20, 54, tzinfo=UTC)
    store.upsert_ev_session(_session("a", start, start + timedelta(minutes=5), 100.0, 100.2))
    store.upsert_ev_session(_session("b", start + timedelta(minutes=6), start + timedelta(minutes=9), 100.2, 100.10 + 0.35))
    store.upsert_ev_session(_session("c", start + timedelta(minutes=40), start + timedelta(minutes=45), 100.35, 100.5))

    result = merge_fragmented_sessions(store, DEFAULT_CONFIG, max_gap_minutes=10)

    assert result["merged"] == 1
    assert len(store.recent_ev_sessions(10)) == 2
    merged = store.get_ev_session("a")
    assert merged is not None
    assert merged.ended_at == start + timedelta(minutes=9)
    assert merged.energy_kwh == 0.45
