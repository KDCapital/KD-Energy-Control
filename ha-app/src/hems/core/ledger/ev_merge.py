"""Tijdelijke opschoning: voeg gefragmenteerde EV-sessies samen."""

from __future__ import annotations

from typing import Any

from ..domain import EvSession, SessionStatus
from .ev import EvCostService
from .store import LedgerStore


def merge_fragmented_sessions(
    store: LedgerStore,
    config: Any,
    *,
    max_gap_minutes: float = 10.0,
    meter_tolerance_kwh: float = 0.1,
) -> dict[str, Any]:
    rows = store.db.query("SELECT * FROM ev_sessions ORDER BY asset_id, started_at")
    sessions = [store._ev_session(row) for row in rows]
    groups: dict[str, list[EvSession]] = {}
    for session in sessions:
        groups.setdefault(session.asset_id, []).append(session)

    merged = 0
    survivors: list[str] = []
    max_gap_s = max(0.0, float(max_gap_minutes)) * 60.0
    for asset_sessions in groups.values():
        asset_sessions.sort(key=lambda item: item.started_at)
        current: EvSession | None = None
        for session in asset_sessions:
            if current is None:
                current = session
                survivors.append(current.session_id)
                continue
            end = current.ended_at or current.started_at
            gap = (session.started_at - end).total_seconds()
            if gap < 0 or gap > max_gap_s:
                current = session
                survivors.append(current.session_id)
                continue
            if current.meter_source != session.meter_source:
                current = session
                survivors.append(current.session_id)
                continue
            if (
                current.end_meter_kwh is not None
                and session.start_meter_kwh is not None
                and abs(session.start_meter_kwh - current.end_meter_kwh) > meter_tolerance_kwh
            ):
                current = session
                survivors.append(current.session_id)
                continue
            current.ended_at = session.ended_at
            if session.end_meter_kwh is not None:
                current.end_meter_kwh = session.end_meter_kwh
            if current.start_meter_kwh is not None and current.end_meter_kwh is not None:
                current.energy_kwh = max(
                    current.energy_kwh,
                    round(current.end_meter_kwh - current.start_meter_kwh, 6),
                )
            else:
                current.energy_kwh = round(current.energy_kwh + session.energy_kwh, 6)
            if session.status == SessionStatus.ACTIVE:
                current.status = SessionStatus.ACTIVE
            elif current.status == SessionStatus.ACTIVE:
                current.status = SessionStatus.COMPLETED
            store.upsert_ev_session(current)
            store.db.execute(
                "UPDATE ev_meter_values SET session_id = ? WHERE session_id = ?",
                (current.session_id, session.session_id),
            )
            store.db.execute(
                "UPDATE compensation_credits SET session_id = ? WHERE session_id = ?",
                (current.session_id, session.session_id),
            )
            store.db.execute("DELETE FROM ev_sessions WHERE session_id = ?", (session.session_id,))
            merged += 1
        if current is not None:
            store.upsert_ev_session(current)

    cost_service = EvCostService(store, config)
    for session_id in survivors:
        if merged:
            cost_service.finalize_session(session_id)
    return {"merged": merged, "sessions": len(groups), "survivors": len(survivors)}


__all__ = ["merge_fragmented_sessions"]
