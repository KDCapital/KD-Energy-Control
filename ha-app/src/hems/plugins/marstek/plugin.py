"""Marstek-plugin: Venus-accu's via Open API of Modbus.

De plugin ondersteunt één unit per adapter. Meerdere units worden als aparte
adapters toegevoegd en door de kern tot één batterijgroep gebundeld. De
standaardregeling is de HEMS-P1-lus; de Marstek-CT is alleen een optionele
terugvaloptie.
"""

from __future__ import annotations

import contextlib
import logging
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter
from ...config import HemsConfig
from ...core.domain import AssetConfig, AssetKind, AssetLimits, Capability
from ...core.timeutil import DEFAULT_TZ
from ..contract import DeviceCategory, DevicePlugin, DiscoveredDevice, PluginContext, PluginManifest
from .adapter import MarstekAdapter, build_client
from .client import MarstekError
from .models import MODELS, detect_model, model_by_id
from .openapi import discover_devices

logger = logging.getLogger(__name__)


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "ja", "on", "aan"}
    if value is None:
        return default
    return bool(value)


def _text(options: dict[str, Any], key: str, default: str = "") -> str:
    value = options.get(key, default)
    return str(value).strip() if value is not None else default


class MarstekPlugin(DevicePlugin):
    manifest = PluginManifest(
        id="marstek",
        name="Marstek thuisbatterijen",
        vendor="Marstek",
        version="1.0.0",
        description=(
            "Marstek Venus-accu's via de lokale Open API (UDP) of Modbus TCP/RTU. "
            "Leest SOC, vermogen, energie en temperatuur en kan de accu via "
            "Passive/forced mode aansturen. Meerdere units en fasebewaking "
            "worden ondersteund."
        ),
        kinds=(AssetKind.BATTERY,),
        categories=(DeviceCategory.BATTERY,),
        models=[
            {"id": "auto", "label": "Automatisch (aanbevolen)"},
            *[{"id": model.id, "label": model.label} for model in MODELS],
        ],
        transports=[
            {
                "id": "openapi",
                "label": "Open API (UDP, aanbevolen)",
                "default_port": 30000,
            },
            {
                "id": "modbus_tcp",
                "label": "Modbus TCP (RJ45, poort 502)",
                "default_port": 502,
            },
            {
                "id": "modbus_rtu",
                "label": "Modbus RTU (RS-485 / USB)",
                "default_port": 0,
            },
        ],
        capabilities=(
            Capability.MEASURE_POWER,
            Capability.READ_SOC,
            Capability.READ_TEMPERATURE,
            Capability.SET_POWER,
        ),
        discovery=True,
        docs_url="https://github.com/KDCapital/KD-Energy-Control/blob/main/docs/PLUGINS.md",
        option_schema={
            "host": {"type": "string", "label": "IP-adres / host", "required": False},
            "port": {"type": "integer", "label": "Poort", "default": 30000},
            "transport": {
                "type": "string",
                "label": "Verbinding",
                "enum": ["openapi", "modbus_tcp", "modbus_rtu"],
                "default": "openapi",
            },
            "device": {
                "type": "string",
                "label": "Seriële poort",
                "help": "Alleen bij Modbus RTU, bijvoorbeeld /dev/ttyUSB0.",
            },
            "unit_id": {"type": "integer", "label": "Modbus unit ID", "default": 1},
            "baudrate": {"type": "integer", "label": "Baudrate", "default": 115200},
            "phase": {
                "type": "integer",
                "label": "Fase (1, 2 of 3)",
                "help": "De fase waarop deze enkelfase-accu is aangesloten.",
                "default": 0,
            },
            "control_enabled": {
                "type": "boolean",
                "label": "Batterijbesturing via HEMS",
                "default": True,
            },
            "grid_control": {
                "type": "string",
                "label": "Netaansluiting regelen",
                "enum": ["hems", "marstek_ct", "hybrid"],
                "default": "hems",
            },
            "on_control_loss": {
                "type": "string",
                "label": "Terugval bij wegvallen HEMS",
                "enum": ["idle", "auto_ct", "last_setpoint"],
                "default": "idle",
            },
            "battery_capacity_kwh": {
                "type": "number",
                "label": "Capaciteit (kWh)",
                "default": 0,
            },
            "battery_max_charge_w": {
                "type": "number",
                "label": "Max. laadvermogen (W)",
                "default": 0,
            },
            "battery_max_discharge_w": {
                "type": "number",
                "label": "Max. ontlaadvermogen (W)",
                "default": 0,
            },
            "battery_min_soc_pct": {
                "type": "number",
                "label": "Min. SOC (%)",
                "default": 10,
            },
            "battery_max_soc_pct": {
                "type": "number",
                "label": "Max. SOC (%)",
                "default": 100,
            },
            "battery_reserve_soc_pct": {
                "type": "number",
                "label": "Reserve-SOC (%)",
                "default": 10,
            },
        },
    )

    # ------------------------------------------------------------------
    # Discovery en preview
    # ------------------------------------------------------------------
    async def discover(self, context: PluginContext) -> list[DiscoveredDevice]:
        try:
            found = await discover_devices(
                hosts=context.hosts or None,
                timeout_s=context.timeout_s,
            )
        except Exception as exc:
            logger.debug("Marstek-discovery mislukt: %s", exc)
            return []
        devices: list[DiscoveredDevice] = []
        for item in found:
            model = detect_model(item.device_type)
            devices.append(
                DiscoveredDevice(
                    plugin_id=self.manifest.id,
                    device_id=item.mac or item.host,
                    host=item.host,
                    port=item.port,
                    name=model.label,
                    product=item.device_type or model.label,
                    serial=item.mac,
                    api_version="openapi",
                    auth_required=False,
                    metadata={
                        "device_type": item.device_type,
                        "version": item.version,
                        "mac": item.mac,
                        "transport": "openapi",
                        "model": model.id,
                    },
                )
            )
        return devices

    async def preview(self, options: dict[str, Any]) -> dict[str, Any]:
        client = build_client(options)
        try:
            await client.start()
            status = await client.read_status()
            return {
                "ok": True,
                "model": status.model_label or "Marstek",
                "firmware": status.firmware,
                "soc_pct": status.soc_pct,
                "power_w": status.power_w,
                "capacity_kwh": status.capacity_kwh,
                "max_charge_w": status.max_charge_w,
                "max_discharge_w": status.max_discharge_w,
                "mode": status.mode,
                "phase": _int(options.get("phase"), 0) or None,
                "values": status.as_dict(),
            }
        except MarstekError as exc:
            return {"ok": False, "message": f"Marstek-preview mislukt: {exc}"}
        except Exception as exc:
            return {"ok": False, "message": f"Marstek-preview mislukt: {exc}"}
        finally:
            with contextlib.suppress(Exception):
                await client.close()

    # ------------------------------------------------------------------
    # Assets en configuratie
    # ------------------------------------------------------------------
    def _model_for(self, options: dict[str, Any], device_type: str = "") -> Any:
        requested = _text(options, "model", "auto")
        if requested and requested != "auto":
            model = model_by_id(requested)
            if model.id == requested:
                return model
        return detect_model(device_type)

    def default_assets(self, device: DiscoveredDevice) -> list[AssetConfig]:
        requested = str(device.metadata.get("model") or device.product or "auto")
        model = self._model_for(
            {"model": requested},
            str(device.metadata.get("device_type") or ""),
        )
        return [
            AssetConfig(
                id="battery",
                name=f"Marstek {model.label}",
                kind=AssetKind.BATTERY,
                adapter="marstek",
                capabilities=[
                    Capability.MEASURE_POWER,
                    Capability.READ_SOC,
                    Capability.READ_TEMPERATURE,
                ],
                limits=AssetLimits(
                    capacity_kwh=model.capacity_kwh,
                    max_charge_w=model.max_charge_w,
                    max_discharge_w=model.max_discharge_w,
                    min_soc_pct=10.0,
                    max_soc_pct=100.0,
                    phases=1,
                ),
                brand="Marstek",
                model=model.label,
                phase=1 if _int(device.metadata.get("phase"), 0) else None,
            )
        ]

    def configure_config(
        self,
        config: HemsConfig,
        options: dict[str, Any],
        adapter_id: str,
    ) -> None:
        control_enabled = _bool(options.get("control_enabled"), True)
        grid_control_raw = _text(options, "grid_control", "hems") or "hems"
        if grid_control_raw not in {"hems", "marstek_ct", "hybrid"}:
            grid_control_raw = "hems"
        grid_control = cast(
            Literal["hems", "marstek_ct", "hybrid"], grid_control_raw
        )
        loss_raw = _text(options, "on_control_loss", "idle") or "idle"
        if loss_raw not in {"idle", "auto_ct", "last_setpoint"}:
            loss_raw = "idle"
        on_control_loss = cast(
            Literal["idle", "auto_ct", "last_setpoint"], loss_raw
        )
        phase = _int(options.get("phase"), 0) or None
        if config.grid.phases <= 1:
            phase = 1
        model = self._model_for(options)

        own_assets = [asset for asset in config.assets if asset.adapter == adapter_id]
        battery_assets = [asset for asset in own_assets if asset.kind is AssetKind.BATTERY]
        capacity = _float(options.get("battery_capacity_kwh"), 0.0)
        max_charge = _float(options.get("battery_max_charge_w"), 0.0)
        max_discharge = _float(options.get("battery_max_discharge_w"), 0.0)
        min_soc = max(0.0, min(100.0, _float(options.get("battery_min_soc_pct"), 10.0)))
        max_soc = max(min_soc, min(100.0, _float(options.get("battery_max_soc_pct"), 100.0)))
        reserve_soc = max(
            min_soc, min(max_soc, _float(options.get("battery_reserve_soc_pct"), min_soc))
        )

        control_allowed = control_enabled and grid_control != "marstek_ct"
        for asset in battery_assets:
            caps = set(asset.capabilities)
            caps.update(
                {
                    Capability.MEASURE_POWER,
                    Capability.READ_SOC,
                    Capability.READ_TEMPERATURE,
                }
            )
            if control_allowed:
                caps.add(Capability.SET_POWER)
            else:
                caps.discard(Capability.SET_POWER)
            asset.capabilities = sorted(caps, key=lambda item: item.value)
            asset.phase = phase
            asset.model = model.label
            if capacity > 0:
                asset.limits.capacity_kwh = capacity
            elif (asset.limits.capacity_kwh or 0.0) <= 0:
                asset.limits.capacity_kwh = model.capacity_kwh
            if max_charge > 0:
                asset.limits.max_charge_w = max_charge
            elif (asset.limits.max_charge_w or 0.0) <= 0:
                asset.limits.max_charge_w = model.max_charge_w
            if max_discharge > 0:
                asset.limits.max_discharge_w = max_discharge
            elif (asset.limits.max_discharge_w or 0.0) <= 0:
                asset.limits.max_discharge_w = model.max_discharge_w
            asset.limits.min_soc_pct = max(0.0, min(100.0, min_soc))
            asset.limits.max_soc_pct = max(asset.limits.min_soc_pct, min(100.0, max_soc))

        group_assets = [
            asset
            for asset in config.assets
            if asset.kind is AssetKind.BATTERY and asset.enabled
        ]
        config.battery.enabled = bool(group_assets)
        if group_assets:
            config.battery.asset_id = group_assets[0].id
            config.battery.asset_ids = [asset.id for asset in group_assets]
            config.battery.capacity_kwh = sum(
                max(0.0, float(asset.limits.capacity_kwh or 0.0)) for asset in group_assets
            ) or model.capacity_kwh
            config.battery.max_charge_w = sum(
                max(0.0, float(asset.limits.max_charge_w or 0.0)) for asset in group_assets
            )
            config.battery.max_discharge_w = sum(
                max(0.0, float(asset.limits.max_discharge_w or 0.0)) for asset in group_assets
            )
            config.battery.min_soc_pct = max(
                float(asset.limits.min_soc_pct) for asset in group_assets
            )
            config.battery.max_soc_pct = max(
                config.battery.min_soc_pct,
                min(float(asset.limits.max_soc_pct) for asset in group_assets),
            )
            config.battery.reserve_soc_pct = max(
                config.battery.min_soc_pct, float(reserve_soc)
            )
        config.battery.grid_control = grid_control
        config.battery.on_control_loss = on_control_loss
        config.battery.local_self_consumption = grid_control == "hybrid"

        if phase is not None and phase not in (1, 2, 3):
            phase = None
        # De gekozen fase hoort bij de adapter; de plugin bewaart hem in de
        # adapteropties zodat een herlaad dezelfde waarde houdt.
        options["phase"] = phase or 0
        if battery_assets:
            first = battery_assets[0]
            options["battery_capacity_kwh"] = first.limits.capacity_kwh
            options["battery_max_charge_w"] = first.limits.max_charge_w
            options["battery_max_discharge_w"] = first.limits.max_discharge_w
            options["battery_min_soc_pct"] = first.limits.min_soc_pct
            options["battery_max_soc_pct"] = first.limits.max_soc_pct
            options["battery_reserve_soc_pct"] = reserve_soc

    def build_adapter(
        self,
        adapter_config: Any,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> Adapter:
        return MarstekAdapter(adapter_config, assets, tz)

    def options_for(self, device: DiscoveredDevice) -> dict[str, Any]:
        return {
            "host": device.host,
            "port": device.port,
            "transport": "openapi",
            "device": "",
            "unit_id": 1,
            "phase": 0,
            "control_enabled": True,
            "grid_control": "hems",
            "on_control_loss": "idle",
        }


PLUGIN = MarstekPlugin()
