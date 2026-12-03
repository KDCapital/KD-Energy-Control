"""Voorspeltests: weersbron, PV-model, baseload en thermisch model."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import httpx
import pytest

from hems.config import APP_DEFAULT_CONFIG, DEFAULT_CONFIG
from hems.core.domain import AssetConfig, AssetKind, AssetLimits, Capability
from hems.core.forecasting.baseload import BaseloadForecaster, default_profile_w
from hems.core.forecasting.service import ForecastService
from hems.core.forecasting.thermal import ThermalModel
from hems.core.ledger import LedgerStore
from hems.core.timeutil import UTC, local_day_bounds, quarter_floor
from hems.storage.database import Database


def slots_for(day: date) -> list[datetime]:
    start, end = local_day_bounds(day)
    return [start + timedelta(minutes=15 * i) for i in range(int((end - start).total_seconds() // 900))]


def open_meteo_payload(slots: list[datetime]) -> dict:
    times = [slot.strftime("%Y-%m-%dT%H:%M") for slot in slots]
    ghi = []
    for slot in slots:
        hour = slot.hour + slot.minute / 60
        value = max(0.0, 800.0 * (1.0 - abs(hour - 12.5) / 6.0))
        ghi.append(round(value, 1))
    return {
        "minutely_15": {
            "time": times,
            "shortwave_radiation": ghi,
            "direct_normal_irradiance": [value * 0.75 for value in ghi],
            "diffuse_radiation": [value * 0.25 for value in ghi],
            "temperature_2m": [10.0] * len(slots),
            "cloud_cover": [20.0] * len(slots),
        }
    }


@pytest.mark.asyncio
async def test_forecast_bundle_with_open_meteo() -> None:
    slots = slots_for(date(2027, 6, 21))
    payload = open_meteo_payload(slots)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    service = ForecastService(DEFAULT_CONFIG, transport=httpx.MockTransport(handler))
    bundle = await service.build(slots[0], slots)
    assert len(bundle.pv_w) == len(slots)
    assert len(bundle.baseload_w) == len(slots)
    assert len(bundle.temperature_c) == len(slots)
    assert bundle.weather_source == "open_meteo"
    assert bundle.pv_w[48] > 0
    assert bundle.pv_w[0] == 0
    assert all(value > 0 for value in bundle.baseload_w)
    assert min(bundle.pv_w) >= 0


@pytest.mark.asyncio
async def test_forecast_falls_back_to_clear_sky_without_network() -> None:
    slots = slots_for(date(2027, 6, 21))

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    service = ForecastService(DEFAULT_CONFIG, transport=httpx.MockTransport(handler))
    bundle = await service.build(slots[0], slots)
    assert bundle.weather_source == "clear_sky"
    assert any("clear-sky" in warning for warning in bundle.warnings)
    assert bundle.pv_w[48] > 0
    assert bundle.pv_w[0] == 0


@pytest.mark.asyncio
async def test_forecast_survives_invalid_json() -> None:
    slots = slots_for(date(2027, 6, 21))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="geen json")

    service = ForecastService(DEFAULT_CONFIG, transport=httpx.MockTransport(handler))
    bundle = await service.build(slots[0], slots)
    assert bundle.weather_source == "clear_sky"


def test_baseload_profile_has_day_pattern() -> None:
    config = DEFAULT_CONFIG
    forecaster = BaseloadForecaster(config)
    slots = slots_for(date(2027, 1, 15))
    values, source = forecaster.predict(slots)
    assert source == "profile"
    assert all(value > 0 for value in values)
    night = values[12]  # 03:00 lokaal
    evening = values[76]  # 19:00 lokaal
    assert evening > night
    assert default_profile_w(datetime(2027, 1, 15, 19, tzinfo=UTC)) > default_profile_w(
        datetime(2027, 1, 15, 3, tzinfo=UTC)
    )


def test_baseload_learns_from_ledger(tmp_path) -> None:
    store = LedgerStore(Database(f"sqlite:///{tmp_path / 'x.db'}"))
    start = datetime.now(UTC) - timedelta(days=7)
    from hems.core.domain import LedgerInterval

    for index in range(120):
        interval_start = quarter_floor(start + timedelta(minutes=15 * index))
        store.save_energy_interval(
            {
                "interval_start": interval_start,
                "interval_end": interval_start + timedelta(minutes=15),
                "grid_import_kwh": 0.25,
                "grid_export_kwh": 0.0,
                "solar_kwh": 0.0,
                "battery_charge_kwh": 0.0,
                "battery_discharge_kwh": 0.0,
                "ev_kwh": 0.0,
                "heat_pump_kwh": 0.0,
                "baseload_kwh": 0.5,
                "import_price_eur_kwh": 0.3,
                "export_price_eur_kwh": 0.05,
                "cost_eur": 0.075,
                "detail": {},
            },
            [
                LedgerInterval(
                    interval_start=interval_start,
                    interval_end=interval_start + timedelta(minutes=15),
                    asset_id="baseload",
                    grid_kwh=0.5,
                    total_kwh=0.5,
                    cost_eur=0.15,
                )
            ],
        )
    forecaster = BaseloadForecaster(DEFAULT_CONFIG, store)
    values, _ = forecaster.predict(slots_for(date(2027, 1, 15))[:8])
    assert all(value > 0 for value in values)


def test_thermal_model_heats_and_cools() -> None:
    model = ThermalModel(building_heat_capacity_kwh_per_k=5.0, heat_loss_w_per_k=200.0, cop=3.0)
    warm = model.indoor_step(18.0, 0.0, 2.0, 1.0)
    cold = model.indoor_step(18.0, 0.0, 0.0, 1.0)
    assert warm > 18.0
    assert cold < 18.0
    schedule = model.simulate_indoor(19.0, [5.0] * 8, [0.0] * 8)
    assert len(schedule) == 9
    assert schedule[-1] < schedule[0]


def test_read_only_heat_pump_counts_towards_baseload() -> None:
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.assets.append(
        AssetConfig(
            id="heat_pump",
            name="Weheat",
            kind=AssetKind.HEAT_PUMP,
            adapter="ha_bridge_x",
            capabilities=[Capability.MEASURE_POWER, Capability.READ_TEMPERATURE],
            limits=AssetLimits(phases=1),
        )
    )
    row = {"baseload_kwh": 1.0, "heat_pump_kwh": 2.0}
    forecaster = BaseloadForecaster(config)
    assert forecaster._target_kwh(row) == pytest.approx(3.0)

    config.assets[-1].capabilities = [Capability.SET_ON_OFF]
    controllable = BaseloadForecaster(config)
    assert controllable._target_kwh(row) == pytest.approx(1.0)
