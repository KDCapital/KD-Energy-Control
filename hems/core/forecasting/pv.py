"""Weers- en PV-voorspellingen.

Standaard wordt Open-Meteo gebruikt (geen API-sleutel, 15-minutenresolutie).
Forecast.Solar en Solcast zijn als alternatief beschikbaar. Zonder netwerk
schakelt de dienst terug op een clear-sky-model op basis van zonnehoek en
oriëntatie, zodat de optimizer altijd een volledige horizon heeft.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta

import httpx
from pydantic import BaseModel, Field, field_validator

from ...config import HemsConfig
from ..domain import ForecastPoint, ForecastSeries
from ..timeutil import UTC, ensure_utc, parse_datetime

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"


class WeatherPoint(BaseModel):
    ts: datetime
    ghi_w_m2: float = 0.0
    dni_w_m2: float = 0.0
    dhi_w_m2: float = 0.0
    temperature_c: float = 12.0
    cloud_pct: float = 0.0

    @field_validator("ts")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class WeatherForecast(BaseModel):
    points: list[WeatherPoint] = Field(default_factory=list)
    source: str = "open_meteo"
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("generated_at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    def at(self, moment: datetime) -> WeatherPoint:
        target = ensure_utc(moment).replace(second=0, microsecond=0)
        nearest = min(self.points, key=lambda point: abs((point.ts - target).total_seconds()), default=None)
        return nearest or WeatherPoint(ts=target)


class OpenMeteoProvider:
    name = "open_meteo"

    def __init__(self, timeout_s: float = 15.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.timeout_s = timeout_s
        self.transport = transport

    async def fetch(self, config: HemsConfig, start: datetime, end: datetime) -> WeatherForecast:
        params: dict[str, str | int | float] = {
            "latitude": config.forecast.latitude,
            "longitude": config.forecast.longitude,
            "minutely_15": "shortwave_radiation,direct_normal_irradiance,diffuse_radiation,temperature_2m,cloud_cover",
            "forecast_days": 4,
            "timezone": "UTC",
        }
        async with httpx.AsyncClient(timeout=self.timeout_s, transport=self.transport) as client:
            response = await client.get(OPEN_METEO_URL, params=params)
            response.raise_for_status()
            payload = response.json()
        block = payload.get("minutely_15") or payload.get("hourly") or {}
        times = block.get("time") or []
        ghi = block.get("shortwave_radiation") or []
        dni = block.get("direct_normal_irradiance") or []
        dhi = block.get("diffuse_radiation") or []
        temps = block.get("temperature_2m") or []
        clouds = block.get("cloud_cover") or []
        points: list[WeatherPoint] = []
        for index, raw_time in enumerate(times):
            try:
                ts = parse_datetime(str(raw_time))
            except ValueError:
                continue
            if ts < start - timedelta(hours=2) or ts > end + timedelta(hours=2):
                continue
            points.append(
                WeatherPoint(
                    ts=ts,
                    ghi_w_m2=float(ghi[index] or 0) if index < len(ghi) else 0.0,
                    dni_w_m2=float(dni[index] or 0) if index < len(dni) else 0.0,
                    dhi_w_m2=float(dhi[index] or 0) if index < len(dhi) else 0.0,
                    temperature_c=float(temps[index]) if index < len(temps) and temps[index] is not None else 12.0,
                    cloud_pct=float(clouds[index] or 0) if index < len(clouds) else 0.0,
                )
            )
        if not points:
            raise ValueError("Open-Meteo leverde geen bruikbare 15-minutenreeks")
        return WeatherForecast(points=points, source="open_meteo")


class ForecastSolarProvider:
    """Forecast.Solar levert direct PV-vermogen (W) per kwartier."""

    name = "forecast_solar"

    def __init__(self, base_url: str = "https://api.forecast.solar", timeout_s: float = 15.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.transport = transport

    async def fetch(self, config: HemsConfig, start: datetime, end: datetime) -> dict[datetime, float]:
        url = (
            f"{self.base_url}/estimate/{config.forecast.latitude}/{config.forecast.longitude}/"
            f"{config.forecast.tilt_deg}/{config.forecast.azimuth_deg}/{config.forecast.pv_kwp}"
        )
        async with httpx.AsyncClient(timeout=self.timeout_s, transport=self.transport) as client:
            response = await client.get(url)
            response.raise_for_status()
            payload = response.json()
        watts = payload.get("result", {}).get("watts", {})
        result: dict[datetime, float] = {}
        for raw_time, value in watts.items():
            try:
                result[parse_datetime(str(raw_time).replace(" ", "T"))] = max(0.0, float(value))
            except ValueError:
                continue
        if not result:
            raise ValueError("Forecast.Solar leverde geen watt-reeks")
        return result


class SolcastProvider:
    name = "solcast"

    def __init__(self, api_key: str, site_id: str, timeout_s: float = 20.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.api_key = api_key
        self.site_id = site_id
        self.timeout_s = timeout_s
        self.transport = transport

    async def fetch(self, config: HemsConfig, start: datetime, end: datetime) -> dict[datetime, float]:
        if not self.api_key or not self.site_id:
            raise ValueError("Solcast vereist een API-sleutel en site-id")
        url = f"https://api.solcast.com.au/rooftop_sites/{self.site_id}/forecasts"
        async with httpx.AsyncClient(timeout=self.timeout_s, transport=self.transport) as client:
            response = await client.get(url, params={"format": "json", "api_key": self.api_key})
            response.raise_for_status()
            payload = response.json()
        result: dict[datetime, float] = {}
        for item in payload.get("forecasts", []):
            try:
                ts = parse_datetime(str(item["period_end"]))
                result[ts - timedelta(minutes=15)] = max(0.0, float(item["pv_estimate"]) * 1000.0)
            except (KeyError, ValueError):
                continue
        if not result:
            raise ValueError("Solcast leverde geen forecast")
        return result


def clear_sky_weather(config: HemsConfig, start: datetime, end: datetime) -> WeatherForecast:
    """Eenvoudig clear-sky-alternatief zonder externe dienst."""
    points: list[WeatherPoint] = []
    cursor = start.replace(minute=(start.minute // 15) * 15, second=0, microsecond=0)
    while cursor < end:
        elevation = _solar_elevation(cursor, config.forecast.latitude, config.forecast.longitude)
        sin_elevation = max(0.0, math.sin(math.radians(elevation)))
        ghi = 950.0 * (sin_elevation**1.15) if sin_elevation > 0 else 0.0
        points.append(
            WeatherPoint(
                ts=cursor,
                ghi_w_m2=ghi,
                dni_w_m2=ghi * 0.75,
                dhi_w_m2=ghi * 0.25,
                temperature_c=12.0,
                cloud_pct=0.0,
            )
        )
        cursor += timedelta(minutes=15)
    return WeatherForecast(points=points, source="clear_sky")


def _solar_elevation(moment: datetime, latitude: float, longitude: float) -> float:
    day_of_year = moment.timetuple().tm_yday
    declination = 23.45 * math.sin(math.radians(360.0 / 365.0 * (284 + day_of_year)))
    hour = moment.hour + moment.minute / 60.0
    hour_angle = 15.0 * (hour - 12.0)
    lat_rad = math.radians(latitude)
    dec_rad = math.radians(declination)
    elevation = math.degrees(
        math.asin(
            math.sin(lat_rad) * math.sin(dec_rad)
            + math.cos(lat_rad) * math.cos(dec_rad) * math.cos(math.radians(hour_angle))
        )
    )
    return elevation


def pv_power_from_weather(
    weather: WeatherForecast,
    slots: list[datetime],
    config: HemsConfig,
) -> list[float]:
    """Bereken PV-vermogen per kwartier met pvlib; valt terug op een eenvoudig model."""
    try:
        import pandas as pd
        import pvlib

        times = pd.DatetimeIndex([slot.replace(tzinfo=UTC) for slot in slots])
        solar_position = pvlib.solarposition.get_solarposition(times, config.forecast.latitude, config.forecast.longitude)
        points = [weather.at(slot) for slot in slots]
        ghi = pd.Series([point.ghi_w_m2 for point in points], index=times)
        dni = pd.Series([point.dni_w_m2 for point in points], index=times)
        dhi = pd.Series([point.dhi_w_m2 for point in points], index=times)
        poa = pvlib.irradiance.get_total_irradiance(
            surface_tilt=config.forecast.tilt_deg,
            surface_azimuth=config.forecast.azimuth_deg,
            solar_zenith=solar_position["apparent_zenith"],
            solar_azimuth=solar_position["azimuth"],
            dni=dni,
            ghi=ghi,
            dhi=dhi,
        )["poa_global"]
        factor = (1.0 - config.forecast.system_loss_pct / 100.0) * config.forecast.pv_kwp
        values = [max(0.0, float(value) * factor) for value in poa.fillna(0.0).tolist()]
        limit = config.forecast.pv_kwp * 1100.0
        return [min(limit, round(value, 1)) for value in values]
    except Exception:
        values = []
        for slot in slots:
            point = weather.at(slot)
            elevation = _solar_elevation(slot, config.forecast.latitude, config.forecast.longitude)
            if elevation <= 0:
                values.append(0.0)
                continue
            plane = max(0.0, math.cos(math.radians(elevation - (90.0 - config.forecast.tilt_deg))))
            power = point.ghi_w_m2 * config.forecast.pv_kwp * (1.0 - config.forecast.system_loss_pct / 100.0) * (0.55 + 0.45 * plane)
            values.append(max(0.0, round(power, 1)))
        return values


def weather_series(weather: WeatherForecast, slots: list[datetime]) -> tuple[ForecastSeries, ForecastSeries]:
    temperature = ForecastSeries(
        kind="temperature",
        points=[ForecastPoint(ts=slot, value=round(weather.at(slot).temperature_c, 2)) for slot in slots],
        source=weather.source,
        unit="°C",
    )
    irradiance = ForecastSeries(
        kind="irradiance",
        points=[ForecastPoint(ts=slot, value=round(weather.at(slot).ghi_w_m2, 1)) for slot in slots],
        source=weather.source,
        unit="W/m²",
    )
    return temperature, irradiance


def apply_pv_provider_forecast(
    config: HemsConfig,
    slots: list[datetime],
    mapping: dict[datetime, float],
) -> list[float]:
    values: list[float] = []
    for slot in slots:
        nearest = min(mapping, key=lambda ts: abs((ts - slot).total_seconds()), default=None)
        values.append(max(0.0, mapping.get(nearest, 0.0)) if nearest else 0.0)
    return values


__all__ = [
    "ForecastSolarProvider",
    "OpenMeteoProvider",
    "SolcastProvider",
    "WeatherForecast",
    "WeatherPoint",
    "apply_pv_provider_forecast",
    "clear_sky_weather",
    "pv_power_from_weather",
    "weather_series",
]
