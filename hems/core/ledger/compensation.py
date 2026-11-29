"""Berekening van ERE-laadvergoeding volgens het E-Flux-model.

Twee varianten:

* vast tarief per kWh;
* dynamisch: (uurmarktprijs + vaste toeslag) x (1 + btw).

Bij een ontbrekende of nul marktprijs wordt het vaste back-uptarief gebruikt.
Bij een negatieve marktprijs telt het energiedeel als 0, maar de vaste toeslag
en btw blijven van toepassing.
"""

from __future__ import annotations

from ..domain import PriceSlot


def per_kwh(
    mode: str,
    *,
    market_price_eur_kwh: float | None,
    fixed_rate_eur_kwh: float,
    surcharge_eur_kwh: float,
    vat_pct: float,
    backup_rate_eur_kwh: float,
) -> float:
    if mode == "fixed":
        return max(0.0, float(fixed_rate_eur_kwh))
    if market_price_eur_kwh is None or abs(float(market_price_eur_kwh)) < 1e-9:
        return max(0.0, float(backup_rate_eur_kwh))
    energy = max(0.0, float(market_price_eur_kwh))
    return max(0.0, (energy + float(surcharge_eur_kwh)) * (1.0 + float(vat_pct) / 100.0))


def average_rate(
    slots: list[PriceSlot],
    *,
    mode: str,
    fixed_rate_eur_kwh: float,
    surcharge_eur_kwh: float,
    vat_pct: float,
    backup_rate_eur_kwh: float,
) -> float | None:
    """Tijdsgewogen gemiddelde vergoeding per kWh over de sessie."""
    if not slots:
        return None
    total_hours = sum(max(0.0, slot.duration_h) for slot in slots)
    if total_hours <= 0:
        return None
    weighted = sum(
        per_kwh(
            mode,
            market_price_eur_kwh=slot.market_eur_kwh,
            fixed_rate_eur_kwh=fixed_rate_eur_kwh,
            surcharge_eur_kwh=surcharge_eur_kwh,
            vat_pct=vat_pct,
            backup_rate_eur_kwh=backup_rate_eur_kwh,
        )
        * slot.duration_h
        for slot in slots
    )
    return weighted / total_hours
