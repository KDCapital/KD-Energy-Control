"""Nederlandse tariefmotor.

De motor rekent marktprijzen om naar de werkelijke marginale inkoop- en
verkoopprijs per kwartier, inclusief:

* energiebelasting (2026: € 0,1108/kWh incl. btw, 2027: € 0,1065/kWh),
* 21% btw,
* leveranciersopslag en inkoopkosten,
* terugleververgoeding, wettelijke ondergrens en terugleverkosten,
* saldering tot en met 31 december 2026 (lokale tijd),
* uurcontracten door middeling van vier kwartierprijzen,
* zomer-/wintertijd via een strikt UTC-rooster.

Alle uitkomsten zijn ``PriceSlot``-objecten met een volledige uitsplitsing in
``components``, zodat de webinterface en declaraties elk bedrag kunnen tonen.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from ...config import CapacityTariff, HemsConfig, TaxTable, capacity_tariff_for, tax_table_for
from ..domain import ContractType, PriceSeries, PriceSlot, PriceSource
from ..timeutil import DEFAULT_TZ, UTC, ceil_to, ensure_utc, local_date, slot_grid
from .providers import MarketPrice, PriceProviderError

SALDERING_END = datetime(2026, 12, 31, 23, 0, tzinfo=UTC)
QUARTER_MINUTES = 15


class TariffEngine:
    def __init__(self, config: HemsConfig, tz: ZoneInfo | None = None) -> None:
        self.config = config
        self.tz = tz or ZoneInfo(config.site.timezone or DEFAULT_TZ.key)

    # -- fiscale hulpfuncties -------------------------------------------------

    def tax_table(self, moment: datetime) -> TaxTable:
        year = self.config.tariffs.tax_year or local_date(moment, self.tz).year
        table = tax_table_for(year)
        vat = self.config.tariffs.vat_override_pct
        tax = self.config.tariffs.energy_tax_override_eur_kwh_incl_vat
        if vat is None and tax is None:
            return table
        effective_vat = vat if vat is not None else table.vat_pct
        effective_tax = tax if tax is not None else table.energy_tax_electricity_incl_vat
        return table.model_copy(
            update={
                "vat_pct": effective_vat,
                "energy_tax_electricity_incl_vat": effective_tax,
                "year": year,
            }
        )

    def saldering_active(self, moment: datetime) -> bool:
        if not self.config.tariffs.saldering_enabled:
            return False
        if ensure_utc(moment) >= SALDERING_END:
            return False
        if self.config.tariffs.contract_type in (
            ContractType.DYNAMIC_QUARTER,
            ContractType.DYNAMIC_HOUR,
        ):
            return self.config.tariffs.saldering_applies_dynamic
        return True

    # -- tariefberekening -----------------------------------------------------

    def _dynamic_prices(
        self,
        market_eur_kwh: float,
        moment: datetime,
        *,
        all_in_eur_kwh: float | None = None,
        energy_tax_incl_vat: float | None = None,
        supplier_charge_incl_vat: float | None = None,
    ) -> tuple[float, float, dict[str, float], float]:
        tariffs = self.config.tariffs
        table = self.tax_table(moment)
        vat = table.vat_factor

        if all_in_eur_kwh is not None:
            # epexprijzen.nl levert een all-in prijs inclusief btw,
            # energiebelasting en leveranciersopslag. We nemen die prijs één
            # op één over en splitsen haar voor de weergave uit.
            tax_incl = (
                energy_tax_incl_vat
                if energy_tax_incl_vat is not None
                else table.energy_tax_electricity_incl_vat
            )
            charge_incl = supplier_charge_incl_vat or 0.0
            tax_excl = tax_incl / vat
            charge_excl = charge_incl / vat
            market_excl = all_in_eur_kwh / vat - tax_excl - charge_excl
            import_price = all_in_eur_kwh
            supply = market_excl + charge_excl
            export_gross = market_excl + tariffs.export_fee_eur_kwh
            if tariffs.export_fee_pct_of_supply is not None:
                export_gross = max(export_gross, tariffs.export_fee_pct_of_supply * supply)
            export_price = export_gross - tariffs.teruglever_kosten_eur_kwh
            vat_amount = import_price - (market_excl + charge_excl + tax_excl)
            components = {
                "market": round(market_excl, 6),
                "supplier_markup": round(charge_excl, 6),
                "purchase_fee": 0.0,
                "energy_tax": round(tax_excl, 6),
                "vat": round(vat_amount, 6),
                "export_fee": round(tariffs.export_fee_eur_kwh, 6),
                "teruglever_kosten": round(tariffs.teruglever_kosten_eur_kwh, 6),
                "all_in": round(all_in_eur_kwh, 6),
            }
            return round(import_price, 6), round(export_price, 6), components, round(market_excl, 8)

        supply = market_eur_kwh + tariffs.supplier_markup_eur_kwh + tariffs.purchase_fee_eur_kwh
        tax_excl = table.energy_tax_electricity_excl_vat
        import_price = (supply + tax_excl) * vat

        export_gross = market_eur_kwh + tariffs.export_fee_eur_kwh
        if tariffs.export_fee_pct_of_supply is not None:
            export_gross = max(export_gross, tariffs.export_fee_pct_of_supply * supply)
        export_price = export_gross - tariffs.teruglever_kosten_eur_kwh

        vat_amount = import_price - (supply + tax_excl)
        components = {
            "market": round(market_eur_kwh, 6),
            "supplier_markup": round(tariffs.supplier_markup_eur_kwh, 6),
            "purchase_fee": round(tariffs.purchase_fee_eur_kwh, 6),
            "energy_tax": round(tax_excl, 6),
            "vat": round(vat_amount, 6),
            "export_fee": round(tariffs.export_fee_eur_kwh, 6),
            "teruglever_kosten": round(tariffs.teruglever_kosten_eur_kwh, 6),
        }
        return round(import_price, 6), round(export_price, 6), components, round(market_eur_kwh, 8)

    def _fixed_prices(self, moment: datetime) -> tuple[float, float, dict[str, float]]:
        tariffs = self.config.tariffs
        table = self.tax_table(moment)
        vat = table.vat_factor
        tax_excl = table.energy_tax_electricity_excl_vat
        import_price = tariffs.fixed_import_eur_kwh
        supply_excl = max(0.0, import_price / vat - tax_excl)

        export_price = tariffs.fixed_export_eur_kwh
        if tariffs.export_fee_pct_of_supply is not None:
            export_price = max(export_price, tariffs.export_fee_pct_of_supply * supply_excl)
        if tariffs.enforce_export_minimum:
            export_price = max(export_price, tariffs.export_fee_min_pct_of_supply * supply_excl)
        export_price -= tariffs.teruglever_kosten_eur_kwh

        components = {
            "energy_tax": round(tax_excl, 6),
            "vat": round(import_price - import_price / vat, 6),
            "supply": round(supply_excl, 6),
            "export_fee": round(export_price + tariffs.teruglever_kosten_eur_kwh, 6),
            "teruglever_kosten": round(tariffs.teruglever_kosten_eur_kwh, 6),
        }
        return round(import_price, 6), round(export_price, 6), components

    def price_for(
        self,
        start: datetime,
        end: datetime,
        market_eur_kwh: float,
        *,
        source: PriceSource = PriceSource.MANUAL,
        all_in_eur_kwh: float | None = None,
        energy_tax_incl_vat: float | None = None,
        supplier_charge_incl_vat: float | None = None,
    ) -> PriceSlot:
        start, end = ensure_utc(start), ensure_utc(end)
        effective_market = market_eur_kwh
        if self.config.tariffs.is_dynamic:
            import_price, export_price, components, effective_market = self._dynamic_prices(
                market_eur_kwh,
                start,
                all_in_eur_kwh=all_in_eur_kwh,
                energy_tax_incl_vat=energy_tax_incl_vat,
                supplier_charge_incl_vat=supplier_charge_incl_vat,
            )
        else:
            import_price, export_price, components = self._fixed_prices(start)

        saldering = self.saldering_active(start)
        if saldering:
            components["saldering"] = round(import_price - export_price, 6)
            export_price = import_price

        return PriceSlot(
            start=start,
            end=end,
            import_eur_kwh=round(import_price, 6),
            export_eur_kwh=round(export_price, 6),
            market_eur_kwh=round(effective_market, 6),
            components=components,
            source=source,
            saldering=saldering,
        )

    # -- series ---------------------------------------------------------------

    def _match_market(self, slot_start: datetime, market: list[MarketPrice]) -> MarketPrice | None:
        for price in market:
            if price.start <= slot_start < price.end:
                return price
        return None

    def _hourly_market(self, starts: list[datetime], market: list[MarketPrice]) -> dict[datetime, MarketPrice]:
        grouped: dict[datetime, list[MarketPrice]] = defaultdict(list)
        for start in starts:
            block = self._match_market(start, market)
            if block is None:
                continue
            grouped[start.replace(minute=0, second=0, microsecond=0)].append(block)
        return {
            hour: self._average_market(blocks, hour, hour + timedelta(hours=1))
            for hour, blocks in grouped.items()
            if blocks
        }

    @staticmethod
    def _average_market(blocks: list[MarketPrice], start: datetime, end: datetime) -> MarketPrice:
        def average(attribute: str) -> float | None:
            values = [
                value
                for block in blocks
                if (value := getattr(block, attribute)) is not None
            ]
            return sum(values) / len(values) if values else None

        return MarketPrice(
            start=start,
            end=end,
            eur_kwh_excl_vat=sum(block.eur_kwh_excl_vat for block in blocks) / len(blocks),
            source=blocks[0].source,
            all_in_eur_kwh=average("all_in_eur_kwh"),
            energy_tax_incl_vat=average("energy_tax_incl_vat"),
            supplier_charge_incl_vat=average("supplier_charge_incl_vat"),
        )

    def build(
        self,
        market: list[MarketPrice],
        start: datetime,
        end: datetime,
        *,
        fallback_market_eur_kwh: float | None = None,
        source: PriceSource | None = None,
    ) -> PriceSeries:
        """Bouw een complete, aaneengesloten prijsreeks voor [start, end)."""
        begin = ceil_to(ensure_utc(start), QUARTER_MINUTES)
        finish = ensure_utc(end)
        if finish <= begin:
            raise ValueError("einde moet na start liggen")
        starts = slot_grid(begin, finish, QUARTER_MINUTES)
        known = [item.eur_kwh_excl_vat for item in market]
        fallback = fallback_market_eur_kwh
        if fallback is None:
            fallback = median(known) if known else max(0.0, self.config.tariffs.fixed_import_eur_kwh / 1.21)
        if not market:
            raise PriceProviderError("geen marktprijzen beschikbaar")

        hourly = self.config.tariffs.contract_type == ContractType.DYNAMIC_HOUR
        hour_prices = self._hourly_market(starts, market) if hourly else {}

        slots: list[PriceSlot] = []
        missing = 0
        warnings: list[str] = []
        for slot_start in starts:
            block = self._match_market(slot_start, market)
            metadata: MarketPrice | None = None
            if hourly:
                hour_start = slot_start.replace(minute=0, second=0, microsecond=0)
                metadata = hour_prices.get(hour_start)
                market_price = metadata.eur_kwh_excl_vat if metadata is not None else fallback
                covered = metadata is not None
            elif block is not None:
                metadata = block
                market_price = block.eur_kwh_excl_vat
                covered = True
            else:
                market_price = fallback
                covered = False
            if not covered:
                missing += 1
            effective_source = (
                metadata.source if metadata is not None else PriceSource.FALLBACK
            ) if source is None else source
            slots.append(
                self.price_for(
                    slot_start,
                    slot_start + timedelta(minutes=QUARTER_MINUTES),
                    market_price,
                    source=effective_source,
                    all_in_eur_kwh=metadata.all_in_eur_kwh if metadata else None,
                    energy_tax_incl_vat=metadata.energy_tax_incl_vat if metadata else None,
                    supplier_charge_incl_vat=metadata.supplier_charge_incl_vat if metadata else None,
                )
            )

        if missing:
            warnings.append(
                f"{missing} van {len(starts)} kwartieren hadden geen marktprijs; terugvalprijs "
                f"€ {fallback:.4f}/kWh gebruikt."
            )
        if hourly:
            warnings.append("Uurcontract: vier kwartierprijzen zijn per lokaal klokuur gemiddeld.")
        if self.config.tariffs.saldering_remaining_kwh is not None:
            warnings.append(
                "Jaarcap voor saldering is geconfigureerd maar wordt niet per kwartier afgekapt; "
                "de optimizer ziet de volledige periode tot 1 januari 2027."
            )
        return PriceSeries(
            slots=slots,
            source=source or (market[0].source if market else PriceSource.FALLBACK),
            warnings=warnings,
        )

    def capacity_tariff(self, year: int | None = None) -> CapacityTariff | None:
        chosen = year or self.config.tariffs.tax_year or datetime.now(UTC).year
        return capacity_tariff_for(self.config.grid.operator, chosen)

    def standing_charges_year(self, year: int | None = None) -> float:
        tariff = self.capacity_tariff(year)
        if tariff is None:
            return 0.0
        value = (
            tariff.heavy_connection_eur_year_excl_vat
            if self.config.grid.heavy_connection
            else tariff.light_connection_eur_year_excl_vat
        )
        return value * (1 + self.tax_table(datetime(year or datetime.now(UTC).year, 1, 2, tzinfo=UTC)).vat_pct / 100)


class PriceService:
    """Haalt prijzen op bij de geconfigureerde bron en valt gecontroleerd terug."""

    def __init__(self, config: HemsConfig, tz: ZoneInfo | None = None) -> None:
        self.config = config
        self.tz = tz or ZoneInfo(config.site.timezone or DEFAULT_TZ.key)
        self.engine = TariffEngine(config, self.tz)

    async def get_prices(self, start: datetime, end: datetime) -> PriceSeries:
        from .providers import (
            EnergyZeroProvider,
            EntsoeProvider,
            EpexPrijzenProvider,
            PriceProviderError,
            StaticProvider,
        )

        warnings: list[str] = []
        market: list[MarketPrice] = []
        if self.config.tariffs.price_source == PriceSource.EPEXPRIJZEN:
            interval = (
                "hourly"
                if self.config.tariffs.contract_type == ContractType.DYNAMIC_HOUR
                else "quarterly"
            )
            try:
                market = await EpexPrijzenProvider(
                    self.config.tariffs.epexprijzen_api_url,
                    self.config.tariffs.epexprijzen_provider,
                    interval,
                ).fetch(start, end, self.tz)
            except PriceProviderError as exc:
                warnings.append(f"epexprijzen.nl mislukt: {exc}")
            if not market:
                # Gecontroleerde terugval op EnergyZero als de open API tijdelijk
                # niet bereikbaar is.
                try:
                    market = await EnergyZeroProvider(self.config.tariffs.price_api_url).fetch(start, end, self.tz)
                    warnings.append("Teruggevallen op EnergyZero voor deze prijscyclus.")
                except PriceProviderError as exc:
                    warnings.append(f"EnergyZero-terugval mislukt: {exc}")
        elif self.config.tariffs.price_source == PriceSource.ENERGYZERO:
            try:
                market = await EnergyZeroProvider(self.config.tariffs.price_api_url).fetch(start, end, self.tz)
            except PriceProviderError as exc:
                warnings.append(f"EnergyZero mislukt: {exc}")
        elif self.config.tariffs.price_source == PriceSource.ENTSOE:
            try:
                market = await EntsoeProvider(
                    self.config.tariffs.entsoe_token, self.config.tariffs.entsoe_area
                ).fetch(start, end, self.tz)
            except PriceProviderError as exc:
                warnings.append(f"ENTSO-E mislukt: {exc}")

        if not market and self.config.tariffs.entsoe_token:
            try:
                market = await EntsoeProvider(
                    self.config.tariffs.entsoe_token, self.config.tariffs.entsoe_area
                ).fetch(start, end, self.tz)
            except PriceProviderError as exc:
                warnings.append(f"ENTSO-E mislukt: {exc}")

        if not market:
            fallback_market = max(0.0, self.config.tariffs.fixed_import_eur_kwh / 1.21)
            market = await StaticProvider(fallback_market).fetch(start, end, self.tz)
            warnings.append("Geen marktprijzen beschikbaar; statische terugvalprijs gebruikt.")

        series = self.engine.build(market, start, end)
        series.warnings = warnings + series.warnings
        return series


__all__ = [
    "SALDERING_END",
    "PriceProviderError",
    "PriceService",
    "TariffEngine",
]
