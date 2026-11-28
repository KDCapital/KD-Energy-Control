"""Prijsbronnen: epexprijzen.nl en statische terugval.

epexprijzen.nl levert een all-in consumentenprijs inclusief btw, energiebelasting
en leveranciersopslag; die wordt samen met de losse componenten doorgegeven,
zodat de tariefmotor niets dubbel optelt. De statische provider is alleen een
veilige terugval als de externe bron tijdelijk niet beschikbaar is.
"""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import httpx

from ..domain import PriceSource
from ..timeutil import DEFAULT_TZ, ceil_to, ensure_utc, iso_z, local_day_bounds, slot_grid


class PriceProviderError(RuntimeError):
    """De externe prijsbron is onbereikbaar of levert onbruikbare data."""


@dataclass(frozen=True, slots=True)
class MarketPrice:
    start: datetime
    end: datetime
    eur_kwh_excl_vat: float
    source: PriceSource
    # Alleen gevuld door bronnen die een all-in consumentenprijs leveren
    # (epexprijzen.nl). De tariefmotor gebruikt deze velden om dubbele
    # belasting/opslag te voorkomen.
    all_in_eur_kwh: float | None = None
    energy_tax_incl_vat: float | None = None
    supplier_charge_incl_vat: float | None = None


def _dedupe_and_sort(prices: list[MarketPrice]) -> list[MarketPrice]:
    by_start: dict[datetime, MarketPrice] = {}
    for price in prices:
        by_start[price.start] = price
    ordered = sorted(by_start.values(), key=lambda item: item.start)
    for previous, current in itertools.pairwise(ordered):
        if previous.end > current.start:
            raise PriceProviderError("prijsblokken overlappen")
    return ordered



class EpexPrijzenProvider:
    """Open API van epexprijzen.nl.

    De API levert per leverancier een all-in consumentenprijs (inclusief btw,
    energiebelasting en leveranciersopslag), plus de gebruikte ``energy_tax`` en
    ``provider_charge``. De tariefmotor gebruikt die all-in prijs rechtstreeks
    en splitst haar voor de weergave weer uit, zodat belasting en opslag niet
    dubbel worden opgeteld.

    Endpoint: ``/api/v1/prices/{provider}/{quarterly|hourly}``. Geen account of
    API-sleutel nodig.
    """

    name = "epexprijzen"

    def __init__(
        self,
        base_url: str = "https://epexprijzen.nl/api/v1",
        provider: str = "energyzero",
        interval: str = "quarterly",
        timeout_s: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.provider = provider.strip().lower()
        self.interval = interval
        self.timeout_s = timeout_s
        self.transport = transport
        if not self.provider:
            raise PriceProviderError("epexprijzen.nl vereist een leveranciersnaam")
        if self.interval not in ("quarterly", "hourly"):
            raise PriceProviderError("interval moet 'quarterly' of 'hourly' zijn")

    async def fetch(self, start: datetime, end: datetime, tz=DEFAULT_TZ) -> list[MarketPrice]:
        begin = ceil_to(ensure_utc(start), 15)
        finish = ensure_utc(end)
        url = f"{self.base_url}/prices/{self.provider}/{self.interval}"
        async with httpx.AsyncClient(
            timeout=self.timeout_s,
            headers={"User-Agent": "KD-Energy-Control/1.0"},
            transport=self.transport,
        ) as client:
            try:
                response = await client.get(url)
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    raise PriceProviderError(
                        f"epexprijzen.nl kent leverancier {self.provider!r} niet"
                    ) from exc
                raise PriceProviderError(f"epexprijzen.nl niet bereikbaar: {exc}") from exc
            except httpx.HTTPError as exc:
                raise PriceProviderError(f"epexprijzen.nl niet bereikbaar: {exc}") from exc
        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            raise PriceProviderError("epexprijzen.nl gaf geen geldige JSON") from exc
        if not isinstance(payload, dict) or not any(key in payload for key in ("today", "tomorrow")):
            message = payload.get("error") if isinstance(payload, dict) else "onbekend antwoord"
            raise PriceProviderError(f"epexprijzen.nl antwoord onbruikbaar: {message}")

        tax = float(payload.get("energy_tax") or 0.0)
        charge = float(payload.get("provider_charge") or 0.0)
        step = timedelta(minutes=15 if self.interval == "quarterly" else 60)
        prices: list[MarketPrice] = []
        for key in ("today", "tomorrow"):
            for block in payload.get(key) or []:
                try:
                    block_start = ensure_utc(
                        datetime.fromisoformat(str(block["t"]).replace("Z", "+00:00"))
                    )
                    all_in = float(block["price"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise PriceProviderError(f"ongeldig prijsblok in epexprijzen.nl-antwoord: {block!r}") from exc
                block_end = block_start + step
                if block_end <= begin or block_start >= finish:
                    continue
                # Benadering exclusief btw; de motor gebruikt all_in en de
                # aparte componenten voor de exacte berekening.
                market_excl_vat = (all_in - tax - charge) / 1.21
                prices.append(
                    MarketPrice(
                        start=block_start,
                        end=block_end,
                        eur_kwh_excl_vat=round(market_excl_vat, 8),
                        source=PriceSource.EPEXPRIJZEN,
                        all_in_eur_kwh=all_in,
                        energy_tax_incl_vat=tax,
                        supplier_charge_incl_vat=charge,
                    )
                )
        result = _dedupe_and_sort(prices)
        if not result:
            raise PriceProviderError("epexprijzen.nl leverde geen prijzen voor de gevraagde periode")
        return result


class StaticProvider:
    """Terugvalprijs voor periodes waarin de marktprijs (nog) niet bekend is."""

    name = "static"

    def __init__(self, price_eur_kwh: float = 0.10) -> None:
        self.price = price_eur_kwh

    async def fetch(self, start: datetime, end: datetime, tz=DEFAULT_TZ) -> list[MarketPrice]:
        begin = ceil_to(ensure_utc(start), 15)
        finish = ensure_utc(end)
        return [
            MarketPrice(start=slot, end=slot + timedelta(minutes=15), eur_kwh_excl_vat=self.price, source=PriceSource.FALLBACK)
            for slot in slot_grid(begin, finish)
        ]


class ManualPriceProvider:
    """Prijsbron voor handmatig ingevoerde of uit een bestand geladen prijzen."""

    name = "manual"

    def __init__(self, prices: list[MarketPrice]) -> None:
        self.prices = _dedupe_and_sort(prices)

    async def fetch(self, start: datetime, end: datetime, tz=DEFAULT_TZ) -> list[MarketPrice]:
        begin = ceil_to(ensure_utc(start), 15)
        finish = ensure_utc(end)
        return [price for price in self.prices if price.end > begin and price.start < finish]


def market_prices_from_rows(rows: list[dict[str, object]]) -> list[MarketPrice]:
    """Zet API/DB-regels om naar marktprijzen (handig voor tests en import)."""
    prices: list[MarketPrice] = []
    for row in rows:
        prices.append(
            MarketPrice(
                start=ensure_utc(datetime.fromisoformat(str(row["start"]).replace("Z", "+00:00"))),
                end=ensure_utc(datetime.fromisoformat(str(row["end"]).replace("Z", "+00:00"))),
                eur_kwh_excl_vat=float(str(row["price"])),
                source=PriceSource(str(row.get("source", "manual"))),
            )
        )
    return _dedupe_and_sort(prices)


def day_window(day: date, tz=DEFAULT_TZ) -> tuple[datetime, datetime]:
    return local_day_bounds(day, tz)


def debug_price_rows(prices: list[MarketPrice]) -> str:
    return json.dumps(
        [
            {"start": iso_z(price.start), "end": iso_z(price.end), "price": price.eur_kwh_excl_vat}
            for price in prices
        ]
    )
