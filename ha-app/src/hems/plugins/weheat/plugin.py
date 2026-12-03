"""Weheat warmtepomp-plugin (alleen lezen).

Eén plugin voor alle Weheat-modellen. Het model, de velden en de status komen
uit de API; de plugin heeft geen model-specifieke code en weigert geen enkel
model.

De koppeling gebruikt OAuth: de gebruiker logt in op de Weheat-pagina zelf
(apparaatcode of autorisatiecode), niet met een wachtwoord in deze app. Een
eigen client-ID en -secret van Weheat support zijn nodig; die horen bij de app,
niet bij het Weheat-account.
"""

from __future__ import annotations

import contextlib
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter
from ...config import HemsConfig
from ...core.domain import AssetConfig, AssetKind, AssetLimits, Capability
from ...core.timeutil import DEFAULT_TZ
from .._common.heatpump import mask_email, state_label
from .._common.tokens import TokenStore
from ..contract import (
    DeviceCategory,
    DevicePlugin,
    DiscoveredDevice,
    PluginManifest,
)
from .adapter import WeheatAdapter
from .auth import (
    DEFAULT_API_BASE,
    DEFAULT_AUTHORIZE_URL,
    DEFAULT_DEVICE_URL,
    DEFAULT_TOKEN_URL,
    TokenManager,
    pkce_pair,
)
from .client import WeheatClient
from .errors import WeheatAuthError, WeheatError, WeheatRateLimited, WeheatUnavailable

HEAT_PUMP_CAPABILITIES = (
    Capability.MEASURE_POWER,
    Capability.MEASURE_ENERGY,
    Capability.READ_TEMPERATURE,
)

PENDING_TOKEN_FILE = "weheat-pending.json"
FLOW_TTL_S = 900.0


@dataclass(slots=True)
class _PendingFlow:
    state: str
    store: TokenStore
    tokens: TokenManager
    created_at: float
    mode: str = "code"
    redirect_uri: str = ""
    verifier: str = ""
    device_code: str = ""
    interval: float = 5.0
    expires_at: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)


class WeheatPlugin(DevicePlugin):
    """Weheat Blackbird, Sparrow en Flint via de Weheat-cloud-API."""

    manifest = PluginManifest(
        id="weheat",
        name="Weheat warmtepomp",
        vendor="Weheat",
        version="1.1.0",
        description=(
            "Weheat Blackbird, Sparrow en Flint via de Weheat-cloud-API. "
            "Alleen lezen: vermogen, COP, temperaturen en energie."
        ),
        kinds=(AssetKind.HEAT_PUMP,),
        categories=(DeviceCategory.HEAT_PUMP,),
        models=[
            {"id": "auto", "name": "Automatisch (via Weheat-account)", "model": "auto", "read_only": True},
            {"id": "blackbird-p80", "name": "Blackbird P80", "model": "P80", "read_only": True},
            {"id": "blackbird-p60", "name": "Blackbird P60", "model": "P60", "read_only": True},
            {"id": "sparrow-p60", "name": "Sparrow P60", "model": "Sparrow", "read_only": True},
            {"id": "flint-p40", "name": "Flint P40", "model": "Flint", "read_only": True},
        ],
        capabilities=HEAT_PUMP_CAPABILITIES,
        discovery=False,
        connection="cloud",
        setup={
            "mode": "oauth",
            "fields": [
                {
                    "key": "client_id",
                    "type": "text",
                    "label": "Client ID",
                    "required": True,
                    "help": "Vraag Weheat support om een API-client voor KD Energy Control.",
                },
                {
                    "key": "client_secret",
                    "type": "password",
                    "label": "Client secret",
                    "secret": True,
                    "help": "Wordt alleen in het tokenbestand bewaard, nooit in de configuratie.",
                },
                {
                    "key": "redirect_uri",
                    "type": "text",
                    "label": "Redirect-URI (optioneel)",
                    "help": "Alleen nodig als Weheat geen apparaatcode toestaat: de URL die Weheat voor deze client registreerde.",
                },
                {
                    "key": "poll_interval_s",
                    "type": "number",
                    "label": "Pollinterval (s)",
                    "default": 120,
                    "minimum": 60,
                    "help": "Weheat/Home Assistant gebruiken 120 s per pomp.",
                },
            ],
            "action": {"id": "login", "label": "Inloggen bij Weheat"},
            "selection": {"source": "pumps", "key": "heat_pump_id", "label": "Kies de warmtepomp"},
        },
        display={"panel": "heat_pump", "vocabulary": "heatpump-v1", "show_extra": True},
        docs_url="https://github.com/KDCapital/KD-Energy-Control/blob/main/docs/PLAN-WEHEAT.md",
        option_schema={
            "client_id": {"type": "string", "description": "OAuth-client van Weheat support"},
            "heat_pump_id": {"type": "string", "description": "UUID van de warmtepomp"},
            "serial": {"type": "string", "description": "Serienummer"},
            "api_base": {"type": "string", "default": DEFAULT_API_BASE},
            "poll_interval_s": {"type": "number", "default": 120, "minimum": 60},
            "energy_interval_s": {"type": "number", "default": 1800, "minimum": 300},
            "max_power_w": {"type": "number", "description": "Optionele bovengrens voor de grafiek"},
        },
    )

    def __init__(self, transport: Any = None) -> None:
        self.transport = transport
        self._flows: dict[str, _PendingFlow] = {}

    # -- OAuth ----------------------------------------------------------------

    async def auth_start(self, options: dict[str, Any]) -> dict[str, Any]:
        client_id = str(options.get("client_id") or "").strip()
        if not client_id:
            return {"ok": False, "message": "Vul de client ID in die je van Weheat support hebt gekregen"}
        self._prune_flows()
        store = self._pending_store(options)
        tokens = self._tokens(options, store)
        state = secrets.token_urlsafe(24)

        # Voorkeur: apparaatcode. Dat werkt ook achter HA Ingress, zonder
        # redirect-URI en zonder wachtwoord in deze app.
        try:
            device = await tokens.device_authorization(
                str(options.get("device_url") or DEFAULT_DEVICE_URL)
            )
        except (WeheatRateLimited, WeheatUnavailable) as exc:
            return {"ok": False, "message": str(exc)}
        except WeheatAuthError:
            device = None
        if device and device.get("device_code"):
            now = time.monotonic()
            interval = _float(device.get("interval"), 5.0)
            expires_in = _float(device.get("expires_in"), 600.0)
            self._flows[state] = _PendingFlow(
                state=state,
                store=store,
                tokens=tokens,
                created_at=now,
                mode="device",
                device_code=str(device["device_code"]),
                interval=max(2.0, interval),
                expires_at=now + expires_in,
            )
            return {
                "ok": True,
                "mode": "device",
                "state": state,
                "user_code": str(device.get("user_code") or ""),
                "verification_uri": str(device.get("verification_uri") or ""),
                "verification_uri_complete": str(device.get("verification_uri_complete") or ""),
                "interval": max(2.0, interval),
                "expires_in": expires_in,
            }

        redirect_uri = str(options.get("redirect_uri") or "").strip()
        if not redirect_uri:
            return {
                "ok": False,
                "message": (
                    "Weheat staat voor deze client geen apparaatlogin toe, of de client ID/secret "
                    "klopt niet. Vraag Weheat om een redirect-URI en vul die hier in."
                ),
            }
        verifier, challenge = pkce_pair()
        flow = _PendingFlow(
            state=state,
            store=store,
            tokens=tokens,
            created_at=time.monotonic(),
            mode="code",
            redirect_uri=redirect_uri,
            verifier=verifier,
        )
        self._flows[state] = flow
        return {
            "ok": True,
            "mode": "code",
            "state": state,
            "authorize_url": tokens.authorize_url(
                str(options.get("authorize_url") or DEFAULT_AUTHORIZE_URL),
                redirect_uri,
                state,
                challenge,
            ),
            "redirect_uri": redirect_uri,
        }

    async def auth_check(self, options: dict[str, Any]) -> dict[str, Any]:
        client_id = str(options.get("client_id") or "").strip()
        if not client_id:
            return {"ok": False, "accepted": False, "message": "Vul de client ID van Weheat in"}
        tokens = self._tokens(options, self._pending_store(options))
        try:
            return await tokens.check_client()
        except (WeheatAuthError, WeheatRateLimited, WeheatUnavailable) as exc:
            return {"ok": False, "accepted": False, "message": str(exc)}

    async def auth_complete(
        self, options: dict[str, Any], state: str, redirect_url: str = ""
    ) -> dict[str, Any]:
        flow = self._flows.get(state)
        if flow is None or time.monotonic() - flow.created_at > FLOW_TTL_S:
            return {"ok": False, "message": "De login is verlopen; start opnieuw."}
        code = _extract_code(redirect_url)
        if not code:
            return {"ok": False, "message": "Plak de volledige terugkeer-URL van Weheat (met code=…)"}
        try:
            await flow.tokens.exchange_code(code, flow.redirect_uri, flow.verifier)
        except (WeheatAuthError, WeheatRateLimited, WeheatUnavailable) as exc:
            return {"ok": False, "message": str(exc)}
        with contextlib.suppress(KeyError):
            del self._flows[state]
        return await self._auth_result(flow.tokens, options)

    async def auth_poll(self, options: dict[str, Any], state: str) -> dict[str, Any]:
        flow = self._flows.get(state)
        if flow is None or flow.mode != "device":
            return {"ok": False, "message": "Onbekende of verlopen login; start opnieuw."}
        if flow.expires_at and time.monotonic() > flow.expires_at:
            self._flows.pop(state, None)
            return {"ok": False, "expired": True, "message": "De code is verlopen; start opnieuw."}
        try:
            status, _bundle = await flow.tokens.device_token(flow.device_code)
        except WeheatRateLimited:
            flow.interval = min(30.0, flow.interval + 5.0)
            return {"ok": True, "pending": True, "interval": flow.interval}
        except (WeheatAuthError, WeheatUnavailable) as exc:
            self._flows.pop(state, None)
            return {"ok": False, "message": str(exc)}
        if status == "pending":
            return {"ok": True, "pending": True, "interval": flow.interval}
        if status == "slow_down":
            flow.interval = min(30.0, flow.interval + 5.0)
            return {"ok": True, "pending": True, "interval": flow.interval}
        self._flows.pop(state, None)
        return await self._auth_result(flow.tokens, options)

    async def preview(self, options: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": False,
            "message": "Gebruik Inloggen bij Weheat om de koppeling te maken.",
        }

    # -- assets en configuratie ----------------------------------------------

    def default_assets(self, device: DiscoveredDevice) -> list[AssetConfig]:
        metadata = dict(device.metadata or {})
        pump = dict(metadata.get("pump") or {})
        model = str(pump.get("model") or "").strip()
        name = str(pump.get("name") or "").strip() or (f"Weheat {model}".strip() or "Weheat warmtepomp")
        return [
            AssetConfig(
                id="heat_pump",
                name=name,
                kind=AssetKind.HEAT_PUMP,
                adapter=device.plugin_id,
                capabilities=list(HEAT_PUMP_CAPABILITIES),
                limits=AssetLimits(phases=1),
                brand="Weheat",
                model=model,
            )
        ]

    def configure_config(self, config: HemsConfig, options: dict[str, Any], adapter_id: str) -> None:
        data_dir = Path(str(options.get("data_dir") or "data"))
        pending = TokenStore(data_dir / PENDING_TOKEN_FILE)
        if pending.exists:
            bundle = pending.load(force=True)
            if bundle is not None:
                target_path = Path(str(options.get("token_file") or (data_dir / f"weheat-{adapter_id}.json")))
                TokenStore(target_path).save(bundle)
                pending.delete()

        own = [
            asset
            for asset in config.assets
            if asset.adapter == adapter_id and asset.kind is AssetKind.HEAT_PUMP
        ]
        if not own:
            return
        config.heat_pump.asset_id = own[0].id
        config.heat_pump.sg_ready_enabled = False
        raw_max = options.get("max_power_w")
        try:
            max_power = float(raw_max) if raw_max not in (None, "") else 0.0
        except (TypeError, ValueError):
            max_power = 0.0
        if max_power > 0:
            config.heat_pump.max_power_w = max_power

    # -- adapter --------------------------------------------------------------

    def build_adapter(
        self,
        adapter_config: Any,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> Adapter:
        return WeheatAdapter(adapter_config, assets, tz, transport=self.transport)

    # -- intern ---------------------------------------------------------------

    def _prune_flows(self) -> None:
        now = time.monotonic()
        for state in [key for key, flow in self._flows.items() if now - flow.created_at > FLOW_TTL_S]:
            self._flows.pop(state, None)

    @staticmethod
    def _pending_store(options: dict[str, Any]) -> TokenStore:
        data_dir = Path(str(options.get("data_dir") or "data"))
        return TokenStore(data_dir / PENDING_TOKEN_FILE)

    def _tokens(self, options: dict[str, Any], store: TokenStore) -> TokenManager:
        return TokenManager(
            store,
            client_id=str(options.get("client_id") or "").strip(),
            client_secret=str(options.get("client_secret") or "").strip(),
            api_base=str(options.get("api_base") or DEFAULT_API_BASE).strip(),
            token_url=str(options.get("token_url") or DEFAULT_TOKEN_URL).strip(),
            transport=self.transport,
        )

    async def _auth_result(self, tokens: TokenManager, options: dict[str, Any]) -> dict[str, Any]:
        client = WeheatClient(tokens.api_base, tokens, transport=self.transport)
        try:
            pumps = await client.list_pumps()
        except (WeheatAuthError, WeheatRateLimited, WeheatUnavailable, WeheatError) as exc:
            return {"ok": False, "message": str(exc)}
        if not pumps:
            return {"ok": False, "message": "Geen actieve warmtepomp gevonden in dit account"}

        bundel = tokens.current()
        if bundel is not None:
            with contextlib.suppress(Exception):
                user = await client.current_user()
                email = str(user.get("email") or user.get("emailAddress") or "").strip()
                if email and bundel.account != email:
                    bundel.account = email
                    tokens.store.save(bundel)

        pump = pumps[0]
        values: dict[str, float] = {}
        message = f"{pump.display_name} · {state_label(pump.state)}"
        try:
            log = await client.latest_log(pump.id)
            energy = await client.energy_totals(pump.id)
        except WeheatError:
            log = None
            energy = None
        if log is not None:
            values["Elektrisch vermogen (W)"] = round(float(log.power_in_w or 0.0), 1)
            if log.cop is not None:
                values["COP"] = round(log.cop, 2)
            if log.water_out_c is not None:
                values["Aanvoer (°C)"] = log.water_out_c
            if log.air_in_c is not None:
                values["Buiten (°C)"] = log.air_in_c
            message = f"{pump.display_name} · {log.state_label}"
        if energy is not None and energy.seasonal_cop is not None:
            values["Seizoens-COP"] = energy.seasonal_cop
        account = bundel.account if bundel is not None else ""
        if account:
            message = f"{message} · {mask_email(account)}"
        return {
            "ok": True,
            "done": True,
            "message": message,
            "model": pump.model,
            "values": values,
            "pumps": [pump.as_dict() for pump in pumps],
            "account": mask_email(account) if account else "",
        }


def _extract_code(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if "code=" in text:
        with contextlib.suppress(Exception):
            query = parse_qs(urlsplit(text).query)
            codes = query.get("code") or []
            if codes:
                return codes[0]
    return text if "://" not in text else ""


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


PLUGIN = WeheatPlugin()
