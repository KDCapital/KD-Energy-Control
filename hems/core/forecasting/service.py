"""Orkestratie van alle voorspelstromen voor één MPC-horizon."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

import httpx
from pydantic import BaseModel, Field, field_validator

from ...config import HemsConfig
from ..domain import ForecastPoint, ForecastSeries
from ..ledger.store import LedgerStore
from ..timeutil import UTC, ensure_utc
from .baseload import BaseloadForecaster
from .pv import (
    ForecastSolarProvider,
    OpenMeteoProvider,
    SolcastProvider,
    WeatherForecast,
    apply_pv_provider_forecast,
    clear_sky_weather,
    pv_power_from_weather,
    weather_series,
)
from .thermal import ThermalModel

logger = logging.getLogger(__name__)


class ForecastBundle(BaseModel):
    slots: list[datetime]
    pv_w: list[float]
    baseload_w: list[float]
    temperature_c: list[float]
    pv_series: ForecastSeries
    baseload_series: ForecastSeries
    weather_source: str = "clear_sky"
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    warnings: list[str] = Field(default_factory=list)

    @field_validator("slots")
    @classmethod
    def _utc(cls, values: list[datetime]) -> list[datetime]:
        return [ensure_utc(value) for value in values]

    @field_validator("generated_at")
    @classmethod
    def _generated(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    def model_post_init(self, __context: object) -> None:
        count = len(self.slots)
        for name, values in (
            ("pv_w", self.pv_w),
            ("baseload_w", self.baseload_w),
            ("temperature_c", self.temperature_c),
        ):
            if len(values) != count:
                raise ValueError(f"{name} heeft {len(values)} waarden voor {count} slots")


class ForecastService:
    def __init__(
        self,
        config: HemsConfig,
        store: LedgerStore | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.transport = transport
        self.baseload = BaseloadForecaster(config, store)
        self.thermal = ThermalModel.from_config(config)

    async def _weather(self, start: datetime, end: datetime, warnings: list[str]) -> WeatherForecast:
        provider = self.config.forecast.weather_provider
        if provider == "knmi":
            warnings.append("KNMI-koppeling vereist een datasetkeuze; Open-Meteo wordt als weersbron gebruikt.")
            provider = "open_meteo"
        if provider == "manual":
            return clear_sky_weather(self.config, start, end)
        try:
            return await OpenMeteoProvider(transport=self.transport).fetch(self.config, start, end)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            warnings.append(f"Weersverwachting mislukt ({exc}); clear-sky-terugval gebruikt.")
            return clear_sky_weather(self.config, start, end)

    async def _pv(
        self,
        weather: WeatherForecast,
        slots: list[datetime],
        start: datetime,
        end: datetime,
        warnings: list[str],
    ) -> tuple[list[float], str]:
        provider = self.config.forecast.pv_provider
        if provider in ("forecast_solar", "solcast"):
            try:
                if provider == "forecast_solar":
                    mapping = await ForecastSolarProvider(
                        self.config.forecast.forecast_solar_url, transport=self.transport
                    ).fetch(self.config, start, end)
                else:
                    mapping = await SolcastProvider(
                        self.config.forecast.solcast_api_key,
                        self.config.forecast.solcast_site_id,
                        transport=self.transport,
                    ).fetch(self.config, start, end)
                return apply_pv_provider_forecast(self.config, slots, mapping), provider
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                warnings.append(f"PV-bron {provider} mislukt ({exc}); fysiek model gebruikt.")
        if provider == "knmi":
            warnings.append("KNMI-PV-bron valt terug op het fysieke PVLib-model met Open-Meteo-straling.")
        return pv_power_from_weather(weather, slots, self.config), "pvlib"

    async def build(self, now: datetime, slots: list[datetime]) -> ForecastBundle:
        now = ensure_utc(now)
        if not slots:
            raise ValueError("geen slots voor voorspelling")
        warns: list[str] = []
        step = (slots[-1] - slots[-2]) if len(slots) > 1 else timedelta(minutes=15)
        start, end = slots[0], slots[-1] + step
        weather = await self._weather(start, end, warns)
        pv_values, pv_source = await self._pv(weather, slots, start, end, warns)
        temperature_series, _ = weather_series(weather, slots)
        temperatures = [point.value for point in temperature_series.points]
        pv_series = ForecastSeries(
            kind="pv",
            points=[ForecastPoint(ts=slot, value=round(value, 1)) for slot, value in zip(slots, pv_values, strict=True)],
            source=pv_source,
            unit="W",
            quality=0.75 if weather.source != "clear_sky" else 0.35,
            warnings=list(warns),
        )
        baseload_values, baseload_source = self.baseload.predict(slots, temperatures)
        baseload_series = ForecastSeries(
            kind="baseload",
            points=[ForecastPoint(ts=slot, value=round(value, 1)) for slot, value in zip(slots, baseload_values, strict=True)],
            source=baseload_source,
            unit="W",
            quality=0.7 if baseload_source == "ml" else 0.4,
        )
        bundle = ForecastBundle(
            slots=slots,
            pv_w=pv_values,
            baseload_w=baseload_values,
            temperature_c=temperatures,
            pv_series=pv_series,
            baseload_series=baseload_series,
            weather_source=weather.source,
            warnings=warns,
        )
        if self.store is not None:
            try:
                self.store.save_forecast(pv_series)
                self.store.save_forecast(baseload_series)
                self.store.save_forecast(temperature_series)
            except Exception as exc:  # pragma: no cover - databasefout mag voorspelling niet blokkeren
                logger.warning("Voorspelling opslaan mislukt: %s", exc)
        return bundle


__all__ = ["ForecastBundle", "ForecastService", "ThermalModel"]
