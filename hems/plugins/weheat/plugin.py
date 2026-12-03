"""Weheat warmtepomp-plugin (alleen lezen).

Eén plugin voor alle Weheat-modellen. Het model, de velden en de status komen
uit de API; de plugin heeft geen model-specifieke code en weigert geen enkel
model. Onbekende waarden degraderen naar "onbekend" in plaats van een fout.

De accountgegevens komen uitsluitend uit de setupwizard. Het wachtwoord wordt
eenmalig ingewisseld voor tokens en daarna weggegooid.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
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
from .auth import DEFAULT_API_BASE, DEFAULT_CLIENT_ID, DEFAULT_TOKEN_URL, TokenManager
from .client import WeheatClient
from .errors import WeheatError

HEAT_PUMP_CAPABILITIES = (
    Capability.MEASURE_POWER,
    Capability.MEASURE_ENERGY,
    Capability.READ_TEMPERATURE,
)

PENDING_TOKEN_FILE = "weheat-pending.json"


class WeheatPlugin(DevicePlugin):
    """Weheat Blackbird, Sparrow en Flint via de Weheat-cloud-API."""

    manifest = PluginManifest(
        id="weheat",
        name="Weheat warmtepomp",
        vendor="Weheat",
        version="1.0.0",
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
            "mode": "account",
            "fields": [
                {
                    "key": "account",
                    "type": "email",
                    "label": "Weheat-e-mailadres",
                    "required": True,
                    "autocomplete": "username",
                },
                {
                    "key": "password",
                    "type": "password",
                    "label": "Wachtwoord",
                    "secret": True,
                    "required": True,
                    "autocomplete": "current-password",
                    "help": "Wordt eenmalig gebruikt om in te loggen en nooit opgeslagen.",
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
            "heat_pump_id": {"type": "string", "description": "UUID van de warmtepomp"},
            "serial": {"type": "string", "description": "Serienummer"},
            "account": {"type": "string", "description": "Weheat-account (alleen weergave)"},
            "api_base": {"type": "string", "default": DEFAULT_API_BASE},
            "poll_interval_s": {"type": "number", "default": 120, "minimum": 60},
            "energy_interval_s": {"type": "number", "default": 1800, "minimum": 300},
            "max_power_w": {"type": "number", "description": "Optionele bovengrens voor de grafiek"},
        },
    )

    def __init__(self, transport: Any = None) -> None:
        self.transport = transport

    # -- setupwizard ----------------------------------------------------------

    async def preview(self, options: dict[str, Any]) -> dict[str, Any]:
        """Log eenmalig in en toon de pompen; slaat alleen tokens op, geen wachtwoord."""
        account = str(options.get("account") or "").strip()
        password = str(options.get("password") or "")
        if not account or not password:
            return {"ok": False, "message": "Vul het Weheat-e-mailadres en wachtwoord in"}

        data_dir = Path(str(options.get("data_dir") or "data"))
        store = TokenStore(data_dir / PENDING_TOKEN_FILE)
        tokens = self._tokens(store, options)
        client = WeheatClient(tokens.api_base, tokens, transport=self.transport)
        try:
            await tokens.login(account, password)
            pumps = await client.list_pumps()
        except WeheatError as exc:
            return {"ok": False, "message": str(exc)}

        if not pumps:
            return {
                "ok": False,
                "message": "Geen actieve warmtepomp gevonden in dit Weheat-account",
            }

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
            message = f"{pump.display_name} · {log.state_label} · {mask_email(account)}"
        if energy is not None and energy.seasonal_cop is not None:
            values["Seizoens-COP"] = energy.seasonal_cop

        return {
            "ok": True,
            "message": message,
            "model": pump.model,
            "values": values,
            "pumps": [pump.as_dict() for pump in pumps],
            "account": mask_email(account),
        }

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
        """Verplaats het tijdelijke token naar de adapter en zet de pompconfiguratie."""
        data_dir = Path(str(options.get("data_dir") or "data"))
        pending = TokenStore(data_dir / PENDING_TOKEN_FILE)
        if pending.exists:
            bundle = pending.load(force=True)
            account = str(options.get("account") or "").strip()
            # Alleen een pending token van hetzelfde account overnemen; een
            # achtergebleven bestand van een andere login mag niets overschrijven.
            if bundle is not None and (not account or bundle.account == account):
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

    def _tokens(self, store: TokenStore, options: dict[str, Any]) -> TokenManager:
        return TokenManager(
            store,
            client_id=str(options.get("client_id") or DEFAULT_CLIENT_ID).strip(),
            client_secret=str(options.get("client_secret") or "").strip(),
            api_base=str(options.get("api_base") or DEFAULT_API_BASE).strip(),
            token_url=str(options.get("auth_url") or DEFAULT_TOKEN_URL).strip(),
            transport=self.transport,
        )


PLUGIN = WeheatPlugin()
