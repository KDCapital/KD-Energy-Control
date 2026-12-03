"""EV-laadsessies, integrale kostprijs en ERE-verrekening.

De Belastingdienst accepteert voor een zakelijke laadvergoeding alleen de
werkelijke integrale kostprijs (intermediaire kosten) of een marktconforme
doorleveringsafspraak. Daarom bewaart dit grootboek per sessie:

* de MID-meterstanden (begin/eind) en alle MeterValues,
* de herkomst net/zon/batterij en de werkelijke energiekosten,
* een naar rato aandeel vaste kosten,
* de ontvangen ERE-vergoeding als apart veld.

De ERE-uitkering is geen loon, maar verlaagt bij vergoeding van de integrale
kostprijs wel die kostprijs. Bij een doorleveringsafspraak tegen marktprijs
wordt de ERE niet in mindering gebracht; dat is een expliciete keuze in het
exportformulier.
"""

from __future__ import annotations

import logging
import uuid
from calendar import monthrange
from datetime import datetime, timedelta

from ...config import HemsConfig
from ..domain import (
    Capability,
    CompensationCredit,
    DeclarationReport,
    EvCostBreakdown,
    EvSession,
    SessionStatus,
)
from ..timeutil import DEFAULT_TZ, UTC
from .compensation import average_rate
from .store import LedgerStore

logger = logging.getLogger(__name__)


class EvCostService:
    def __init__(self, store: LedgerStore, config: HemsConfig) -> None:
        self.store = store
        self.config = config

    def _has_mid_meter(self, asset_id: str, session: EvSession) -> bool:
        if "mid" in session.meter_source.lower():
            return True
        asset = self.config.asset(asset_id)
        if asset is not None and Capability.MID_METER in asset.capabilities:
            return True
        # Oudere RAEDIAN-sessies hebben nog meter_source "raedian_meter".
        # Het 0x801E-register is MID zodra de adapteroptie aan staat.
        if asset is not None:
            adapter = next(
                (item for item in self.config.adapters if item.id == asset.adapter),
                None,
            )
            if adapter is not None and adapter.type == "raedian":
                value = str(adapter.options.get("mid_meter", "true")).strip().lower()
                return value not in ("false", "0", "no", "off")
        return False

    def finalize_session(self, session_id: str, prices_from_ledger: bool = True) -> EvSession | None:
        session = self.store.get_ev_session(session_id)
        if session is None:
            return None
        end = session.ended_at or datetime.now(UTC)
        allocations = self.store.allocations_between(session.started_at, end, asset_id=session.asset_id)
        alloc_energy = sum(float(row["total_kwh"]) for row in allocations)
        energy = session.energy_kwh
        if energy <= 0:
            energy = alloc_energy
        grid_kwh = sum(float(row["grid_kwh"]) for row in allocations)
        solar_kwh = sum(float(row["solar_kwh"]) for row in allocations)
        battery_kwh = sum(float(row["battery_kwh"]) for row in allocations)
        if alloc_energy > 0 and energy > 0:
            scale = energy / alloc_energy
            grid_kwh *= scale
            solar_kwh *= scale
            battery_kwh *= scale
        elif energy > 0:
            grid_kwh = energy

        energy_cost = 0.0
        if allocations and alloc_energy > 0:
            alloc_cost = sum(float(row["cost_eur"]) for row in allocations)
            energy_cost = alloc_cost * (energy / alloc_energy) if alloc_energy else 0.0
        if energy_cost <= 0 and energy > 0:
            price = self._average_price(session.started_at, end)
            energy_cost = energy * price

        fixed_cost = energy * self.config.ledger.fixed_cost_per_kwh
        total = energy_cost + fixed_cost
        compensation = self.config.compensation
        has_mid = self._has_mid_meter(session.asset_id, session)
        compensation_allowed = compensation.enabled and (has_mid or not compensation.require_mid_meter)
        compensation_rate = 0.0
        compensation_detail: dict[str, float | str] = {
            "mode": compensation.mode,
            "fixed_rate_eur_kwh": compensation.rate_eur_kwh,
            "surcharge_eur_kwh": compensation.dynamic_surcharge_eur_kwh,
            "surcharge_pct": compensation.dynamic_surcharge_pct,
            "backup_rate_eur_kwh": compensation.backup_rate_eur_kwh,
        }
        if compensation_allowed:
            if compensation.mode == "fixed":
                compensation_rate = max(0.0, compensation.rate_eur_kwh)
            else:
                price_slots = self.store.price_series(session.started_at, end).slots
                average = average_rate(
                    price_slots,
                    mode="dynamic",
                    fixed_rate_eur_kwh=compensation.rate_eur_kwh,
                    surcharge_eur_kwh=compensation.dynamic_surcharge_eur_kwh,
                    surcharge_pct=compensation.dynamic_surcharge_pct,
                    backup_rate_eur_kwh=compensation.backup_rate_eur_kwh,
                    interval=compensation.dynamic_interval,
                )
                if average is None:
                    average = max(0.0, compensation.backup_rate_eur_kwh)
                compensation_rate = average
        compensation_detail["rate_eur_kwh"] = round(compensation_rate, 6)
        compensation_amount = round(energy * compensation_rate, 6)
        net = max(0.0, total - compensation_amount)
        effective = total / energy if energy > 0 else 0.0
        breakdown = EvCostBreakdown(
            energy_kwh=round(energy, 6),
            grid_kwh=round(grid_kwh, 6),
            solar_kwh=round(solar_kwh, 6),
            battery_kwh=round(battery_kwh, 6),
            energy_cost_eur=round(energy_cost, 6),
            fixed_cost_eur=round(fixed_cost, 6),
            total_eur=round(total, 6),
            compensation_eur=round(compensation_amount, 6),
            net_eur=round(net, 6),
            effective_price_eur_kwh=round(effective, 6),
            detail={
                "mid_meter": float(has_mid),
                "allocated_kwh": round(alloc_energy, 6),
                "fixed_cost_per_kwh": self.config.ledger.fixed_cost_per_kwh,
                "compensation": compensation_detail,
            },
        )
        session.cost = breakdown
        session.compensation_eur = compensation_amount
        if session.status == SessionStatus.ACTIVE and session.ended_at is not None:
            session.status = SessionStatus.COMPLETED
        if not has_mid and compensation.enabled and compensation.require_mid_meter:
            note = "Geen MID-meter vastgesteld; laadvergoeding niet toegekend."
            if note not in session.notes:
                session.notes = (session.notes + " " if session.notes else "") + note
        self.store.upsert_ev_session(session)
        if compensation_amount > 0:
            self.store.save_compensation_credit(
                CompensationCredit(
                    credit_id=f"comp-{session_id}",
                    session_id=session_id,
                    energy_kwh=round(energy, 6),
                    amount_eur=compensation_amount,
                    status="registered",
                )
            )
        return session

    def _average_price(self, start: datetime, end: datetime) -> float:
        prices = self.store.price_series(start, end)
        if not prices.slots:
            return self.config.tariffs.fixed_import_eur_kwh
        total_kwh_hours = sum(slot.duration_h for slot in prices.slots)
        return sum(slot.import_eur_kwh * slot.duration_h for slot in prices.slots) / total_kwh_hours if total_kwh_hours else 0.0

    def declaration(
        self,
        period: str,
        employee: str = "",
        vehicle: str = "",
        *,
        apply_compensation: bool = True,
        market_doorlevering: bool = False,
    ) -> DeclarationReport:
        start, end = period_bounds(period)
        sessions = self.store.ev_sessions_between(start, end)
        completed: list[EvSession] = []
        for session in sessions:
            if session.status == SessionStatus.ACTIVE:
                continue
            if session.cost.total_eur <= 0 and session.energy_kwh > 0:
                refreshed = self.finalize_session(session.session_id)
                session = refreshed or session
            completed.append(session)
        total_kwh = sum(session.energy_kwh for session in completed)
        integral = sum(session.cost.total_eur for session in completed)
        compensation = sum(session.compensation_eur for session in completed) if apply_compensation and not market_doorlevering else 0.0
        net = integral - compensation
        notes = [
            "Integrale kostprijs = variabele stroomprijs (net/zon/batterij naar herkomst), "
            "energiebelasting en btw, plus een naar rato aandeel vaste kosten.",
            "Laadvergoeding is geen loon; bij vergoeding van de integrale kostprijs verlaagt "
            "de ontvangen vergoeding die kostprijs, behalve bij een zakelijke doorleveringsafspraak.",
        ]
        if any(not session.cost.detail.get("mid_meter", 0) for session in completed):
            notes.append("Niet alle sessies hebben een MID-meterstand; controleer de vergoedingseisen.")
        return DeclarationReport(
            period=period,
            employee=employee,
            vehicle=vehicle,
            sessions=completed,
            total_kwh=round(total_kwh, 6),
            integral_cost_eur=round(integral, 6),
            compensation_eur=round(compensation, 6),
            net_cost_eur=round(net, 6),
            fixed_cost_rule=(
                f"EUR {self.config.ledger.fixed_cost_per_kwh:.4f}/kWh vaste kosten"
                if self.config.ledger.fixed_cost_per_kwh
                else "Geen vaste kosten toegerekend"
            ),
            notes=notes,
        )


def period_bounds(period: str) -> tuple[datetime, datetime]:
    """Accepteer 'YYYY-MM', 'YYYY-MM-DD' of 'YYYY-MM-DD..YYYY-MM-DD'."""
    period = period.strip()
    if ".." in period:
        left, right = period.split("..", 1)
        start = datetime.fromisoformat(left).replace(tzinfo=DEFAULT_TZ).astimezone(UTC)
        end_date = datetime.fromisoformat(right).replace(tzinfo=DEFAULT_TZ).astimezone(UTC)
        return start, end_date + timedelta(days=1)
    if len(period) == 7:
        year, month = (int(part) for part in period.split("-"))
        start = datetime(year, month, 1, tzinfo=DEFAULT_TZ).astimezone(UTC)
        last_day = monthrange(year, month)[1]
        end = (datetime(year, month, last_day, tzinfo=DEFAULT_TZ) + timedelta(days=1)).astimezone(UTC)
        return start, end
    if len(period) == 10:
        start = datetime.fromisoformat(period).replace(tzinfo=DEFAULT_TZ).astimezone(UTC)
        return start, start + timedelta(days=1)
    raise ValueError("periode moet YYYY-MM, YYYY-MM-DD of YYYY-MM-DD..YYYY-MM-DD zijn")


def new_session_id() -> str:
    return uuid.uuid4().hex


__all__ = ["EvCostService", "new_session_id", "period_bounds"]
