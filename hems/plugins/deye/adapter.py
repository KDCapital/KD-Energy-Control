"""Read-only Deye hybride-omvormeradapter op basis van een modelprofiel."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter, AdapterSnapshot
from ...core.domain import (
    AssetKind,
    AssetState,
    CommandResult,
    ControlCommand,
    DeviceHealth,
)
from ...core.timeutil import DEFAULT_TZ, UTC
from .profiles import DeyeProfile, profile_for
from .transports import DeyeTransportError, ModbusTcpTransport, SolarmanV5Transport


class DeyeAdapter(Adapter):
    type = "deye"

    def __init__(self, adapter_config: Any, assets: list[Any], tz: ZoneInfo = DEFAULT_TZ) -> None:
        super().__init__(adapter_config.id, adapter_config, assets, tz)
        opts = self.options
        self.host = str(opts.get("host", "")).strip()
        self.transport_name = str(opts.get("transport", "solarman_v5")).strip()
        self.port = self._option_int(opts, "port", 8899 if self.transport_name == "solarman_v5" else 502)
        self.unit_id = self._option_int(opts, "unit_id", 1)
        self.serial = self._option_int(opts, "logger_serial", 0)
        self.interval_s = max(2.0, self._option_float(opts, "interval_s", 5.0))
        self.timeout_s = max(2.0, self._option_float(opts, "timeout_s", 10.0))
        self.stale_after_s = max(self.interval_s * 3, self._option_float(opts, "stale_after_s", 30.0))
        profile = profile_for(str(opts.get("profile", ""))) or profile_for("deye-sun-12k-sg05lp3-eu-sm2")
        if profile is None:
            raise ValueError("Geen Deye-modelprofiel gevonden")
        self.profile: DeyeProfile = profile
        self.pv_assets = [asset for asset in assets if asset.kind is AssetKind.PV_INVERTER]
        self.battery_assets = [asset for asset in assets if asset.kind is AssetKind.BATTERY]
        self._transport = self._build_transport()
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._values: dict[str, float] = {}
        self._last_ok: datetime | None = None
        self._last_warnings: list[str] = []

    def _build_transport(self) -> Any:
        if self.transport_name == "modbus_tcp":
            return ModbusTcpTransport(self.host, self.port, self.unit_id, min(self.timeout_s, 5.0))
        return SolarmanV5Transport(self.host, self.port, self.serial, self.unit_id, self.timeout_s)

    async def start(self) -> None:
        if not self.host:
            self._set_health(DeviceHealth.OFFLINE, "Deye-host ontbreekt")
            self._warning("Deye: host ontbreekt")
            return
        try:
            await self._transport.start()
        except (DeyeTransportError, OSError) as exc:
            self._set_health(DeviceHealth.OFFLINE, str(exc))
            self._warning(f"Deye: {exc}")
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._poll_loop(), name=f"deye-{self.adapter_id}")
        self._set_health(DeviceHealth.UNKNOWN, "wacht op eerste meting")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        await self._transport.close()
        self._set_health(DeviceHealth.OFFLINE, "gestopt")

    async def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                values: dict[str, float] = {}
                for point in self.profile.points:
                    registers = await self._transport.read_holding(point.address, point.count)
                    values[point.key] = self.profile.decode(point.key, registers)
                self._values = values
                self._last_ok = datetime.now(UTC)
                self._last_warnings = []
                self._set_health(DeviceHealth.ONLINE, f"Deye {self.profile.model} online")
            except (DeyeTransportError, ValueError, KeyError) as exc:
                self._last_warnings = [f"Deye: {exc}"]
                self._set_health(DeviceHealth.OFFLINE, str(exc))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_s)

    async def read(self) -> AdapterSnapshot:
        now = datetime.now(UTC)
        if self._last_ok is None or (now - self._last_ok).total_seconds() > self.stale_after_s:
            warning = "nog geen Deye-meting" if self._last_ok is None else "Deye-meting is verouderd"
            return self._states(now, online=False, warnings=[warning])
        return self._states(now, online=True, warnings=self._last_warnings)

    def _states(self, now: datetime, *, online: bool, warnings: list[str]) -> AdapterSnapshot:
        pv_power = self._values.get("pv1_power", 0.0) + self._values.get("pv2_power", 0.0)
        battery_power = self._values.get("battery_power", 0.0)
        soc = self._values.get("battery_soc")
        voltage = self._values.get("battery_voltage")
        current = self._values.get("battery_current")
        temperature = self._values.get("inverter_temperature")
        states: list[AssetState] = []
        for asset in self.pv_assets:
            states.append(AssetState(
                asset_id=asset.id,
                kind=AssetKind.PV_INVERTER,
                ts=now,
                online=online,
                power_w=pv_power if online else 0.0,
                health=DeviceHealth.ONLINE if online else DeviceHealth.OFFLINE,
                detail=f"Deye {self.profile.model}",
                extra={"values": dict(self._values), "profile": self.profile.id},
            ))
        for asset in self.battery_assets:
            states.append(AssetState(
                asset_id=asset.id,
                kind=AssetKind.BATTERY,
                ts=now,
                online=online,
                power_w=battery_power if online else 0.0,
                soc_pct=soc if online else None,
                temperature_c=temperature if online else None,
                current_a=current if online else None,
                health=DeviceHealth.ONLINE if online else DeviceHealth.OFFLINE,
                detail=f"Deye {self.profile.model}",
                extra={
                    "voltage_v": voltage,
                    "values": dict(self._values),
                    "profile": self.profile.id,
                    "read_only": self.profile.read_only,
                },
            ))
        return AdapterSnapshot(states=states, warnings=warnings)

    async def apply(self, command: ControlCommand) -> CommandResult:
        return self._result(
            command,
            ok=False,
            applied=False,
            message="Deye-profiel is read-only; schrijven is nog niet ingeschakeld",
        )
