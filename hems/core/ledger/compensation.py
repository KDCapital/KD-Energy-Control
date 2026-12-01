"""Berekening van ERE-laadvergoeding volgens het E-Flux-model.

Twee varianten:

* vast tarief per kWh;
* dynamisch: (uurmarktprijs + vaste toeslag) x (1 + toeslagpercentage).

Bij een ontbrekende of nul marktprijs wordt het vaste back-uptarief gebruikt.
Bij een negatieve marktprijs telt het energiedeel als 0, maar de vaste toeslag
en het toeslagpercentage blijven van toepassing.
"""

from __future__ import annotations

from ..domain import PriceSlot


def per_kwh(
    mode: str,
    *,
    market_price_eur_kwh: float | None,
    fixed_rate_eur_kwh: float,
    surcharge_eur_kwh: float,
    surcharge_pct: float,
    backup_rate_eur_kwh: float,
) -> float:
    if mode == "fixed":
        return max(0.0, float(fixed_rate_eur_kwh))
    if market_price_eur_kwh is None or abs(float(market_price_eur_kwh)) < 1e-9:
        return max(0.0, float(backup_rate_eur_kwh))
    energy = max(0.0, float(market_price_eur_kwh))
    return max(0.0, (energy + float(surcharge_eur_kwh)) * (1.0 + float(surcharge_pct) / 100.0))


def average_rate(
    slots: list[PriceSlot],
    *,
    mode: str,
    fixed_rate_eur_kwh: float,
    surcharge_eur_kwh: float,
    surcharge_pct: float,
    backup_rate_eur_kwh: float,
    interval: str = "hour",
) -> float | None:
    """Tijdsgewogen vergoeding per kWh over de sessie.

    ``interval='hour'`` middelt de marktprijs eerst per klokuur, zoals E-Flux
    doet. ``interval='quarter'`` gebruikt ieder kwartierslot afzonderlijk.
    """
    if not slots:
        return None
    if interval == "quarter":
        groups = [[slot] for slot in slots]
    else:
        buckets: dict[object, list[PriceSlot]] = {}
        for slot in slots:
            key = slot.start.replace(minute=0, second=0, microsecond=0)
            buckets.setdefault(key, []).append(slot)
        groups = list(buckets.values())
    total_hours = 0.0
    weighted = 0.0
    for group in groups:
        hours = sum(max(0.0, slot.duration_h) for slot in group)
        if hours <= 0:
            continue
        prices = [(slot.market_eur_kwh, max(0.0, slot.duration_h)) for slot in group if slot.market_eur_kwh is not None]
        market = None
        if prices:
            priced_hours = sum(weight for _, weight in prices)
            if priced_hours > 0:
                market = sum(float(price) * weight for price, weight in prices) / priced_hours
        rate = per_kwh(
            mode,
            market_price_eur_kwh=market,
            fixed_rate_eur_kwh=fixed_rate_eur_kwh,
            surcharge_eur_kwh=surcharge_eur_kwh,
            surcharge_pct=surcharge_pct,
            backup_rate_eur_kwh=backup_rate_eur_kwh,
        )
        weighted += rate * hours
        total_hours += hours
    return weighted / total_hours if total_hours > 0 else None
