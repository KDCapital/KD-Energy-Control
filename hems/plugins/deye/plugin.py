"""Deye hybride-omvormerplugin met declaratieve modelprofielen."""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter
from ...core.domain import AssetConfig, AssetKind, AssetLimits, Capability
from ...core.timeutil import DEFAULT_TZ
from ..contract import DeviceCategory, DevicePlugin, PluginManifest
from .adapter import DeyeAdapter
from .profiles import profile_models


class DeyePlugin(DevicePlugin):
    manifest = PluginManifest(
        id="deye",
        name="Deye hybride omvormers",
        vendor="Deye",
        version="1.1.0",
        description="Deye hybride omvormers via Solarman V5-dongle of Modbus TCP/RS485-gateway.",
        kinds=(AssetKind.PV_INVERTER, AssetKind.BATTERY),
        categories=(DeviceCategory.HYBRID_INVERTER,),
        models=profile_models(),
        transports=[
            {"id": "solarman_v5", "label": "Solarman Wi-Fi/LAN-dongle", "default_port": 8899},
            {"id": "modbus_tcp", "label": "Modbus TCP / RS485-gateway", "default_port": 502},
        ],
        capabilities=(
            Capability.MEASURE_POWER,
            Capability.MEASURE_ENERGY,
            Capability.READ_SOC,
            Capability.READ_TEMPERATURE,
        ),
        discovery=False,
        docs_url="https://github.com/boronz/KD-Energy-Control/blob/main/docs/PLUGINS.md",
        option_schema={
            "host": {"type": "string", "required": True},
            "transport": {"type": "string", "enum": ["solarman_v5", "modbus_tcp"]},
            "port": {"type": "integer"},
            "unit_id": {"type": "integer", "default": 1},
            "logger_serial": {"type": "integer", "description": "Serienummer op de Solarman-dongle"},
            "profile": {"type": "string"},
            "ct_as_grid_meter": {"type": "boolean", "default": False},
            "inverter_grid_fuse_a": {"type": "number", "default": 16.0, "description": "Zekering inverter netingang per fase (A)"},
            "inverter_grid_limit_a": {"type": "number", "default": 16.0, "description": "Toegestane netstroom inverter per fase (A)"},
            "inverter_load_fuse_a": {"type": "number", "default": 16.0, "description": "Zekering inverter loaduitgang per fase (A)"},
            "inverter_load_limit_a": {"type": "number", "default": 16.0, "description": "Toegestane loadstroom inverter per fase (A)"},
            "inverter_load_phases": {"type": "integer", "default": 3},
            "native_control_enabled": {"type": "boolean", "default": False},
            "native_max_discharge_current_a": {"type": "number", "default": 100.0},
            "native_max_charge_current_a": {"type": "number", "default": 100.0},
            "native_grid_charge_current_a": {"type": "number", "default": 60.0},
            "native_tou_floor_soc": {"type": "number", "default": 10.0},
            "tou_power_scale": {"type": "integer", "default": 1},
        },
    )

    async def preview(self, options: dict[str, Any]) -> dict[str, Any]:
        from .profiles import PROFILES, profile_for
        from .transports import DeyeTransportError, ModbusTcpTransport, SolarmanV5Transport

        profile = profile_for(str(options.get("profile", ""))) or (
            PROFILES[0] if PROFILES else None
        )
        if profile is None:
            return {"ok": False, "message": "Geen Deye-profiel gevonden"}
        transport_name = str(options.get("transport", profile.transport))
        port = int(options.get("port", 8899 if transport_name == "solarman_v5" else 502))
        unit_id = int(options.get("unit_id", profile.unit_id))
        host = str(options.get("host", "")).strip()
        transport = (
            ModbusTcpTransport(host, port, unit_id)
            if transport_name == "modbus_tcp"
            else SolarmanV5Transport(host, port, int(options.get("logger_serial", 0) or 0), unit_id)
        )
        try:
            await transport.start()
            values: dict[str, float] = {}
            for point in profile.points:
                values[point.key] = profile.decode(point.key, await transport.read_holding(point.address, point.count))
            for index in (1, 2, 3):
                power = values.get(f"load_l{index}_power")
                voltage = values.get(f"load_l{index}_voltage")
                if power is not None and voltage and voltage > 1:
                    values[f"load_l{index}_current"] = abs(power) / voltage
            return {
                "ok": True,
                "model": profile.model,
                "profile": profile.id,
                "read_only": profile.read_only,
                "ct_available": all(
                    key in values
                    for key in ("grid_power", "grid_l1_power", "grid_l2_power", "grid_l3_power")
                ),
                "values": values,
            }
        except (DeyeTransportError, ValueError, OSError) as exc:
            return {"ok": False, "message": str(exc)}
        finally:
            await transport.close()

    def build_adapter(
        self,
        adapter_config: Any,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> Adapter:
        return DeyeAdapter(adapter_config, assets, tz)

    def default_assets(self, device: Any) -> list[AssetConfig]:
        return [
            AssetConfig(
                id="pv",
                name="Deye PV",
                kind=AssetKind.PV_INVERTER,
                adapter="deye",
                capabilities=[Capability.MEASURE_POWER],
                limits=AssetLimits(phases=3),
                brand="Deye",
                model=self.manifest.models[0]["model"] if self.manifest.models else "",
            ),
            AssetConfig(
                id="battery",
                name="Deye batterij",
                kind=AssetKind.BATTERY,
                adapter="deye",
                capabilities=[Capability.MEASURE_POWER, Capability.READ_SOC, Capability.READ_TEMPERATURE],
                limits=AssetLimits(phases=1),
                brand="Deye",
                model=self.manifest.models[0]["model"] if self.manifest.models else "",
            ),
        ]


PLUGIN = DeyePlugin()
