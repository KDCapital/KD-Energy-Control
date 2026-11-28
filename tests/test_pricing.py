from __future__ import annotations

from datetime import date, datetime, timedelta

import httpx
import pytest

from hems.config import DEFAULT_CONFIG, HemsConfig, PriceSource
from hems.core.domain import PriceSeries, PriceSlot
from hems.core.pricing.engine import SALDERING_END, PriceService, TariffEngine
from hems.core.pricing.providers import (
    EnergyZeroProvider,
    MarketPrice,
    StaticProvider,
)
from hems.core.timeutil import UTC, local_day_bounds, local_day_quarters


def config(**tariff_updates) -> HemsConfig:
    data = DEFAULT_CONFIG.model_dump(mode="json")
    data["tariffs"]["contract_type"] = "dynamic_quarter"
    data["tariffs"]["supplier_markup_eur_kwh"] = 0.02
    data["tariffs"]["purchase_fee_eur_kwh"] = 0.0
    data["tariffs"]["export_fee_eur_kwh"] = 0.0
    data["tariffs"]["teruglever_kosten_eur_kwh"] = 0.0
    data["tariffs"]["saldering_enabled"] = True
    data["tariffs"].update(tariff_updates)
    return HemsConfig.model_validate(data)


def quarter_blocks(start: datetime, hours: int = 24, price: float = 0.10) -> list[MarketPrice]:
    return [
        MarketPrice(start=start + timedelta(minutes=15 * i), end=start + timedelta(minutes=15 * (i + 1)), eur_kwh_excl_vat=price, source=PriceSource.ENERGYZERO)
        for i in range(hours * 4)
    ]


def test_dynamic_import_2026_includes_tax_and_vat() -> None:
    engine = TariffEngine(config(contract_type="dynamic_quarter", tax_year=2026))
    slot = engine.price_for(datetime(2026, 6, 1, 12, tzinfo=UTC), datetime(2026, 6, 1, 12, 15, tzinfo=UTC), 0.10)
    # (0,10 markt + 0,02 opslag + 0,1108/1,21 energiebelasting) * 1,21
    expected = (0.10 + 0.02 + 0.1108 / 1.21) * 1.21
    assert slot.import_eur_kwh == pytest.approx(expected, abs=1e-6)
    assert slot.import_eur_kwh == pytest.approx(0.2560, abs=1e-4)
    assert slot.components["energy_tax"] == pytest.approx(0.091570, abs=1e-6)
    assert slot.components["vat"] == pytest.approx((0.12 + 0.091570) * 0.21, abs=1e-5)
    assert slot.export_eur_kwh == pytest.approx(0.10, abs=1e-6)


def test_dynamic_import_2027_tax_rate() -> None:
    engine = TariffEngine(config(contract_type="dynamic_quarter", tax_year=2027))
    slot = engine.price_for(datetime(2027, 2, 1, 12, tzinfo=UTC), datetime(2027, 2, 1, 12, 15, tzinfo=UTC), 0.10)
    assert slot.import_eur_kwh == pytest.approx(0.12 * 1.21 + 0.1065, abs=1e-6)
    assert slot.components["energy_tax"] == pytest.approx(0.1065 / 1.21, abs=1e-6)


def test_dynamic_saldering_is_off_by_default_after_new_year() -> None:
    engine = TariffEngine(config(contract_type="dynamic_quarter"))
    before = engine.price_for(SALDERING_END - timedelta(minutes=15), SALDERING_END, 0.10)
    after = engine.price_for(SALDERING_END, SALDERING_END + timedelta(minutes=15), 0.20)
    assert before.saldering is False
    assert after.saldering is False
    assert after.import_eur_kwh > before.import_eur_kwh


def test_fixed_contract_saldering_until_local_midnight() -> None:
    cfg = config(contract_type="fixed", fixed_import_eur_kwh=0.30, fixed_export_eur_kwh=0.05, tax_year=2027)
    engine = TariffEngine(cfg)
    before = engine.price_for(datetime(2026, 12, 31, 22, 45, tzinfo=UTC), datetime(2026, 12, 31, 23, 0, tzinfo=UTC), 0.05)
    edge = engine.price_for(datetime(2026, 12, 31, 23, 0, tzinfo=UTC), datetime(2026, 12, 31, 23, 15, tzinfo=UTC), 0.05)
    assert before.saldering is True
    assert before.export_eur_kwh == before.import_eur_kwh == pytest.approx(0.30)
    assert edge.saldering is False
    assert edge.import_eur_kwh == pytest.approx(0.30)
    assert edge.export_eur_kwh < edge.import_eur_kwh


def test_fixed_export_floor_fifty_percent_after_saldering() -> None:
    cfg = config(
        contract_type="fixed",
        fixed_import_eur_kwh=0.30,
        fixed_export_eur_kwh=0.01,
        teruglever_kosten_eur_kwh=0.02,
        tax_year=2027,
    )
    engine = TariffEngine(cfg)
    slot = engine.price_for(datetime(2027, 3, 1, 12, tzinfo=UTC), datetime(2027, 3, 1, 12, 15, tzinfo=UTC), 0.05)
    supply_excl = 0.30 / 1.21 - 0.1065 / 1.21
    expected = 0.5 * supply_excl - 0.02
    assert slot.export_eur_kwh == pytest.approx(expected, abs=1e-6)


def test_negative_market_price_passes_through() -> None:
    engine = TariffEngine(config(contract_type="dynamic_quarter", tax_year=2027))
    slot = engine.price_for(datetime(2027, 4, 1, 12, tzinfo=UTC), datetime(2027, 4, 1, 12, 15, tzinfo=UTC), -0.40)
    assert slot.import_eur_kwh < 0
    assert slot.export_eur_kwh == pytest.approx(-0.40, abs=1e-6)


def test_teruglever_kosten_reduce_export() -> None:
    cfg = config(contract_type="dynamic_quarter", tax_year=2027, teruglever_kosten_eur_kwh=0.03)
    engine = TariffEngine(cfg)
    slot = engine.price_for(datetime(2027, 5, 1, 12, tzinfo=UTC), datetime(2027, 5, 1, 12, 15, tzinfo=UTC), 0.09)
    assert slot.export_eur_kwh == pytest.approx(0.06, abs=1e-6)
    assert slot.export_eur_kwh < slot.import_eur_kwh


@pytest.mark.asyncio
async def test_hourly_contract_averages_four_quarters() -> None:
    cfg = config(contract_type="dynamic_hour", tax_year=2026)
    engine = TariffEngine(cfg)
    start = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
    market = [
        MarketPrice(start + timedelta(minutes=15 * i), start + timedelta(minutes=15 * (i + 1)), price, PriceSource.ENERGYZERO)
        for i, price in enumerate([0.10, 0.20, 0.30, 0.40])
    ]
    series = engine.build(market, start, start + timedelta(hours=1))
    assert len(series.slots) == 4
    prices = {slot.import_eur_kwh for slot in series.slots}
    assert len(prices) == 1
    expected = (0.25 + 0.02 + 0.1108 / 1.21) * 1.21
    assert series.slots[0].import_eur_kwh == pytest.approx(expected, abs=1e-6)
    assert all(slot.market_eur_kwh == pytest.approx(0.25) for slot in series.slots)


@pytest.mark.asyncio
async def test_dst_spring_day_has_92_quarters_and_no_gaps() -> None:
    day = date(2026, 3, 29)
    start, end = local_day_bounds(day)
    market = await StaticProvider(0.10).fetch(start - timedelta(hours=2), end + timedelta(hours=2))
    series = TariffEngine(config(contract_type="dynamic_quarter")).build(market, start, end)
    assert len(series.slots) == 92
    assert series.slots[0].start == start
    assert series.slots[-1].end == end
    for previous, current in zip(series.slots, series.slots[1:], strict=False):
        assert current.start - previous.end == timedelta(0)


@pytest.mark.asyncio
async def test_dst_autumn_day_has_100_quarters_and_no_duplicates() -> None:
    day = date(2026, 10, 25)
    start, end = local_day_bounds(day)
    market = await StaticProvider(0.10).fetch(start - timedelta(hours=2), end + timedelta(hours=2))
    series = TariffEngine(config(contract_type="dynamic_quarter")).build(market, start, end)
    assert len(series.slots) == 100
    assert len({slot.start for slot in series.slots}) == 100
    assert len(local_day_quarters(day)) == 100


@pytest.mark.asyncio
async def test_missing_prices_are_filled_with_warning() -> None:
    cfg = config(contract_type="dynamic_quarter")
    engine = TariffEngine(cfg)
    start = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    market = quarter_blocks(start, hours=1, price=0.10)
    series = engine.build(market, start, start + timedelta(hours=2))
    assert len(series.slots) == 8
    assert any("geen marktprijs" in warning for warning in series.warnings)
    assert series.slots[-1].source == PriceSource.FALLBACK


@pytest.mark.asyncio
async def test_energyzero_provider_parses_public_api() -> None:
    start = datetime(2026, 11, 27, 0, 0, tzinfo=UTC)
    blocks = [
        {
            "start": (start + timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end": (start + timedelta(minutes=15 * (i + 1))).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "price": {"value": "0.12345" if i % 2 == 0 else "-0.0123"},
        }
        for i in range(96)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["energyType"] == "ENERGY_TYPE_ELECTRICITY"
        assert request.url.params["interval"] == "INTERVAL_QUARTER"
        return httpx.Response(200, json={"base": blocks})

    provider = EnergyZeroProvider(transport=httpx.MockTransport(handler))
    prices = await provider.fetch(start, start + timedelta(hours=6))
    assert prices
    assert prices[0].start == start
    assert prices[0].eur_kwh_excl_vat == pytest.approx(0.12345)
    assert any(price.eur_kwh_excl_vat < 0 for price in prices)


@pytest.mark.asyncio
async def test_price_service_falls_back_without_network() -> None:
    cfg = config(contract_type="dynamic_quarter")
    cfg.tariffs.price_source = PriceSource.MANUAL
    service = PriceService(cfg)
    start = datetime(2027, 1, 1, tzinfo=UTC)
    series = await service.get_prices(start, start + timedelta(hours=2))
    assert len(series.slots) == 8
    assert any("statische terugvalprijs" in warning for warning in series.warnings)


def test_price_series_lookup() -> None:
    slot = PriceSlot(
        start=datetime(2027, 1, 1, tzinfo=UTC),
        end=datetime(2027, 1, 1, 0, 15, tzinfo=UTC),
        import_eur_kwh=0.25,
        export_eur_kwh=0.05,
    )
    series = PriceSeries(slots=[slot])
    assert series.at(datetime(2027, 1, 1, 0, 10, tzinfo=UTC)) is slot
    assert series.at(datetime(2027, 1, 1, 1, 0, tzinfo=UTC)) is None
    with pytest.raises(ValueError):
        series.values_for([datetime(2027, 1, 1, 1, 0, tzinfo=UTC)])


@pytest.mark.asyncio
async def test_epexprijzen_provider_normalizes_all_in_price() -> None:
    from hems.core.pricing.providers import EpexPrijzenProvider

    start = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
    payload = {
        "today": [
            {"t": (start + timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"), "price": 0.333162}
            for i in range(8)
        ],
        "energy_tax": 0.11085,
        "provider_charge": 0.02242,
        "spot_coefficient": 1,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/prices/energyzero/quarterly")
        return httpx.Response(200, json=payload)

    provider = EpexPrijzenProvider(provider="energyzero", transport=httpx.MockTransport(handler))
    prices = await provider.fetch(start, start + timedelta(hours=2))
    assert len(prices) == 8
    assert prices[0].all_in_eur_kwh == pytest.approx(0.333162)
    assert prices[0].energy_tax_incl_vat == pytest.approx(0.11085)
    assert prices[0].supplier_charge_incl_vat == pytest.approx(0.02242)
    assert prices[0].eur_kwh_excl_vat == pytest.approx((0.333162 - 0.11085 - 0.02242) / 1.21, abs=1e-6)
    assert prices[0].source == PriceSource.EPEXPRIJZEN


@pytest.mark.asyncio
async def test_epexprijzen_all_in_price_is_used_verbatim() -> None:
    from hems.core.pricing.providers import EpexPrijzenProvider

    cfg = config(contract_type="dynamic_quarter", tax_year=2026)
    start = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
    payload = {
        "today": [
            {"t": (start + timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"), "price": 0.333162}
            for i in range(8)
        ],
        "energy_tax": 0.11085,
        "provider_charge": 0.02242,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    provider = EpexPrijzenProvider(provider="energyzero", transport=httpx.MockTransport(handler))
    market = await provider.fetch(start, start + timedelta(hours=2))
    series = TariffEngine(cfg).build(market, start, start + timedelta(hours=2))
    slot = series.slots[0]
    assert slot.import_eur_kwh == pytest.approx(0.333162, abs=1e-6)
    assert slot.components["market"] + slot.components["supplier_markup"] + slot.components["energy_tax"] + slot.components["vat"] == pytest.approx(slot.import_eur_kwh, abs=1e-6)
    assert slot.market_eur_kwh == pytest.approx((0.333162 - 0.11085 - 0.02242) / 1.21, abs=1e-6)


@pytest.mark.asyncio
async def test_epexprijzen_hourly_contract_keeps_all_in_price() -> None:
    from hems.core.pricing.providers import EpexPrijzenProvider

    cfg = config(contract_type="dynamic_hour", tax_year=2026)
    start = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
    payload = {
        "today": [
            {"t": (start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M:%SZ"), "price": 0.30 + i * 0.01}
            for i in range(3)
        ],
        "energy_tax": 0.11085,
        "provider_charge": 0.02,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/quarterly") is False
        return httpx.Response(200, json=payload)

    provider = EpexPrijzenProvider(provider="energyzero", interval="hourly", transport=httpx.MockTransport(handler))
    market = await provider.fetch(start, start + timedelta(hours=3))
    series = TariffEngine(cfg).build(market, start, start + timedelta(hours=3))
    assert series.slots[0].import_eur_kwh == pytest.approx(0.30, abs=1e-6)
    assert series.slots[4].import_eur_kwh == pytest.approx(0.31, abs=1e-6)
