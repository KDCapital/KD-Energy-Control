"""Deye hybride omvormerplugin.

Eén plugin voor de 3-fase LV- en HV-families. De plugin leest de identiteit uit
de registers 000-059 en kiest daarna het familieprofiel. Beide transporten
(Solarman V5 en Modbus TCP) gebruiken hetzelfde profiel en dezelfde controller.
"""

from __future__ import annotations

import contextlib
import logging
from typing import Any
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter
from ...config import HemsConfig
from ...core.domain import AssetConfig, AssetKind, AssetLimits, Capability
from ...core.timeutil import DEFAULT_TZ
from ..contract import DeviceCategory, DevicePlugin, PluginManifest
from .adapter import DeyeAdapter
from .identity import (
    ALLOW_REMOTE_REGISTER,
    GRID_RELAY_REGISTER,
    read_identity_auto,
)
from .profiles import (
    build_read_blocks,
    decode_points,
    filtered_points,
    high_addresses,
    profile_for_device_type,
    profile_for_id,
    profile_models,
)
from .transports import ByteSwapTransport, ModbusTcpTransport, SolarmanV5Transport

logger = logging.getLogger(__name__)


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "ja", "on", "aan"}
    if value is None:
        return default
    return bool(value)


def _transport(options: dict[str, Any]) -> Any:
    name = str(options.get("transport") or "modbus_tcp").strip()
    host = str(options.get("host") or "").strip()
    port = int(_float(options.get("port"), 8899 if name.startswith("solarman") else 502))
    unit_id = int(_float(options.get("unit_id"), 1))
    timeout = _float(options.get("timeout_s"), 5.0)
    if name.startswith("solarman"):
        return SolarmanV5Transport(
            host,
            int(_float(options.get("logger_serial"), 0)),
            port=port,
            unit_id=unit_id,
            timeout_s=timeout,
        )
    return ModbusTcpTransport(host, port=port, unit_id=unit_id, timeout_s=timeout)


def _select_profile(options: dict[str, Any], identity: Any) -> Any:
    requested = str(options.get("profile") or options.get("model") or "auto").strip()
    if requested and requested != "auto":
        candidate = profile_for_id(requested)
        if candidate is not None and identity.device_type in candidate.device_types:
            return candidate
    return profile_for_device_type(identity.device_type)


class DeyePlugin(DevicePlugin):
    manifest = PluginManifest(
        id="deye",
        name="Deye hybride omvormers",
        vendor="Deye",
        version="1.0.0",
        description=(
            "Deye 3-fase LV/HV hybride omvormers via Solarman V5 of Modbus TCP. "
            "Leest identiteit, model en firmware uit de Modbus-registers en kan "
            "na expliciete opt-in de batterij via Remote Mode sturen."
        ),
        kinds=(AssetKind.PV_INVERTER, AssetKind.BATTERY, AssetKind.GRID_METER),
        categories=(DeviceCategory.HYBRID_INVERTER,),
        models=profile_models(),
        transports=[
            {
                "id": "modbus_tcp",
                "label": "Modbus TCP (RS485-gateway, aanbevolen)",
                "default_port": 502,
            },
            {
                "id": "solarman_v5",
                "label": "Solarman V5-dongle",
                "default_port": 8899,
            },
        ],
        capabilities=(
            Capability.MEASURE_POWER,
            Capability.READ_SOC,
            Capability.READ_TEMPERATURE,
            Capability.SET_POWER,
        ),
        discovery=False,
        docs_url="https://github.com/KDCapital/KD-Energy-Control/blob/main/docs/PLUGINS.md",
        option_schema={
            "host": {"type": "string", "label": "IP-adres / host", "required": True},
            "transport": {
                "type": "string",
                "label": "Verbinding",
                "enum": ["modbus_tcp", "solarman_v5"],
                "default": "modbus_tcp",
            },
            "port": {"type": "integer", "label": "Poort", "default": 502},
            "unit_id": {"type": "integer", "label": "Unit ID", "default": 1},
            "logger_serial": {
                "type": "integer",
                "label": "Solarman loggerserie",
                "help": "Alleen nodig bij Solarman V5; staat op de dongle.",
            },
            "profile": {
                "type": "string",
                "label": "Model",
                "enum": ["auto", "deye_3ph_lv", "deye_3ph_hv"],
                "default": "auto",
            },
            "ct_as_grid_meter": {
                "type": "boolean",
                "label": "Deye-CT als netmeter",
                "default": False,
                "help": "Alleen aanzetten als de CT op de hoofdvoeding zit.",
            },
            "battery_capacity_kwh": {"type": "number", "label": "Batterijcapaciteit (kWh)"},
            "battery_max_charge_w": {"type": "number", "label": "Max laadvermogen (W)"},
            "battery_max_discharge_w": {"type": "number", "label": "Max ontlaadvermogen (W)"},
            "battery_min_soc_pct": {"type": "number", "label": "Min. SOC (%)", "default": 10},
            "battery_max_soc_pct": {"type": "number", "label": "Max. SOC (%)", "default": 100},
            "battery_reserve_soc_pct": {"type": "number", "label": "Reserve-SOC (%)", "default": 10},
            "control_enabled": {
                "type": "boolean",
                "label": "Batterijbesturing (Remote Mode)",
                "default": False,
                "help": "Standaard uit. Alleen aanzetten na controle van Allow_Remote en de Phase 0-probe.",
            },
            "interval_s": {"type": "number", "label": "Pollinterval (s)", "default": 5},
            "watchdog_s": {"type": "integer", "label": "Watchdog (s)", "default": 120},
        },
    )

    async def preview(self, options: dict[str, Any]) -> dict[str, Any]:
        host = str(options.get("host") or "").strip()
        if not host:
            return {"ok": False, "message": "Vul een IP-adres of host in"}
        transport = _transport(options)
        try:
            await transport.start()
            identity = await read_identity_auto(transport)
            if identity.byte_swap:
                transport = ByteSwapTransport(transport)
            profile = _select_profile(options, identity)
            if profile is None:
                return {
                    "ok": False,
                    "message": f"Device type 0x{identity.device_type:04X} wordt nog niet ondersteund",
                    "identity": identity.as_dict(),
                }
            points = filtered_points(profile, identity)
            blocks = build_read_blocks(points, include_high=profile.high_words_required)
            raw: dict[int, int] = {}
            for block in blocks:
                values = await transport.read_holding(block.start, block.count)
                for offset, value in enumerate(values):
                    raw[block.start + offset] = int(value)
            if not profile.high_words_required:
                for high_address in high_addresses(points):
                    with contextlib.suppress(Exception):
                        high = await transport.read_holding(high_address, 1)
                        raw[high_address] = int(high[0])
            for address in (ALLOW_REMOTE_REGISTER, GRID_RELAY_REGISTER):
                with contextlib.suppress(Exception):
                    value = await transport.read_holding(address, 1)
                    raw[address] = int(value[0])
            decoded = decode_points(points, raw)
            if ALLOW_REMOTE_REGISTER in raw:
                decoded["allow_remote"] = float(raw[ALLOW_REMOTE_REGISTER])
            if GRID_RELAY_REGISTER in raw:
                decoded["grid_relay"] = float(raw[GRID_RELAY_REGISTER])
            control_ready = bool(identity.control_ready and profile.control is not None)
            message = ""
            if identity.allow_remote is False:
                message = (
                    "Allow_Remote staat op 10, maar Remote Mode via 1100 wordt "
                    "alsnog geprobeerd en via de effectiviteitsmonitor bewaakt."
                )
            elif identity.allow_remote is None:
                message = (
                    "Allow_Remote (register 228) is niet leesbaar; "
                    "Remote Mode wordt geprobeerd en via de effectiviteitsmonitor bewaakt."
                )
            if not control_ready:
                if identity.grid_relay_closed is not True:
                    message = "Netrelais open of onbekend; Remote Mode is niet beschikbaar."
                elif profile.control is None:
                    message = "Dit profiel ondersteunt geen Remote Mode."
            return {
                "ok": True,
                "model": identity.model_label,
                "profile": profile.id,
                "family": identity.family,
                "identity": identity.as_dict(),
                "values": decoded,
                "control_ready": control_ready,
                "message": message,
            }
        except Exception as exc:
            return {"ok": False, "message": f"Deye-preview mislukt: {exc}"}
        finally:
            with contextlib.suppress(Exception):
                await transport.close()

    def build_adapter(
        self,
        adapter_config: Any,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> Adapter:
        return DeyeAdapter(adapter_config, assets, tz)

    def default_assets(self, device: Any) -> list[AssetConfig]:
        model = str(getattr(device, "product", "") or "")
        return [
            AssetConfig(
                id="pv",
                name="Deye PV",
                kind=AssetKind.PV_INVERTER,
                adapter="deye",
                capabilities=[Capability.MEASURE_POWER],
                limits=AssetLimits(phases=3),
                brand="Deye",
                model=model,
            ),
            AssetConfig(
                id="battery",
                name="Deye batterij",
                kind=AssetKind.BATTERY,
                adapter="deye",
                capabilities=[
                    Capability.MEASURE_POWER,
                    Capability.READ_SOC,
                    Capability.READ_TEMPERATURE,
                ],
                limits=AssetLimits(
                    capacity_kwh=10.0,
                    max_charge_w=5000.0,
                    max_discharge_w=5000.0,
                    min_soc_pct=10.0,
                    max_soc_pct=100.0,
                    phases=1,
                ),
                brand="Deye",
                model=model,
            ),
        ]

    def configure_config(
        self,
        config: HemsConfig,
        options: dict[str, Any],
        adapter_id: str,
    ) -> None:
        """Werk batterijspecs, CT-rol en capabilities bij na de setupwizard."""
        control_enabled = _bool(options.get("control_enabled"), False)
        capacity = _float(options.get("battery_capacity_kwh"), 0.0)
        max_charge = _float(options.get("battery_max_charge_w"), 0.0)
        max_discharge = _float(options.get("battery_max_discharge_w"), 0.0)
        min_soc = (
            _float(options.get("battery_min_soc_pct"), 0.0)
            if options.get("battery_min_soc_pct") not in (None, "")
            else None
        )
        max_soc = (
            _float(options.get("battery_max_soc_pct"), 100.0)
            if options.get("battery_max_soc_pct") not in (None, "")
            else None
        )
        reserve_soc = (
            _float(options.get("battery_reserve_soc_pct"), 0.0)
            if options.get("battery_reserve_soc_pct") not in (None, "")
            else None
        )
        if control_enabled and (
            capacity <= 0
            or max_charge <= 0
            or max_discharge <= 0
            or min_soc is None
            or max_soc is None
        ):
            logger.warning(
                "Deye: control_enabled zonder volledige batterijspecificaties; "
                "SET_POWER wordt niet toegekend"
            )
            control_enabled = False

        own_assets = [asset for asset in config.assets if asset.adapter == adapter_id]
        battery_assets = [asset for asset in own_assets if asset.kind is AssetKind.BATTERY]
        for asset in battery_assets:
            caps = set(asset.capabilities)
            caps.update(
                {
                    Capability.MEASURE_POWER,
                    Capability.READ_SOC,
                    Capability.READ_TEMPERATURE,
                }
            )
            if control_enabled:
                caps.add(Capability.SET_POWER)
            else:
                caps.discard(Capability.SET_POWER)
            asset.capabilities = sorted(caps, key=lambda item: item.value)
            if capacity > 0:
                asset.limits.capacity_kwh = capacity
            if max_charge > 0:
                asset.limits.max_charge_w = max_charge
            if max_discharge > 0:
                asset.limits.max_discharge_w = max_discharge
            if max_soc is not None and max_soc > 0:
                asset.limits.max_soc_pct = max_soc
            if min_soc is not None and min_soc >= 0:
                asset.limits.min_soc_pct = min_soc

        if battery_assets:
            config.battery.enabled = True
            config.battery.asset_id = battery_assets[0].id
        if capacity > 0:
            config.battery.capacity_kwh = capacity
        if max_charge > 0:
            config.battery.max_charge_w = max_charge
        if max_discharge > 0:
            config.battery.max_discharge_w = max_discharge
        if min_soc is not None and min_soc >= 0:
            config.battery.min_soc_pct = min_soc
        if max_soc is not None and max_soc > 0:
            config.battery.max_soc_pct = max_soc
        if reserve_soc is not None and reserve_soc >= 0:
            config.battery.reserve_soc_pct = reserve_soc
        # v1 doet geen netladen; de plugin begrenst laden op PV-overschot.
        config.battery.allow_grid_charge = False
        config.battery.grid_charge_tax_ack = False

        grid_assets = [asset for asset in own_assets if asset.kind is AssetKind.GRID_METER]
        if _bool(options.get("ct_as_grid_meter"), False):
            if not grid_assets:
                grid_id = "grid_deye"
                index = 2
                while any(asset.id == grid_id for asset in config.assets):
                    grid_id = f"grid_deye_{index}"
                    index += 1
                config.assets.append(
                    AssetConfig(
                        id=grid_id,
                        name="Deye CT netmeter",
                        kind=AssetKind.GRID_METER,
                        adapter=adapter_id,
                        capabilities=[Capability.MEASURE_POWER, Capability.MEASURE_PHASES],
                        limits=AssetLimits(phases=3, max_current_a=25.0),
                        brand="Deye",
                    )
                )
        else:
            config.assets = [
                asset
                for asset in config.assets
                if not (asset.adapter == adapter_id and asset.kind is AssetKind.GRID_METER)
            ]


PLUGIN = DeyePlugin()
