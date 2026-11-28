"""Alfen Eve AC-laadpaal plugin (Modbus TCP)."""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter
from ...core.domain import AssetConfig, AssetKind, AssetLimits, Capability
from ...core.timeutil import DEFAULT_TZ
from ..contract import DeviceCategory, DevicePlugin, PluginManifest
from .adapter import AlfenAdapter


class AlfenPlugin(DevicePlugin):
    manifest = PluginManifest(
        id="alfen",
        name="Alfen Eve laadpaal",
        vendor="Alfen",
        version="1.0.0",
        description="Alfen Eve Single/Double via Modbus TCP; Active Load Balancing is vereist.",
        kinds=(AssetKind.EV_CHARGER,),
        categories=(DeviceCategory.EV_CHARGER,),
        models=[
            {"id": "alfen-eve-single", "name": "Alfen Eve Single", "model": "Eve Single"},
            {"id": "alfen-eve-double", "name": "Alfen Eve Double (poort 1/2)", "model": "Eve Double"},
        ],
        transports=[
            {"id": "tcpip", "label": "Modbus TCP", "default_port": 502},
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
        docs_url="https://github.com/evcc-io/evcc/blob/master/charger/alfen.go",
        option_schema={
            "host": {"type": "string", "required": True},
            "port": {"type": "integer", "default": 502},
            "unit_id": {"type": "integer", "default": 1, "description": "1 voor enkele poort, 2 voor tweede poort"},
        },
    )

    async def preview(self, options: dict[str, Any]) -> dict[str, Any]:
        from .transport import AlfenTcpTransport, AlfenTransportError

        transport = AlfenTcpTransport(
            str(options.get("host", "")),
            int(options.get("port", 502) or 502),
            int(options.get("unit_id", 1) or 1),
            timeout_s=4.0,
        )
        try:
            await transport.start()
            power = await transport.read(344, 2)
            currents = await transport.read(320, 6)
            voltages = await transport.read(306, 6)
            status = await transport.read(1201, 5)
            status_text = bytes(byte for value in status for byte in (value >> 8, value & 0xFF)).replace(b"\x00", b" ").decode("ascii", errors="ignore").strip()
            import struct

            def f32(regs: list[int]) -> float:
                return struct.unpack(">f", struct.pack(">HH", regs[0], regs[1]))[0]

            return {
                "ok": True,
                "model": "Alfen Eve",
                "values": {
                    "status": status_text,
                    "power_w": f32(power),
                    "current_l1_a": f32(currents[0:2]),
                    "current_l2_a": f32(currents[2:4]),
                    "current_l3_a": f32(currents[4:6]),
                    "voltage_l1_v": f32(voltages[0:2]),
                    "voltage_l2_v": f32(voltages[2:4]),
                    "voltage_l3_v": f32(voltages[4:6]),
                },
            }
        except (AlfenTransportError, OSError, ValueError) as exc:
            return {"ok": False, "message": str(exc)}
        finally:
            await transport.close()

    def build_adapter(self, adapter_config: Any, assets: list[AssetConfig], tz: ZoneInfo = DEFAULT_TZ) -> Adapter:
        return AlfenAdapter(adapter_config, assets, tz)

    def default_assets(self, device: Any) -> list[AssetConfig]:
        return [
            AssetConfig(
                id="ev_charger",
                name="Alfen laadpaal",
                kind=AssetKind.EV_CHARGER,
                adapter="alfen",
                capabilities=[
                    Capability.MEASURE_POWER,
                    Capability.MEASURE_ENERGY,
                    Capability.MEASURE_PHASES,
                    Capability.SET_CURRENT,
                    Capability.SET_ON_OFF,
                    Capability.SET_PHASE_MODE,
                ],
                limits=AssetLimits(phases=3, min_current_a=6.0, max_current_a=32.0, max_power_w=22080.0),
                brand="Alfen",
                model="Eve",
            )
        ]


PLUGIN = AlfenPlugin()
