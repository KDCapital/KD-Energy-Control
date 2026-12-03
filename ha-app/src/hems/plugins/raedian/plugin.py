"""RAEDIAN NEO/NEX AC-laadpaal plugin, protocol volgens het evcc Raedian-driver."""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter
from ...core.domain import AssetConfig, AssetKind, AssetLimits, Capability
from ...core.timeutil import DEFAULT_TZ
from ..contract import DeviceCategory, DevicePlugin, PluginManifest
from .adapter import RaedianAdapter


class RaedianPlugin(DevicePlugin):
    manifest = PluginManifest(
        id="raedian",
        name="RAEDIAN NEO/NEX laadpaal",
        vendor="RAEDIAN",
        version="1.0.0",
        description="RAEDIAN NEO/NEX AC-laadpaal via Modbus TCP of RS485 (evcc-compatibel).",
        kinds=(AssetKind.EV_CHARGER,),
        categories=(DeviceCategory.EV_CHARGER,),
        models=[
            {"id": "raedian-neo", "name": "RAEDIAN NEO", "model": "NEO AC Wallbox"},
            {"id": "raedian-nex", "name": "RAEDIAN NEX", "model": "NEX AC Wallbox"},
        ],
        transports=[
            {"id": "tcpip", "label": "Modbus TCP (netwerk, TCP-protocol)", "default_port": 502},
            {"id": "rtu_tcp", "label": "Modbus RTU over TCP (RS485-gateway)", "default_port": 502},
            {"id": "rs485", "label": "Modbus RTU (USB/RS485-serieel)", "default_port": 0},
        ],
        capabilities=(
            Capability.MEASURE_POWER,
            Capability.MEASURE_ENERGY,
            Capability.MEASURE_PHASES,
            Capability.SET_CURRENT,
            Capability.SET_ON_OFF,
            Capability.SET_PHASE_MODE,
        ),
        discovery=False,
        docs_url="https://docs.evcc.io/en/nightly/chargers/raedian-neo-ac-wallbox/",
        option_schema={
            "transport": {"type": "string", "enum": ["tcpip", "rs485"]},
            "host": {"type": "string"},
            "port": {"type": "integer", "default": 502},
            "device": {"type": "string"},
            "baudrate": {"type": "integer", "default": 9600},
            "unit_id": {"type": "integer", "default": 1},
            "mid_meter": {
                "type": "boolean",
                "default": True,
                "label": "MID-gecertificeerde meter (0x801E)",
            },
        },
    )

    async def preview(self, options: dict[str, Any]) -> dict[str, Any]:
        from .transport import RaedianTransportError, SerialTransport, TcpTransport

        transport_name = str(options.get("transport", "tcpip"))
        timeout = 4.0
        transport = (
            SerialTransport(
                str(options.get("device", "")),
                baudrate=int(options.get("baudrate", 9600) or 9600),
                unit_id=int(options.get("unit_id", 1) or 1),
                timeout_s=timeout,
            )
            if transport_name == "rs485"
            else TcpTransport(
                str(options.get("host", "")),
                int(options.get("port", 502) or 502),
                int(options.get("unit_id", 1) or 1),
                timeout,
                rtu=transport_name == "rtu_tcp",
            )
        )
        try:
            await transport.start()
            status = await transport.read(0x800C, 2)
            power = await transport.read(0x801C, 2)
            currents = await transport.read(0x8010, 6)
            voltages = await transport.read(0x8016, 6)
            status_byte = (status[1] >> 8) & 0xFF if len(status) >= 2 else 0
            return {
                "ok": True,
                "model": "RAEDIAN NEO/NEX",
                "values": {
                    "status_code": status_byte & 0x7F,
                    "power_w": (power[0] << 16) | power[1],
                    "current_l1_a": ((currents[0] << 16) | currents[1]) / 1000.0,
                    "current_l2_a": ((currents[2] << 16) | currents[3]) / 1000.0,
                    "current_l3_a": ((currents[4] << 16) | currents[5]) / 1000.0,
                    "voltage_l1_v": ((voltages[0] << 16) | voltages[1]) / 10.0,
                    "voltage_l2_v": ((voltages[2] << 16) | voltages[3]) / 10.0,
                    "voltage_l3_v": ((voltages[4] << 16) | voltages[5]) / 10.0,
                },
            }
        except (RaedianTransportError, OSError, ValueError) as exc:
            return {"ok": False, "message": str(exc)}
        finally:
            await transport.close()

    def build_adapter(
        self,
        adapter_config: Any,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> Adapter:
        return RaedianAdapter(adapter_config, assets, tz)

    def default_assets(self, device: Any) -> list[AssetConfig]:
        return [
            AssetConfig(
                id="ev_charger",
                name="RAEDIAN laadpaal",
                kind=AssetKind.EV_CHARGER,
                adapter="raedian",
                capabilities=[
                    Capability.MEASURE_POWER,
                    Capability.MEASURE_ENERGY,
                    Capability.MEASURE_PHASES,
                    Capability.SET_CURRENT,
                    Capability.SET_ON_OFF,
                    Capability.SET_PHASE_MODE,
                ],
                limits=AssetLimits(phases=3, min_current_a=6.0, max_current_a=16.0, max_power_w=11040.0),
                brand="RAEDIAN",
                model="NEO/NEX AC Wallbox",
            )
        ]


PLUGIN = RaedianPlugin()
