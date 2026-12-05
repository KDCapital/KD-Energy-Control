"""FastAPI-backend en statische webinterface.

De API is bewust dun: alle domeinlogica zit in ``hems.core`` en ``hems.runtime``.
Authenticatie is optioneel; binnen Home Assistant Ingress wordt de request door
de Supervisor vertrouwd. Zonder Ingress en met een ingestelde token is een
Bearer-token of login-cookie verplicht.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import itertools
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..config import (
    CAPACITY_TARIFFS,
    TAX_TABLES,
    VERSION,
    AdapterConfig,
    HemsConfig,
    Settings,
    VehicleProfile,
    save_config,
)
from ..core.backtest import run_backtest
from ..core.domain import (
    AssetConfig,
    AssetKind,
    AssetLimits,
    Capability,
    CommandAction,
    ControlCommand,
    ControlSource,
    DeclarationReport,
    HealthResponse,
    StrategyName,
)
from ..core.ere import JouloClient, JouloError, fetch_ere_price
from ..core.ledger import LedgerStore, declaration_to_csv, declaration_to_pdf, period_bounds
from ..core.ledger.compensation import average_rate
from ..core.ledger.overview import build_overview
from ..core.pricing.catalog import VERIFIED_ON, provider_payload
from ..core.timeutil import DEFAULT_TZ, UTC, local_day_bounds, parse_datetime
from ..plugins.contract import DeviceCategory, DiscoveredDevice
from ..plugins.ha_bridge.discovery import fetch_states
from ..plugins.registry import plugin_for, plugin_manifests
from ..runtime.engine import HemsRuntime
from ..runtime.vehicle_soc import _ha_credentials

logger = logging.getLogger(__name__)

def _resolve_web_dir() -> Path:
    """Vind de webmap in bron-, Docker- en HA App-installaties.

    Bij een non-editable install staat ``hems`` in ``site-packages``; de webmap
    staat dan niet naast de package maar in ``/app/web`` (Docker) of in de
    projectroot (ontwikkeling). Daarom zoeken we op meerdere bekende plekken.
    """
    configured = os.getenv("HEMS_WEB_DIR")
    if configured:
        return Path(configured)
    candidates = [
        Path(__file__).resolve().parents[2] / "web",
        Path.cwd() / "web",
        Path("/app/web"),
        Path(__file__).resolve().parent / "web",
    ]
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return candidates[0]


WEB_DIR = _resolve_web_dir()
AUTH_COOKIE = "hems_auth"


class LoginRequest(BaseModel):
    token: str = Field(min_length=1, max_length=512)


class CommandRequest(BaseModel):
    action: CommandAction
    value: float | None = None
    reason: str = "Handmatige bediening via webinterface"
    force: bool = True


class StrategyRequest(BaseModel):
    strategy: StrategyName


class EvModeRequest(BaseModel):
    mode: Literal["off", "pv", "min_pv", "fast", "smart"]


class BatteryManualRequest(BaseModel):
    mode: Literal["auto", "charge", "discharge"]


class VehicleSelectionRequest(BaseModel):
    vehicle_id: str


class VehicleProfilesRequest(BaseModel):
    vehicles: list[VehicleProfile]
    active_vehicle: str = ""


class CompensationPreviewRequest(BaseModel):
    mode: str = "fixed"
    rate_eur_kwh: float = 0.0
    dynamic_surcharge_eur_kwh: float = 0.0
    dynamic_surcharge_pct: float = 0.0
    dynamic_interval: str = "hour"
    backup_rate_eur_kwh: float = 0.0


class DiscoveryScanRequest(BaseModel):
    subnet: str | None = None


class PairRequest(BaseModel):
    plugin_id: str
    host: str
    port: int = 443
    serial: str = ""
    product: str = ""
    tls_hostname: str = ""
    api_version: str = "2"


class SetupPreviewRequest(BaseModel):
    plugin_id: str
    model: str = ""
    transport: str = ""
    host: str = ""
    port: int = 0
    unit_id: int = 1
    device: str = ""
    baudrate: int = 9600
    parity: str = "N"
    stopbits: int = 1
    token: str = ""
    api_version: str = "2"
    options: dict[str, Any] = Field(default_factory=dict)


class SetupAssetsRequest(BaseModel):
    plugin_id: str
    model: str = ""
    host: str = ""
    port: int = 0
    options: dict[str, Any] = Field(default_factory=dict)


class SetupCompleteRequest(SetupPreviewRequest):
    name: str = ""
    asset_names: dict[str, str] = {}


class RegisterReadRequest(BaseModel):
    address: int = Field(ge=0, le=65535)
    count: int = Field(default=64, ge=1, le=125)


class DeyeTestRequest(BaseModel):
    action: Literal[
        "allow_remote",
        "cycle",
        "hold",
        "charge",
        "charge_high",
        "discharge",
        "watchdog",
        "ramp_charge",
        "ramp_discharge",
    ]
    power_w: float = Field(default=300.0, ge=0.0, le=12000.0)
    duration_s: float = Field(default=20.0, ge=2.0, le=300.0)
    settle_s: float = Field(default=10.0, ge=0.0, le=30.0)
    confirm: bool = False


class SetupUpdateRequest(SetupCompleteRequest):
    enabled: bool = True


class AddDiscoveredDeviceRequest(BaseModel):
    plugin_id: str
    host: str
    port: int = 443
    serial: str = ""
    product: str = ""
    token: str = ""
    name: str = ""
    tls_hostname: str = ""
    asset_id: str = ""
    as_grid: bool = True
    verify_tls: bool = True
    api_version: str = "2"


def _disable_unconfigured_devices(config: HemsConfig) -> None:
    """Schakel een device-configuratie uit als er geen asset meer voor is."""
    kinds = {asset.kind for asset in config.assets}
    if AssetKind.BATTERY not in kinds:
        config.battery.enabled = False
    if AssetKind.EV_CHARGER not in kinds:
        config.ev.enabled = False
    if AssetKind.HEAT_PUMP not in kinds:
        config.heat_pump.enabled = False


def _model(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def _public_config(config: HemsConfig) -> dict[str, Any]:
    data = _model(config)
    ere = data.get("ere")
    if isinstance(ere, dict):
        ere["api_token_set"] = bool(ere.get("api_token"))
        ere["api_token"] = ""
    return data


def _redact_config(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(part in lowered for part in ("token", "password", "secret", "api_key")):
                cleaned[key] = ""
            else:
                cleaned[key] = _redact_config(item)
        return cleaned
    if isinstance(value, list):
        return [_redact_config(item) for item in value]
    return value


def _client_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    explicit = request.headers.get("x-hems-token", "")
    if explicit:
        return explicit
    return request.cookies.get(AUTH_COOKIE, "")


def _is_trusted_ingress(request: Request, settings: Settings) -> bool:
    return bool(
        settings.trust_ingress
        and (request.headers.get("x-ingress-path") or request.headers.get("x-hass-source"))
    )


def _is_admin(request: Request, settings: Settings) -> bool:
    """Beheerder = geen token ingesteld (legacy) of het juiste token/cookie."""
    if not settings.auth_token:
        return True
    return hmac.compare_digest(_client_token(request), settings.auth_token)


def _period(period: str | None, tz=DEFAULT_TZ) -> tuple[datetime, datetime]:
    now_local = datetime.now(tz)
    value = (period or "today").strip().lower()
    if value in ("today", "vandaag"):
        return local_day_bounds(now_local.date(), tz)
    if value in ("yesterday", "gisteren"):
        return local_day_bounds(now_local.date() - timedelta(days=1), tz)
    if value in ("month", "deze-maand", "maand"):
        return period_bounds(now_local.strftime("%Y-%m"))
    if value in ("week", "7d", "7-dagen"):
        start = now_local - timedelta(days=7)
        return start.astimezone(UTC), now_local.astimezone(UTC)
    if value in ("30d", "30-dagen"):
        start = now_local - timedelta(days=30)
        return start.astimezone(UTC), now_local.astimezone(UTC)
    try:
        return period_bounds(period or "today")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _integrate_kwh(points: list[tuple[datetime, float]]) -> float:
    """Integreer een vermogensreeks naar kWh met trapeziumregel."""
    total = 0.0
    ordered = sorted(points, key=lambda item: item[0])
    for (t0, v0), (t1, v1) in itertools.pairwise(ordered):
        hours = (t1 - t0).total_seconds() / 3600.0
        if hours > 0:
            total += (v0 + v1) / 2.0 * hours / 1000.0
    return round(total, 3)


def _daily_counter_delta(
    points: list[tuple[datetime, float]],
    start: datetime,
) -> float | None:
    """Dagdelta van een cumulatieve energieteller; None bij reset/geen data."""
    ordered = sorted(points, key=lambda item: item[0])
    before = [value for ts, value in ordered if ts <= start]
    after = [value for ts, value in ordered if ts > start]
    if before:
        baseline = before[-1]
    elif after:
        baseline = after[0]
    else:
        return None
    if not after:
        return None
    delta = after[-1] - baseline
    if delta < 0.0:
        return None
    return round(delta, 3)


def _integrate_cost(
    store: Any,
    points: list[tuple[datetime, float]],
    start: datetime,
    end: datetime,
) -> float:
    """Integreer vermogen naar kosten met de prijs per kwartier."""
    total = 0.0
    ordered = sorted(points, key=lambda item: item[0])
    for (t0, v0), (t1, v1) in itertools.pairwise(ordered):
        left = max(t0, start)
        right = min(t1, end)
        if right <= left:
            continue
        energy = (v0 + v1) / 2.0 * (right - left).total_seconds() / 3600.0 / 1000.0
        price = store.price_at(left + (right - left) / 2)
        if price is not None:
            total += energy * float(price.import_eur_kwh)
    return round(total, 3)


def _standing_charges(runtime: HemsRuntime, start: datetime, end: datetime) -> float:
    days = max(0.0, (end - start).total_seconds() / 86400.0)
    yearly = runtime.price_service.engine.standing_charges_year()
    return yearly * days / 365.0


def create_app(
    runtime: HemsRuntime,
    settings: Settings,
    store: LedgerStore,
    *,
    start_runtime: bool = True,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_runtime:
            await runtime.start()
        yield
        if start_runtime:
            await runtime.stop()

    app = FastAPI(
        title="KD Energy Control",
        version=VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.runtime = runtime
    app.state.store = store
    app.state.settings = settings
    ere_cache: dict[str, Any] = {"payload": None, "at": 0.0, "price": None, "price_at": 0.0}

    def _clear_ere_cache() -> None:
        ere_cache.update(payload=None, at=0.0, price=None, price_at=0.0)

    @app.middleware("http")
    async def security_and_auth(request: Request, call_next):
        path = request.url.path
        public = (
            path == "/"
            or path.startswith("/static")
            or path.startswith("/api/auth/")
            or path == "/api/health"
            or path in ("/favicon.svg", "/manifest.webmanifest")
        )
        if (
            not public
            and request.method not in ("GET", "HEAD", "OPTIONS")
            and not _is_admin(request, settings)
        ):
            return JSONResponse(
                status_code=403,
                content={"detail": "Alleen beheerders mogen wijzigingen aanbrengen", "auth_required": True},
            )
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        elif path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response

    # ------------------------------------------------------------------
    # Authenticatie en gezondheid
    # ------------------------------------------------------------------
    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        database_ok = True
        try:
            store.db.scalar("SELECT 1", default=1)
        except Exception:
            database_ok = False
        status = runtime.status()
        payload = HealthResponse(
            status="ok" if database_ok and not status.warnings else "degraded",
            version=VERSION,
            uptime_s=round((datetime.now(UTC) - runtime.started_at).total_seconds(), 1),
            database=database_ok,
            optimizer=not status.setup_required and bool(runtime.config.assets) and runtime.optimizer_status.feasible,
            adapters=runtime.adapters.health_map(),
        )
        data = payload.model_dump(mode="json")
        data["auth_required"] = bool(settings.auth_token)
        data["safe_mode"] = bool(settings.safe_mode)
        data["mode"] = runtime.mode
        return data

    @app.get("/api/auth/status")
    async def auth_status(request: Request) -> dict[str, Any]:
        return {
            "auth_required": bool(settings.auth_token),
            "authenticated": _is_admin(request, settings),
            "admin": _is_admin(request, settings),
            "role": "admin" if _is_admin(request, settings) else "viewer",
            "ingress": _is_trusted_ingress(request, settings),
        }

    @app.post("/api/auth/login")
    async def login(body: LoginRequest, response: Response) -> dict[str, Any]:
        if not settings.auth_token:
            return {"ok": True, "auth_required": False}
        if not hmac.compare_digest(body.token, settings.auth_token):
            raise HTTPException(status_code=401, detail="Onjuiste toegangscode")
        response.set_cookie(
            AUTH_COOKIE,
            settings.auth_token,
            httponly=True,
            samesite="strict",
            max_age=60 * 60 * 24 * 30,
        )
        return {"ok": True, "role": "admin"}

    @app.post("/api/auth/logout")
    async def logout(response: Response) -> dict[str, Any]:
        response.delete_cookie(AUTH_COOKIE)
        return {"ok": True}

    # ------------------------------------------------------------------
    # Status, configuratie en meta
    # ------------------------------------------------------------------
    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        return _model(runtime.status())

    @app.get("/api/config")
    async def get_config(request: Request) -> dict[str, Any]:
        public = _public_config(runtime.config)
        if not _is_admin(request, settings):
            public = _redact_config(public)
        return {
            "config": public,
            "restart_required": runtime.restart_required,
            "mode": runtime.mode,
        }

    @app.put("/api/config")
    async def put_config(config: HemsConfig) -> dict[str, Any]:
        if not config.ere.api_token:
            config.ere.api_token = runtime.config.ere.api_token
        try:
            save_config(config, settings.resolved_config_file)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Configuratie opslaan mislukt: {exc}") from exc
        restart = await runtime.apply_config(config)
        _clear_ere_cache()
        store.audit("ui", "config_updated", {"restart_required": restart})
        return {"ok": True, "restart_required": restart, "config": _public_config(config)}

    async def _ere_client() -> JouloClient:
        cfg = runtime.config.ere
        if cfg.provider.strip().lower() not in ("", "joulo"):
            raise HTTPException(status_code=400, detail="Alleen de Joulo-provider is geconfigureerd")
        if not cfg.api_token:
            raise HTTPException(status_code=400, detail="Joulo API-token ontbreekt")
        return JouloClient(cfg.api_token, cfg.base_url)

    async def _ere_payload(force: bool = False) -> dict[str, Any]:
        cfg = runtime.config.ere
        if not cfg.api_token:
            return {"enabled": True, "configured": False, "provider": cfg.provider, "position": None, "price": None}
        now = time.monotonic()
        ttl = max(60, min(86400, int(cfg.refresh_interval_s)))
        if not force and ere_cache["payload"] is not None and now - float(ere_cache["at"]) < ttl:
            return dict(ere_cache["payload"])
        try:
            client = await _ere_client()
            position = await client.ere_position(datetime.now(UTC).year)
            try:
                energy = await client.energy()
            except JouloError:
                energy = None
            price = None
            if not force and ere_cache["price"] is not None and now - float(ere_cache["price_at"]) < 3600:
                price = ere_cache["price"]
            else:
                try:
                    price = await fetch_ere_price(cfg.price_url)
                    ere_cache["price"] = price
                    ere_cache["price_at"] = now
                except JouloError:
                    price = None
        except JouloError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        payload = {
            "enabled": True,
            "configured": True,
            "provider": "joulo",
            "position": position,
            "energy": energy,
            "price": price,
            "fetched_at": datetime.now(UTC).isoformat(),
        }
        ere_cache["payload"] = payload
        ere_cache["at"] = now
        return payload

    @app.get("/api/ere")
    async def ere_status() -> dict[str, Any]:
        return await _ere_payload(False)

    @app.post("/api/ere/refresh")
    async def ere_refresh() -> dict[str, Any]:
        return await _ere_payload(True)

    @app.get("/api/ere/price")
    async def ere_price() -> dict[str, Any]:
        cfg = runtime.config.ere
        now = time.monotonic()
        if ere_cache["price"] is not None and now - float(ere_cache["price_at"]) < 300:
            return {"ok": True, "price": ere_cache["price"]}
        try:
            price = await fetch_ere_price(cfg.price_url)
        except JouloError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        ere_cache["price"] = price
        ere_cache["price_at"] = now
        return {"ok": True, "price": price}

    @app.post("/api/compensation/preview")
    async def compensation_preview(body: CompensationPreviewRequest) -> dict[str, Any]:
        mode = body.mode if body.mode in ("fixed", "dynamic") else "fixed"
        interval = body.dynamic_interval if body.dynamic_interval in ("hour", "quarter") else "hour"
        now = datetime.now(UTC)
        if interval == "hour":
            start = now.replace(minute=0, second=0, microsecond=0)
            end = start + timedelta(hours=1)
        else:
            current = store.price_at(now)
            if current is not None:
                start, end = current.start, current.end
            else:
                start = now.replace(minute=(now.minute // 15) * 15, second=0, microsecond=0)
                end = start + timedelta(minutes=15)
        series = runtime.prices
        slots = series.between(start, end) if series.slots else []
        if not slots:
            slots = store.price_series(start, end).slots
        if mode == "fixed":
            rate = max(0.0, body.rate_eur_kwh)
            market = None
            using_backup = False
        else:
            market_prices = [(slot.market_eur_kwh, slot.duration_h) for slot in slots if slot.market_eur_kwh is not None]
            market = (
                sum(float(price) * duration for price, duration in market_prices) / sum(duration for _, duration in market_prices)
                if market_prices and sum(duration for _, duration in market_prices) > 0
                else None
            )
            using_backup = market is None or abs(market) < 1e-9
            calculated = average_rate(
                slots,
                mode="dynamic",
                fixed_rate_eur_kwh=body.rate_eur_kwh,
                surcharge_eur_kwh=body.dynamic_surcharge_eur_kwh,
                surcharge_pct=body.dynamic_surcharge_pct,
                backup_rate_eur_kwh=body.backup_rate_eur_kwh,
                interval=interval,
            )
            rate = calculated if calculated is not None else max(0.0, body.backup_rate_eur_kwh)
        return {
            "ok": True,
            "mode": mode,
            "interval": interval,
            "rate_eur_kwh": round(rate, 6),
            "market_price_eur_kwh": round(market, 6) if market is not None else None,
            "surcharge_eur_kwh": body.dynamic_surcharge_eur_kwh,
            "surcharge_pct": body.dynamic_surcharge_pct,
            "backup_rate_eur_kwh": body.backup_rate_eur_kwh,
            "using_backup": using_backup,
            "market_start": start.isoformat(),
            "market_end": end.isoformat(),
            "slots": len(slots),
        }

    @app.get("/api/meta")
    async def meta() -> dict[str, Any]:
        return {
            "version": VERSION,
            "strategies": [{"value": item.value, "label": _strategy_label(item)} for item in StrategyName],
            "contract_types": ["dynamic_quarter", "dynamic_hour", "fixed"],
            "tax_tables": {str(year): _model(table) for year, table in TAX_TABLES.items()},
            "capacity_tariffs": {f"{operator}_{year}": _model(tariff) for (operator, year), tariff in CAPACITY_TARIFFS.items()},
            "operators": ["liander", "enexis", "stedin", "custom"],
            "price_sources": ["epexprijzen", "manual"],
            "epexprijzen_providers": provider_payload(),
            "epexprijzen_verified": VERIFIED_ON,
            "demo": runtime.demo,
            "auth_required": bool(settings.auth_token),
            "restart_required": runtime.restart_required,
            "data_dir": str(settings.data_dir),
        }

    @app.get("/api/vehicles")
    async def vehicles() -> dict[str, Any]:
        return {
            "vehicles": [_model(vehicle) for vehicle in runtime.config.ev.vehicles],
            "active_vehicle": runtime.config.ev.active_vehicle,
        }

    @app.get("/api/vehicles/ha-entities")
    async def vehicle_ha_entities() -> dict[str, Any]:
        credentials = _ha_credentials(runtime.config)
        if credentials is None:
            return {"entities": [], "error": "Geen Home Assistant URL/token gevonden."}
        url, token, verify = credentials
        try:
            states = await fetch_states(url, token, verify=verify)
        except Exception as exc:
            return {"entities": [], "error": str(exc)}
        entities: list[dict[str, Any]] = []
        for entity_id, payload in states.items():
            attributes = payload.get("attributes") or {}
            unit = str(attributes.get("unit_of_measurement") or "")
            device_class = str(attributes.get("device_class") or "")
            name = str(attributes.get("friendly_name") or entity_id)
            binary_plug = entity_id.startswith("binary_sensor.") and any(
                keyword in name.lower()
                for keyword in ("plug", "stekker", "charging", "laden", "connected")
            )
            if unit not in ("%", "km") and device_class not in ("battery", "distance") and not binary_plug:
                continue
            entities.append(
                {
                    "entity_id": entity_id,
                    "name": name,
                    "state": payload.get("state"),
                    "unit": unit,
                    "device_class": device_class,
                }
            )
        entities.sort(key=lambda item: str(item["entity_id"]))
        return {"entities": entities, "error": ""}

    @app.put("/api/ev/vehicle")
    async def set_ev_vehicle(body: VehicleSelectionRequest) -> dict[str, Any]:
        config = runtime.config.model_copy(deep=True)
        ids = {vehicle.id for vehicle in config.ev.vehicles}
        if body.vehicle_id not in ids:
            raise HTTPException(status_code=404, detail="Onbekende auto")
        config.ev.active_vehicle = body.vehicle_id
        runtime._active_vehicle_override = None
        save_config(config, settings.resolved_config_file)
        await runtime.apply_config(config)
        store.audit("ui", "ev_vehicle_changed", {"vehicle": body.vehicle_id})
        if config.ev.mode == "smart":
            task = asyncio.create_task(runtime.run_optimizer())
            task.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)
        return {"ok": True, "active_vehicle": body.vehicle_id}

    @app.put("/api/vehicles")
    async def set_vehicles(body: VehicleProfilesRequest) -> dict[str, Any]:
        if not body.vehicles:
            raise HTTPException(status_code=400, detail="Minimaal één auto is verplicht")
        config = runtime.config.model_copy(deep=True)
        config.ev.vehicles = body.vehicles
        ids = {vehicle.id for vehicle in body.vehicles}
        config.ev.active_vehicle = body.active_vehicle if body.active_vehicle in ids else body.vehicles[0].id
        try:
            save_config(config, settings.resolved_config_file)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Configuratie opslaan mislukt: {exc}") from exc
        await runtime.apply_config(config)
        store.audit("ui", "vehicles_updated", {"count": len(body.vehicles)})
        return {"ok": True, "vehicles": [_model(vehicle) for vehicle in config.ev.vehicles], "active_vehicle": config.ev.active_vehicle}

    @app.post("/api/battery/manual")
    async def battery_manual(body: BatteryManualRequest) -> dict[str, Any]:
        try:
            mode = await runtime.set_battery_manual(body.mode)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        store.audit("ui", "battery_manual_mode", {"mode": mode})
        return {"ok": True, "mode": mode}

    @app.put("/api/ev/mode")
    async def set_ev_mode(body: EvModeRequest) -> dict[str, Any]:
        config = runtime.config.model_copy(deep=True)
        config.ev.mode = body.mode
        try:
            save_config(config, settings.resolved_config_file)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Configuratie opslaan mislukt: {exc}") from exc
        await runtime.apply_config(config)
        store.audit("ui", "ev_mode_changed", {"mode": body.mode})
        if body.mode == "smart":
            task = asyncio.create_task(runtime.run_optimizer())
            task.add_done_callback(
                lambda done: done.exception() if not done.cancelled() else None
            )
        return {"ok": True, "mode": body.mode}

    @app.put("/api/strategy")
    async def set_strategy(body: StrategyRequest) -> dict[str, Any]:
        config = runtime.config.model_copy(deep=True)
        config.optimizer.strategy = body.strategy
        save_config(config, settings.resolved_config_file)
        await runtime.apply_config(config)
        store.audit("ui", "strategy_changed", {"strategy": body.strategy.value})
        return {"ok": True, "strategy": body.strategy}

    # ------------------------------------------------------------------
    # Prijzen, voorspelling en planning
    # ------------------------------------------------------------------
    @app.get("/api/prices")
    async def prices(hours: int = Query(48, ge=1, le=168)) -> dict[str, Any]:
        now = datetime.now(UTC)
        series = runtime.prices
        if not series.slots:
            series = store.price_series(now - timedelta(hours=1), now + timedelta(hours=hours))
        return {
            "series": _model(series),
            "current": _model(store.price_at(now)) if store.price_at(now) else None,
            "negative_slots": sum(1 for slot in series.slots if slot.import_eur_kwh < 0),
        }

    @app.get("/api/forecast")
    async def forecast() -> dict[str, Any]:
        if runtime.forecast is not None:
            return _model(runtime.forecast)
        pv = store.latest_forecast("pv")
        baseload = store.latest_forecast("baseload")
        temperature = store.latest_forecast("temperature")
        return {
            "pv_series": _model(pv) if pv else None,
            "baseload_series": _model(baseload) if baseload else None,
            "temperature_series": _model(temperature) if temperature else None,
        }

    @app.get("/api/plan")
    async def plan() -> dict[str, Any]:
        latest = runtime.latest_plan()
        return {"plan": _model(latest), "optimizer": _model(runtime.optimizer_status)}

    @app.get("/api/plan/history")
    async def plan_history(limit: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
        return {"plans": store.plan_history(limit)}

    @app.post("/api/plan/run")
    async def run_plan() -> dict[str, Any]:
        plan = await runtime.run_optimizer()
        return {"ok": plan is not None, "plan": _model(plan), "optimizer": _model(runtime.optimizer_status)}

    # ------------------------------------------------------------------
    # Apparaten
    # ------------------------------------------------------------------
    @app.get("/api/devices")
    async def devices() -> dict[str, Any]:
        states = {state.asset_id: state for state in runtime.house.assets}
        items = []
        for asset in runtime.config.assets:
            state = states.get(asset.id)
            items.append(
                {
                    "config": _model(asset),
                    "state": _model(state) if state else None,
                    "adapter_health": runtime.adapters.health_map().get(asset.adapter, "unknown"),
                    "writable": bool(
                        {Capability.SET_POWER, Capability.SET_CURRENT, Capability.SET_ON_OFF, Capability.CURTAIL}
                        & set(asset.capabilities)
                    ),
                }
            )
        return {"devices": items, "adapters": runtime.adapters.health_map()}

    @app.get("/api/heatpump")
    async def heatpump() -> dict[str, Any]:
        """Actuele warmtepomp, dag- en seizoenscijfers en een 24-uursreeks."""
        empty: dict[str, Any] = {
            "asset": None,
            "state": None,
            "extra": {},
            "health": "unknown",
            "read_only": True,
            "today": {"electric_kwh": 0.0, "heat_kwh": 0.0, "cost_eur": 0.0, "cop": None},
            "season": {"electric_kwh": None, "heat_kwh": None, "cop": None},
            "series": {"ts": [], "power_w": [], "cop": []},
            "warnings": [],
        }
        asset = next(
            (item for item in runtime.config.assets if item.kind is AssetKind.HEAT_PUMP), None
        )
        if asset is None:
            return empty

        state = next((item for item in runtime.house.assets if item.asset_id == asset.id), None)
        start, _ = _period("today", runtime.tz)
        now = datetime.now(UTC)
        allocations = store.allocations_between(start, now, asset.id)
        electric_kwh = round(sum(float(row["total_kwh"] or 0.0) for row in allocations), 3)
        cost_eur = round(sum(float(row["cost_eur"] or 0.0) for row in allocations), 3)

        rows = store.asset_samples_between(now - timedelta(hours=24), now)
        heat_points: list[tuple[datetime, float]] = []
        power_points: list[tuple[datetime, float]] = []
        counter_points: list[tuple[datetime, float]] = []
        series: list[tuple[str, float, float | None]] = []
        for row in rows:
            if str(row["asset_id"]) != asset.id:
                continue
            try:
                ts = parse_datetime(str(row["ts"]))
            except (TypeError, ValueError):
                continue
            power = float(row["power_w"] or 0.0)
            if start <= ts <= now:
                power_points.append((ts, power))
            payload: dict[str, Any] = {}
            with contextlib.suppress(ValueError, TypeError):
                payload = json.loads(row["extra_json"] or "{}")
            if (
                isinstance(payload, dict)
                and payload.get("power_out_w") is not None
                and start <= ts <= now
            ):
                heat_points.append((ts, float(payload["power_out_w"])))
            if isinstance(payload, dict):
                counter = payload.get("energy_electric_kwh")
                if isinstance(counter, (int, float)):
                    counter_points.append((ts, float(counter)))
            cop_raw = payload.get("cop") if isinstance(payload, dict) else None
            cop_value = round(float(cop_raw), 2) if isinstance(cop_raw, (int, float)) else None
            series.append((ts.isoformat(), round(power, 1), cop_value))

        step = max(1, len(series) // 480)
        series = series[::step]
        heat_today = _integrate_kwh(heat_points)
        extra = dict(state.extra) if state is not None else {}
        # Een dagverbruik boven het fysieke maximum kan alleen door een
        # cumulatieve teller of een datumfout ontstaan. Reken dan terug uit de
        # gemeten vermogensreeks, zodat kWh, kosten en COP dezelfde basis hebben.
        elapsed_h = max(0.1, (now - start).total_seconds() / 3600.0)
        max_power_w = max(
            float(getattr(asset.limits, "max_power_w", 0.0) or 0.0),
            float(runtime.config.heat_pump.max_power_w),
        )
        measured_electric = _integrate_kwh(power_points)
        max_daily_kwh = max_power_w * elapsed_h / 1000.0 * 1.25
        correction = ""
        counter_delta = _daily_counter_delta(counter_points, start)
        if electric_kwh > max_daily_kwh:
            if counter_delta is not None and 0.0 < counter_delta <= max_daily_kwh:
                electric_kwh = counter_delta
                energy_cost = _integrate_cost(store, power_points, start, now)
                if measured_electric > 0.0:
                    energy_cost *= counter_delta / measured_electric
                cost_eur = round(energy_cost, 3)
                correction = "Warmtepomp-dagcijfers uit de cumulatieve meterstand."
            elif measured_electric > 0.0:
                electric_kwh = measured_electric
                cost_eur = _integrate_cost(store, power_points, start, now)
                correction = "Warmtepomp-dagcijfers gecorrigeerd uit de vermogensreeks."
        elif cost_eur > max(5.0, electric_kwh * 2.0) and power_points:
            cost_eur = _integrate_cost(store, power_points, start, now)
            correction = "Warmtepomp-kosten gecontroleerd tegen de kwartierprijzen."
        adapter = runtime.adapters.adapters.get(asset.adapter)
        write_caps = {
            Capability.SET_POWER,
            Capability.SET_CURRENT,
            Capability.SET_ON_OFF,
            Capability.SET_CHARGING_PROFILE,
            Capability.SET_SOC_TARGET,
            Capability.SET_PHASE_MODE,
            Capability.CURTAIL,
            Capability.SG_READY,
        }
        return {
            "asset": _model(asset),
            "state": _model(state) if state is not None else None,
            "extra": extra,
            "health": adapter.health().value if adapter is not None else "unknown",
            "read_only": not (write_caps & set(asset.capabilities)),
            "today": {
                "electric_kwh": electric_kwh,
                "heat_kwh": heat_today,
                "cost_eur": cost_eur,
                "cop": round(heat_today / electric_kwh, 2) if electric_kwh > 0 else None,
            },
            "season": {
                "electric_kwh": extra.get("energy_electric_kwh"),
                "heat_kwh": extra.get("energy_heat_kwh"),
                "cop": extra.get("cop_seasonal"),
            },
            "series": {
                "ts": [item[0] for item in series],
                "power_w": [item[1] for item in series],
                "cop": [item[2] for item in series],
            },
            "warnings": (
                [*list(adapter.warnings[-5:]), *([correction] if correction else [])]
                if adapter is not None
                else ([correction] if correction else [])
            ),
        }

    @app.post("/api/devices/{asset_id}/command")
    async def device_command(asset_id: str, body: CommandRequest) -> dict[str, Any]:
        asset = runtime.config.asset(asset_id)
        if asset is None:
            raise HTTPException(status_code=404, detail="Onbekend apparaat")
        command = ControlCommand(
            asset_id=asset_id,
            action=body.action,
            value=body.value,
            source=ControlSource.USER,
            reason=body.reason,
        )
        runtime.gate.mark(asset_id, body.action.value, float(body.value or 0.0))
        result = await runtime.adapters.apply(command)
        store.log_command(command, result)
        store.audit("ui", "manual_command", {"asset_id": asset_id, "action": body.action.value, "value": body.value})
        return _model(result)

    # ------------------------------------------------------------------
    # Grootboek en kosten
    # ------------------------------------------------------------------
    @app.get("/api/ledger/summary")
    async def ledger_summary(period: str = "today") -> dict[str, Any]:
        start, end = _period(period, runtime.tz)
        summary = store.summary(start, end, _standing_charges(runtime, start, end))
        names = {asset.id: asset.name for asset in runtime.config.assets}
        data = _model(summary)
        data["per_asset_names"] = {asset_id: names.get(asset_id, asset_id) for asset_id in summary.per_asset}
        tariff = runtime.price_service.engine.capacity_tariff()
        data["capacity_tariff"] = _model(tariff) if tariff else None
        return data

    @app.get("/api/ledger/overview")
    async def ledger_overview(
        start: str,
        end: str,
        group: str = Query("day", pattern=r"^(hour|day|week|month|year)$"),
        compare: bool = True,
    ) -> dict[str, Any]:
        try:
            start_dt = parse_datetime(start)
            end_dt = parse_datetime(end)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if end_dt <= start_dt:
            raise HTTPException(status_code=400, detail="Einde moet na het begin liggen")
        if end_dt - start_dt > timedelta(days=366):
            raise HTTPException(status_code=400, detail="Periode is maximaal één jaar")
        names = {asset.id: asset.name for asset in runtime.config.assets}
        standing = _standing_charges(runtime, start_dt, end_dt)
        data = build_overview(store, start_dt, end_dt, group, runtime.tz, standing, names)
        if compare:
            duration = end_dt - start_dt
            prev_start, prev_end = start_dt - duration, start_dt
            previous = build_overview(
                store,
                prev_start,
                prev_end,
                group,
                runtime.tz,
                _standing_charges(runtime, prev_start, prev_end),
                names,
            )
            data["previous"] = previous["totals"]
            data["previous_series"] = previous["series"]
            current_total = float(data["totals"]["total_eur"])
            previous_total = float(previous["totals"]["total_eur"])
            data["delta"] = {
                "total_eur": round(current_total - previous_total, 3),
                "pct": round((current_total - previous_total) / previous_total * 100.0, 1)
                if previous_total
                else None,
            }
        return data

    @app.get("/api/ledger/day")
    async def ledger_day(day: str) -> dict[str, Any]:
        try:
            from datetime import date as date_type

            local_day = date_type.fromisoformat(day)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Ongeldige datum") from exc
        start_dt, end_dt = local_day_bounds(local_day, runtime.tz)
        summary = store.summary(start_dt, end_dt, _standing_charges(runtime, start_dt, end_dt))
        names = {asset.id: asset.name for asset in runtime.config.assets}
        rows = store.energy_intervals(start_dt, end_dt)
        intervals = [
            {
                "start": row["interval_start"],
                "end": row["interval_end"],
                "import_kwh": row["grid_import_kwh"],
                "export_kwh": row["grid_export_kwh"],
                "import_eur": round(
                    float(row["grid_import_kwh"] or 0.0) * float(row["import_price_eur_kwh"] or 0.0), 4
                ),
                "export_eur": round(
                    float(row["grid_export_kwh"] or 0.0) * float(row["export_price_eur_kwh"] or 0.0), 4
                ),
                "solar_kwh": row["solar_kwh"],
            }
            for row in rows
        ]
        intervals.sort(key=lambda item: float(item["import_eur"]), reverse=True)
        allocations = store.allocations_between(start_dt, end_dt)
        per_asset: dict[str, dict[str, float]] = {}
        for allocation in allocations:
            asset_id = str(allocation["asset_id"])
            entry = per_asset.setdefault(asset_id, {"kwh": 0.0, "cost_eur": 0.0})
            entry["kwh"] += float(allocation["total_kwh"] or 0.0)
            entry["cost_eur"] += float(allocation["cost_eur"] or 0.0)
        return {
            "day": day,
            "totals": _model(summary),
            "intervals": intervals[:12],
            "per_asset": [
                {
                    "asset_id": asset_id,
                    "name": names.get(asset_id, asset_id),
                    "kwh": round(value["kwh"], 3),
                    "cost_eur": round(value["cost_eur"], 3),
                }
                for asset_id, value in sorted(per_asset.items(), key=lambda item: -item[1]["cost_eur"])
            ],
        }

    @app.get("/api/ledger/intervals")
    async def ledger_intervals(start: str, end: str) -> dict[str, Any]:
        try:
            start_dt, end_dt = parse_datetime(start), parse_datetime(end)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "intervals": [
                {key: value for key, value in row.items() if key != "detail_json"}
                for row in store.energy_intervals(start_dt, end_dt)
            ],
            "allocations": store.allocations_between(start_dt, end_dt),
        }

    @app.get("/api/ledger/daily")
    async def ledger_daily(days: int = Query(30, ge=1, le=365)) -> dict[str, Any]:
        end = datetime.now(UTC) + timedelta(hours=1)
        start = end - timedelta(days=days)
        return {"days": store.daily_costs(start, end)}

    @app.get("/api/commands")
    async def commands(limit: int = Query(30, ge=1, le=200)) -> dict[str, Any]:
        return {"commands": store.recent_commands(limit)}

    # ------------------------------------------------------------------
    # EV-sessies en declaraties
    # ------------------------------------------------------------------
    @app.get("/api/ev/sessions")
    async def ev_sessions(limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
        sessions = store.recent_ev_sessions(limit)
        return {"sessions": [_model(session) for session in sessions]}

    @app.get("/api/ev/sessions/{session_id}")
    async def ev_session(session_id: str) -> dict[str, Any]:
        session = store.get_ev_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Sessie niet gevonden")
        return {"session": _model(session), "meter_values": store.ev_meter_values(session_id)}

    @app.post("/api/ev/sessions/{session_id}/finalize")
    async def finalize_session(session_id: str) -> dict[str, Any]:
        session = runtime.ledger.ev_costs.finalize_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Sessie niet gevonden")
        return {"ok": True, "session": _model(session)}

    def _report(period: str, employee: str, vehicle: str, apply_compensation: bool, market_doorlevering: bool) -> DeclarationReport:
        try:
            return runtime.ledger.ev_costs.declaration(
                period,
                employee=employee,
                vehicle=vehicle,
                apply_compensation=apply_compensation,
                market_doorlevering=market_doorlevering,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/ev/declaration")
    async def declaration(
        period: str = Query(..., pattern=r"^\d{4}-\d{2}(-\d{2}(\.\.\d{4}-\d{2}-\d{2})?)?$"),
        employee: str = "",
        vehicle: str = "",
        apply_compensation: bool = True,
        market_doorlevering: bool = False,
    ) -> dict[str, Any]:
        report = _report(period, employee, vehicle, apply_compensation, market_doorlevering)
        return _model(report)

    @app.get("/api/ev/declaration.csv")
    async def declaration_csv(
        period: str = Query(..., pattern=r"^\d{4}-\d{2}(-\d{2}(\.\.\d{4}-\d{2}-\d{2})?)?$"),
        employee: str = "",
        vehicle: str = "",
        apply_compensation: bool = True,
        market_doorlevering: bool = False,
    ) -> Response:
        report = _report(period, employee, vehicle, apply_compensation, market_doorlevering)
        return Response(
            content=declaration_to_csv(report),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="laaddeclaratie-{period}.csv"'},
        )

    @app.get("/api/ev/declaration.pdf")
    async def declaration_pdf(
        period: str = Query(..., pattern=r"^\d{4}-\d{2}(-\d{2}(\.\.\d{4}-\d{2}-\d{2})?)?$"),
        employee: str = "",
        vehicle: str = "",
        apply_compensation: bool = True,
        market_doorlevering: bool = False,
    ) -> Response:
        report = _report(period, employee, vehicle, apply_compensation, market_doorlevering)
        return Response(
            content=declaration_to_pdf(report),
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="laaddeclaratie-{period}.pdf"'},
        )

    # ------------------------------------------------------------------
    # Adapters en apparaten verwijderen
    # ------------------------------------------------------------------
    @app.delete("/api/adapters/{adapter_id}")
    async def delete_adapter(adapter_id: str) -> dict[str, Any]:
        config = runtime.config.model_copy(deep=True)
        adapter = next((item for item in config.adapters if item.id == adapter_id), None)
        if adapter is None:
            raise HTTPException(status_code=404, detail="Adapter niet gevonden")
        removed_assets = [asset for asset in config.assets if asset.adapter == adapter_id]
        config.adapters = [item for item in config.adapters if item.id != adapter_id]
        config.assets = [asset for asset in config.assets if asset.adapter != adapter_id]
        _disable_unconfigured_devices(config)
        save_config(config, settings.resolved_config_file)
        restart = await runtime.apply_config(config)
        store.audit("ui", "adapter_deleted", {"adapter_id": adapter_id, "assets": [asset.id for asset in removed_assets]})
        return {"ok": True, "adapter_id": adapter_id, "removed_assets": [asset.id for asset in removed_assets], "restart_required": restart, "config": _public_config(config)}

    @app.delete("/api/assets/{asset_id}")
    async def delete_asset(asset_id: str) -> dict[str, Any]:
        config = runtime.config.model_copy(deep=True)
        asset = next((item for item in config.assets if item.id == asset_id), None)
        if asset is None:
            raise HTTPException(status_code=404, detail="Apparaat niet gevonden")
        config.assets = [item for item in config.assets if item.id != asset_id]
        _disable_unconfigured_devices(config)
        save_config(config, settings.resolved_config_file)
        restart = await runtime.apply_config(config)
        store.audit("ui", "asset_deleted", {"asset_id": asset_id})
        return {"ok": True, "asset_id": asset_id, "restart_required": restart, "config": _public_config(config)}

    def _setup_options(plugin: Any, body: Any, existing: dict[str, Any] | None = None) -> dict[str, Any]:
        """Bouw adapteropties voor de setup, gelijk voor alle plugins."""
        current = dict(existing or {})
        port = body.port or current.get("port") or (
            8899 if body.transport.startswith("solarman") else 502
        )
        incoming = dict(body.options or {})
        return {
            **current,
            **incoming,
            "host": body.host or incoming.get("host") or current.get("host", ""),
            "port": port,
            "transport": body.transport or current.get("transport", ""),
            "unit_id": body.unit_id,
            "device": body.device,
            "baudrate": body.baudrate,
            "parity": body.parity,
            "stopbits": body.stopbits,
            "token": body.token or incoming.get("token") or str(current.get("token", "")),
            "api_version": body.api_version,
        }

    @app.put("/api/setup/devices/{adapter_id}")
    async def setup_update(adapter_id: str, body: SetupUpdateRequest) -> dict[str, Any]:
        plugin = plugin_for(body.plugin_id)
        if plugin is None:
            raise HTTPException(status_code=404, detail="Onbekende plugin")
        config = runtime.config.model_copy(deep=True)
        adapter = next((item for item in config.adapters if item.id == adapter_id), None)
        if adapter is None:
            raise HTTPException(status_code=404, detail="Adapter niet gevonden")
        options = _setup_options(plugin, body, dict(adapter.options))
        adapter.options = options
        adapter.enabled = body.enabled
        own_assets = [asset for asset in config.assets if asset.adapter == adapter_id]
        for asset in own_assets:
            if asset.id in body.asset_names and body.asset_names[asset.id].strip():
                asset.name = body.asset_names[asset.id].strip()
        plugin.configure_config(config, options, adapter_id)
        if AssetKind.BATTERY in {asset.kind for asset in config.assets}:
            config.battery.enabled = True
        try:
            save_config(config, settings.resolved_config_file)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Configuratie opslaan mislukt: {exc}") from exc
        await runtime.apply_config(config)
        store.audit("setup", "device_updated", {"plugin_id": body.plugin_id, "adapter_id": adapter_id})
        return {"ok": True, "adapter_id": adapter_id, "restart_required": False, "config": _public_config(config)}

    # ------------------------------------------------------------------
    # Diagnostiek: veilige ruwe data per adapter
    # ------------------------------------------------------------------
    @app.get("/api/diagnostics")
    async def diagnostics() -> dict[str, Any]:
        return {"adapters": runtime.adapters.diagnostics()}

    @app.get("/api/diagnostics/{adapter_id}")
    async def diagnostic(adapter_id: str) -> dict[str, Any]:
        data = runtime.adapters.diagnostics().get(adapter_id)
        if data is None:
            raise HTTPException(status_code=404, detail="Adapter niet gevonden")
        return data

    @app.post("/api/diagnostics/{adapter_id}/registers")
    async def read_registers(adapter_id: str, body: RegisterReadRequest) -> dict[str, Any]:
        adapter = runtime.adapters.adapters.get(adapter_id)
        if adapter is None:
            raise HTTPException(status_code=404, detail="Adapter niet gevonden")
        try:
            values = await adapter.read_register_block(body.address, body.count)
        except NotImplementedError as exc:
            raise HTTPException(
                status_code=400,
                detail="Deze adapter ondersteunt geen registeruitlezing",
            ) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Registers lezen mislukt: {exc}") from exc
        return {
            "adapter_id": adapter_id,
            "address": body.address,
            "count": len(values),
            "registers": values,
            "hex": [f"0x{value:04X}" for value in values],
        }

    @app.post("/api/diagnostics/{adapter_id}/deye-test")
    async def deye_test(adapter_id: str, body: DeyeTestRequest) -> dict[str, Any]:
        if not runtime.adapters.writes_enabled:
            raise HTTPException(status_code=400, detail="Veilige modus: schrijfacties zijn geblokkeerd")
        adapter = runtime.adapters.adapters.get(adapter_id)
        if adapter is None:
            raise HTTPException(status_code=404, detail="Adapter niet gevonden")
        if getattr(adapter, "type", "") != "deye":
            raise HTTPException(status_code=400, detail="Deze test is alleen voor Deye-adapters")
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Bevestiging ontbreekt")
        try:
            if body.action == "allow_remote":
                handler = getattr(adapter, "set_allow_remote", None)
                if not callable(handler):
                    raise HTTPException(status_code=400, detail="Deze adapter ondersteunt Allow_Remote niet")
                result = await handler()
            elif body.action == "cycle":
                handler = getattr(adapter, "run_control_test", None)
                if not callable(handler):
                    raise HTTPException(status_code=400, detail="Deze adapter ondersteunt de test niet")
                result = await handler(body.power_w, body.duration_s, body.settle_s)
            elif body.action == "watchdog":
                handler = getattr(adapter, "run_watchdog_test", None)
                if not callable(handler):
                    raise HTTPException(status_code=400, detail="Deze adapter ondersteunt de watchdogtest niet")
                result = await handler(body.duration_s)
            elif body.action == "charge_high":
                handler = getattr(adapter, "run_high_charge_test", None)
                if not callable(handler):
                    raise HTTPException(status_code=400, detail="Deze adapter ondersteunt de 12 kW-test niet")
                result = await handler(body.power_w, body.duration_s, body.settle_s)
            elif body.action in {"ramp_charge", "ramp_discharge"}:
                handler = getattr(adapter, "run_ramp_test", None)
                if not callable(handler):
                    raise HTTPException(status_code=400, detail="Deze adapter ondersteunt de trapstest niet")
                result = await handler(
                    body.action.removeprefix("ramp_"),
                    body.power_w,
                    body.duration_s,
                    body.settle_s,
                )
            else:
                handler = getattr(adapter, "run_control_step", None)
                if not callable(handler):
                    raise HTTPException(status_code=400, detail="Deze adapter ondersteunt de test niet")
                result = await handler(
                    body.action,
                    body.power_w,
                    body.duration_s,
                    body.settle_s,
                )
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Deye-test mislukt: {exc}") from exc
        if not isinstance(result, dict):
            result = {"ok": bool(result), "result": result}
        with contextlib.suppress(Exception):
            store.audit(
                "diagnostics",
                "deye_test",
                {"adapter_id": adapter_id, "action": body.action, "ok": bool(result.get("ok"))},
            )
        return result

    # ------------------------------------------------------------------
    # Generieke device-setupwizard
    # ------------------------------------------------------------------
    @app.get("/api/setup/categories")
    async def setup_categories() -> dict[str, Any]:
        labels = {
            DeviceCategory.GRID_METER.value: "Slimme meter",
            DeviceCategory.PV_INVERTER.value: "PV-omvormer",
            DeviceCategory.HYBRID_INVERTER.value: "Hybride omvormer",
            DeviceCategory.BATTERY.value: "Thuisbatterij",
            DeviceCategory.EV_CHARGER.value: "EV-lader",
            DeviceCategory.HEAT_PUMP.value: "Warmtepomp",
            DeviceCategory.SMART_PLUG.value: "Slim stopcontact",
        }
        counts: dict[str, int] = {}
        for manifest in plugin_manifests():
            for category in manifest.categories:
                counts[category.value] = counts.get(category.value, 0) + 1
        return {
            "categories": [
                {"id": key, "label": label, "plugins": counts.get(key, 0)}
                for key, label in labels.items()
                if counts.get(key, 0) or key in {DeviceCategory.GRID_METER.value, DeviceCategory.HYBRID_INVERTER.value}
            ]
        }

    @app.get("/api/setup/plugins")
    async def setup_plugins(category: str | None = None) -> dict[str, Any]:
        manifests = plugin_manifests()
        if category:
            # De batterijpagina toont zowel thuisbatterijen als hybride
            # omvormers; een kommagescheiden lijst filtert op beide.
            requested = {
                part.strip() for part in category.split(",") if part.strip()
            }
            manifests = [
                m
                for m in manifests
                if any(c.value in requested for c in m.categories)
            ]
        enabled = {adapter.type for adapter in runtime.config.adapters if adapter.enabled}
        return {
            "plugins": [
                {**_model(manifest), "enabled": manifest.id in enabled}
                for manifest in manifests
            ]
        }

    @app.get("/api/setup/plugins/{plugin_id}/models")
    async def setup_models(plugin_id: str) -> dict[str, Any]:
        plugin = plugin_for(plugin_id)
        if plugin is None:
            raise HTTPException(status_code=404, detail="Onbekende plugin")
        return {"models": plugin.manifest.models, "transports": plugin.manifest.transports}

    @app.post("/api/setup/preview")
    async def setup_preview(body: SetupPreviewRequest) -> dict[str, Any]:
        plugin = plugin_for(body.plugin_id)
        if plugin is None:
            raise HTTPException(status_code=404, detail="Onbekende plugin")
        options = {
            **body.options,
            "host": body.host or str(body.options.get("host") or ""),
            "port": body.port
            or (8899 if body.transport.startswith("solarman") else 502),
            "transport": body.transport,
            "unit_id": body.unit_id,
            "device": body.device,
            "baudrate": body.baudrate,
            "parity": body.parity,
            "stopbits": body.stopbits,
            "token": body.token or str(body.options.get("token") or ""),
            "api_version": body.api_version,
        }
        return await plugin.preview(options)

    @app.post("/api/setup/assets")
    async def setup_assets(body: SetupAssetsRequest) -> dict[str, Any]:
        plugin = plugin_for(body.plugin_id)
        if plugin is None:
            raise HTTPException(status_code=404, detail="Onbekende plugin")
        device = DiscoveredDevice(
            plugin_id=body.plugin_id,
            device_id="preview",
            host=body.host,
            port=body.port,
            product=body.model,
            metadata={**body.options},
        )
        try:
            assets = plugin.default_assets(device)
        except Exception:
            logger.debug("default_assets voor %s mislukt", body.plugin_id, exc_info=True)
            assets = []
        return {
            "assets": [
                {
                    "id": asset.id,
                    "name": asset.name,
                    "kind": asset.kind.value,
                    "brand": asset.brand,
                    "model": asset.model,
                }
                for asset in assets
            ]
        }

    @app.post("/api/setup/complete")
    async def setup_complete(body: SetupCompleteRequest) -> dict[str, Any]:
        plugin = plugin_for(body.plugin_id)
        if plugin is None:
            raise HTTPException(status_code=404, detail="Onbekende plugin")
        config = runtime.config.model_copy(deep=True)
        options = _setup_options(plugin, body)
        if plugin.manifest.setup:
            identifier = str(
                options.get("device_id")
                or options.get("heat_pump_id")
                or options.get("serial")
                or options.get("integration")
                or "device"
            )
        else:
            if not body.host and not body.device:
                raise HTTPException(status_code=400, detail="Host/IP of seriële poort ontbreekt")
            identifier = body.host or body.device
        suffix = "".join(ch for ch in identifier.lower() if ch.isalnum())[-8:] or "device"
        adapter_id = f"{body.plugin_id.split('_')[0]}_{suffix}"
        index = 2
        while any(adapter.id == adapter_id for adapter in config.adapters):
            adapter_id = f"{body.plugin_id.split('_')[0]}_{suffix}_{index}"
            index += 1
        config.adapters.append(AdapterConfig(id=adapter_id, type=body.plugin_id, enabled=True, options=options))
        device = DiscoveredDevice(
            plugin_id=body.plugin_id,
            device_id=suffix,
            host=body.host or "",
            port=body.port,
            metadata={**body.options},
        )
        assets = plugin.default_assets(device)
        created: list[str] = []
        for asset in assets:
            base_id = asset.id
            asset_id = base_id
            index = 2
            while any(item.id == asset_id for item in config.assets):
                asset_id = f"{asset.id}_{index}"
                index += 1
            clone = asset.model_copy(deep=True)
            clone.id = asset_id
            clone.adapter = adapter_id
            if body.name and asset.kind is AssetKind.GRID_METER:
                clone.name = body.name
            requested = str((body.asset_names or {}).get(base_id) or "").strip()
            if requested:
                clone.name = requested
            config.assets.append(clone)
            created.append(asset_id)
        plugin.configure_config(config, options, adapter_id)
        created = [asset.id for asset in config.assets if asset.adapter == adapter_id]
        kinds = {asset.kind for asset in config.assets}
        if AssetKind.BATTERY in kinds:
            config.battery.enabled = True
        if AssetKind.EV_CHARGER in kinds:
            config.ev.enabled = True
        if AssetKind.HEAT_PUMP in kinds:
            config.heat_pump.enabled = True
        try:
            save_config(config, settings.resolved_config_file)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Configuratie opslaan mislukt: {exc}") from exc
        await runtime.apply_config(config)
        store.audit("setup", "device_added", {"plugin_id": body.plugin_id, "adapter_id": adapter_id, "assets": created})
        return {"ok": True, "adapter_id": adapter_id, "assets": created, "restart_required": False, "config": _public_config(config)}

    # ------------------------------------------------------------------
    # Plugins en netwerkdiscovery
    # ------------------------------------------------------------------
    @app.get("/api/plugins")
    async def plugins() -> dict[str, Any]:
        enabled = {adapter.type for adapter in runtime.config.adapters if adapter.enabled}
        return {
            "plugins": [
                {**_model(manifest), "enabled": manifest.id in enabled}
                for manifest in plugin_manifests()
            ]
        }

    @app.get("/api/discovery")
    async def discovery() -> dict[str, Any]:
        return {
            "devices": [_model(device) for device in runtime.discovery.results],
            "scanned_at": _model(runtime.discovery.scanned_at) if runtime.discovery.scanned_at else None,
            "error": runtime.discovery.last_error,
        }

    @app.post("/api/discovery/scan")
    async def discovery_scan(body: DiscoveryScanRequest | None = None) -> dict[str, Any]:
        devices = await runtime.scan_discovery(body.subnet if body else None)
        return {
            "devices": devices,
            "scanned_at": _model(runtime.discovery.scanned_at) if runtime.discovery.scanned_at else None,
            "error": runtime.discovery.last_error,
        }

    @app.post("/api/discovery/pair")
    async def discovery_pair(body: PairRequest) -> dict[str, Any]:
        result = await runtime.discovery.pair(
            body.plugin_id,
            body.host,
            body.port,
            body.serial,
            body.product,
            body.tls_hostname,
            body.api_version,
        )
        return _model(result)

    @app.post("/api/discovery/add")
    async def discovery_add(body: AddDiscoveredDeviceRequest) -> dict[str, Any]:
        plugin = runtime.discovery.plugin(body.plugin_id)
        if plugin is None:
            raise HTTPException(status_code=404, detail="Onbekende device-plugin")
        if not body.host:
            raise HTTPException(status_code=400, detail="IP-adres ontbreekt")
        device = DiscoveredDevice(
            plugin_id=body.plugin_id,
            device_id=body.serial or body.host,
            host=body.host,
            port=body.port,
            name=body.name or body.product or plugin.manifest.name,
            product=body.product or "P1 Meter",
            serial=body.serial,
            api_version=body.api_version,
            auth_required=True,
            verified=True,
            metadata={"product_type": "p1dongle", "source": "discovery-add"},
        )
        config = runtime.config.model_copy(deep=True)
        suffix = "".join(ch for ch in (body.serial or body.host).lower() if ch.isalnum())[-6:] or "p1"
        adapter_id = f"hw_{suffix}"
        index = 2
        while any(adapter.id == adapter_id for adapter in config.adapters):
            adapter_id = f"hw_{suffix}_{index}"
            index += 1
        if body.plugin_id == "homewizard_p1" and body.serial:
            body.tls_hostname = f"appliance/p1dongle/{body.serial.lower()}"
        options = plugin.options_for(device)
        options.update(
            {
                "host": body.host,
                "port": body.port,
                "serial": body.serial,
                "tls_hostname": body.tls_hostname,
                "token": body.token,
                "verify_tls": body.verify_tls,
                "api_version": body.api_version,
                "poll_interval_s": 1.0,
            }
        )
        config.adapters.append(
            AdapterConfig(
                id=adapter_id,
                type=body.plugin_id,
                enabled=True,
                options=options,
            )
        )
        target_kind = (
            AssetKind.GRID_METER
            if body.as_grid
            else (plugin.manifest.kinds[0] if plugin.manifest.kinds else AssetKind.GRID_METER)
        )
        grid_assets = [asset for asset in config.assets if asset.kind is AssetKind.GRID_METER]
        simulator_asset = next(
            (asset for asset in grid_assets if asset.adapter == "sim"),
            None,
        )
        if body.as_grid and simulator_asset is not None and not body.asset_id:
            # De demo-gridmeter vervangen is de veilige one-click-route: de
            # simulator blijft beschikbaar voor PV/accu/EV, maar levert geen
            # tweede meter meer.
            asset_id = simulator_asset.id
            simulator_asset.adapter = adapter_id
            simulator_asset.name = body.name or device.display_name
            simulator_asset.capabilities = list(plugin.manifest.capabilities)
            simulator_asset.brand = plugin.manifest.vendor
            simulator_asset.model = body.product or "P1 Meter"
        else:
            if body.asset_id:
                asset_id = body.asset_id
            elif body.as_grid and grid_assets:
                asset_id = f"grid_{suffix}"
            elif body.as_grid:
                asset_id = "grid"
            else:
                asset_id = f"{target_kind.value}_{suffix}"
            index = 2
            while any(asset.id == asset_id for asset in config.assets):
                asset_id = f"{asset_id}_{index}"
                index += 1
            config.assets.append(
                AssetConfig(
                    id=asset_id,
                    name=body.name or device.display_name,
                    kind=target_kind,
                    adapter=adapter_id,
                    capabilities=list(plugin.manifest.capabilities),
                    limits=AssetLimits(phases=3, max_current_a=25.0),
                    brand=plugin.manifest.vendor,
                    model=body.product or "P1 Meter",
                )
            )
        try:
            save_config(config, settings.resolved_config_file)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Configuratie opslaan mislukt: {exc}") from exc
        restart = await runtime.apply_config(config)
        store.audit(
            "discovery",
            "device_added",
            {"plugin_id": body.plugin_id, "adapter_id": adapter_id, "asset_id": asset_id, "host": body.host},
        )
        return {
            "ok": True,
            "adapter_id": adapter_id,
            "asset_id": asset_id,
            "restart_required": restart,
            "config": _public_config(config),
        }

    # ------------------------------------------------------------------
    # Backtest en noodbesturing
    # ------------------------------------------------------------------
    @app.get("/api/backtest")
    async def backtest(days: int = Query(7, ge=1, le=90)) -> dict[str, Any]:
        end = datetime.now(UTC)
        start = end - timedelta(days=days)
        result = await asyncio.to_thread(run_backtest, store, runtime.config, start, end)
        return _model(result)

    @app.post("/api/safety/safe")
    async def safe_defaults() -> dict[str, Any]:
        results = await runtime.adapters.safe_defaults()
        store.audit("ui", "safe_defaults", {})
        return {"results": [_model(result) for result in results]}

    # ------------------------------------------------------------------
    # WebSocket voor live status
    # ------------------------------------------------------------------
    @app.websocket("/ws/status")
    async def websocket_status(websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            while True:
                await websocket.send_json(_model(runtime.status()))
                await asyncio.sleep(2.0)
        except (WebSocketDisconnect, RuntimeError):
            return

    # ------------------------------------------------------------------
    # Statische webinterface
    # ------------------------------------------------------------------
    web_dir = WEB_DIR
    if web_dir.exists():
        assets_dir = web_dir / "static"
        if assets_dir.exists():
            app.mount("/static", StaticFiles(directory=assets_dir), name="static")

        @app.get("/")
        async def index() -> FileResponse:
            return FileResponse(web_dir / "index.html", headers={"Cache-Control": "no-cache"})

        @app.get("/favicon.svg")
        async def favicon() -> FileResponse:
            return FileResponse(web_dir / "static" / "favicon.svg")

        @app.get("/manifest.webmanifest")
        async def manifest() -> FileResponse:
            return FileResponse(web_dir / "static" / "manifest.webmanifest")
    else:  # pragma: no cover - alleen bij een kapotte installatie
        @app.get("/")
        async def missing_web() -> dict[str, str]:
            return {"detail": "Webinterface niet gevonden", "web_dir": str(web_dir)}

    return app


def _is_trusted_ingress_ws(websocket: WebSocket, settings: Settings) -> bool:
    return bool(
        settings.trust_ingress
        and (websocket.headers.get("x-ingress-path") or websocket.headers.get("x-hass-source"))
    )


def _strategy_label(strategy: StrategyName) -> str:
    return {
        StrategyName.COST_MINIMIZATION: "Kostenminimalisatie (dynamisch)",
        StrategyName.MAX_SELF_CONSUMPTION: "Maximale zelfconsumptie",
        StrategyName.PEAK_GUARD: "Piekbewaking en netbescherming",
        StrategyName.COMFORT: "Comfort en vertrektijd",
    }[strategy]


__all__ = ["AUTH_COOKIE", "WEB_DIR", "create_app"]
