"""Deye hybride-omvormeradapter.

De adapter leest het modelprofiel en delegeert alle schrijfacties naar
:class:`DeyeBatteryController`. Er is geen Remote-Mode-pad meer.
"""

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
    CommandAction,
    CommandResult,
    ControlCommand,
    DeviceHealth,
    MeterReading,
)
from ...core.timeutil import DEFAULT_TZ, UTC, parse_datetime
from .controller import DeyeBatteryController
from .profiles import DeyeProfile, profile_for
from .transports import DeyeTransportError, ModbusTcpTransport, SolarmanV5Transport


class DeyeAdapter(Adapter):
    type = "deye"
    meter_priority = 100

    def __init__(self, adapter_config: Any, assets: list[Any], tz: ZoneInfo = DEFAULT_TZ) -> None:
        super().__init__(adapter_config.id, adapter_config, assets, tz)
        opts = self.options
        self.host = str(opts.get("host", "")).strip()
        self.transport_name = str(opts.get("transport", "solarman_v5")).strip()
        self.port = self._option_int(opts, "port", 8899 if self.transport_name == "solarman_v5" else 502)
        self.unit_id = self._option_int(opts, "unit_id", 1)
        self.serial = self._option_int(opts, "logger_serial", 0)
        self.ct_as_grid_meter = self._option_bool(opts, "ct_as_grid_meter", False)
        self.interval_s = max(1.0 if self.ct_as_grid_meter else 2.0, self._option_float(opts, "interval_s", 1.0 if self.ct_as_grid_meter else 5.0))
        self.timeout_s = max(2.0, self._option_float(opts, "timeout_s", 10.0))
        self.stale_after_s = max(self.interval_s * 2, self._option_float(opts, "stale_after_s", 3.0 if self.ct_as_grid_meter else 30.0))

        profile = profile_for(str(opts.get("profile", ""))) or profile_for("deye-sun-12k-sg05lp3-eu-sm2")
        if profile is None:
            raise ValueError("Geen Deye-modelprofiel gevonden")
        self.profile: DeyeProfile = profile
        self.rated_power_w = max(1, int(profile.rated_power_w or 12000))

        # Net- en loadlimieten blijven gescheiden van de providerzekering.
        self.inverter_grid_fuse_a = max(0.1, self._option_float(opts, "inverter_grid_fuse_a", self._option_float(opts, "grid_fuse_a", 16.0)))
        self.inverter_grid_limit_a = max(0.1, min(self.inverter_grid_fuse_a, self._option_float(opts, "inverter_grid_limit_a", self.inverter_grid_fuse_a)))
        self.inverter_load_fuse_a = max(0.1, self._option_float(opts, "inverter_load_fuse_a", self._option_float(opts, "load_fuse_a", 16.0)))
        self.inverter_load_limit_a = max(0.1, min(self.inverter_load_fuse_a, self._option_float(opts, "inverter_load_limit_a", self.inverter_load_fuse_a)))
        self.inverter_load_phases = max(1, min(3, self._option_int(opts, "inverter_load_phases", self._option_int(opts, "load_phases", 3))))

        self.pv_assets = [asset for asset in assets if asset.kind is AssetKind.PV_INVERTER]
        self.battery_assets = [asset for asset in assets if asset.kind is AssetKind.BATTERY]
        self.grid_assets = [asset for asset in assets if asset.kind is AssetKind.GRID_METER]

        self._transport = self._build_transport()
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._values: dict[str, float] = {}
        self._raw_values: dict[str, list[int]] = {}
        self._last_ok: datetime | None = None
        self._last_warnings: list[str] = []
        self._io_lock = asyncio.Lock()
        self._legacy_remote_checked = False

        self.controller = DeyeBatteryController(
            transport=self._transport,
            values=lambda: self._values,
            rated_power_w=self.rated_power_w,
            tz=tz,
            max_discharge_current_a=self._option_float(opts, "native_max_discharge_current_a", 100.0),
            grid_charge_current_a=self._option_float(opts, "native_grid_charge_current_a", 60.0),
            tou_floor_soc=self._option_float(opts, "native_tou_floor_soc", 10.0),
            tou_power_scale=self._option_int(opts, "tou_power_scale", 1),
            enabled=self._option_bool(opts, "native_control_enabled", False),
            profile_id=self.profile.id,
            profile_read_only=self.profile.read_only,
            adapter_id=self.adapter_id,
            lock=self._io_lock,
        )

    def _build_transport(self) -> Any:
        if self.transport_name == "modbus_tcp":
            return ModbusTcpTransport(self.host, self.port, self.unit_id, min(self.timeout_s, 5.0))
        return SolarmanV5Transport(self.host, self.port, self.serial, self.unit_id, self.timeout_s)

    @property
    def supports_native_battery_mode(self) -> bool:
        return self.controller.supports_native_battery_mode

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
        await self.controller.cancel_tests()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        with contextlib.suppress(Exception):
            if self.controller._snapshot is not None:
                await self.controller.restore()
        await self._transport.close()
        self._set_health(DeviceHealth.OFFLINE, "gestopt")

    async def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                values: dict[str, float] = {}
                raw_values: dict[str, list[int]] = {}
                async with self._io_lock:
                    for point in self.profile.points:
                        registers = await self._transport.read_holding(point.address, point.count)
                        raw_values[point.key] = list(registers)
                        values[point.key] = self.profile.decode(point.key, registers)
                for index in (1, 2, 3):
                    power = values.get(f"load_l{index}_power")
                    voltage = values.get(f"load_l{index}_voltage")
                    if power is not None and voltage and voltage > 1:
                        values[f"load_l{index}_current"] = abs(power) / voltage
                self._values = values
                self._raw_values = raw_values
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
            return self._states(now, online=False, warnings=["nog geen Deye-meting" if self._last_ok is None else "Deye-meting is verouderd"])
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
            states.append(AssetState(asset_id=asset.id, kind=AssetKind.PV_INVERTER, ts=now, online=online, power_w=pv_power if online else 0.0, health=DeviceHealth.ONLINE if online else DeviceHealth.OFFLINE, detail=f"Deye {self.profile.model}", extra={"values": dict(self._values), "profile": self.profile.id}))
        meter = self._grid_meter(now) if online and self.ct_as_grid_meter else None
        if meter is not None:
            for asset in self.grid_assets:
                states.append(AssetState(asset_id=asset.id, kind=AssetKind.GRID_METER, ts=now, online=True, power_w=meter.net_power_w, current_a=meter.max_current_a, phases=3, health=DeviceHealth.ONLINE, detail=f"Deye CT {self.profile.model}", extra={"values": dict(self._values), "profile": self.profile.id}))
        for asset in self.battery_assets:
            states.append(AssetState(asset_id=asset.id, kind=AssetKind.BATTERY, ts=now, online=online, power_w=battery_power if online else 0.0, soc_pct=soc if online else None, temperature_c=temperature if online else None, current_a=current if online else None, health=DeviceHealth.ONLINE if online else DeviceHealth.OFFLINE, detail=f"Deye {self.profile.model}", extra={"voltage_v": voltage, "values": dict(self._values), "profile": self.profile.id, "read_only": not self.controller.enabled}))
        return AdapterSnapshot(states=states, meter=meter, warnings=warnings)

    def _grid_meter(self, now: datetime) -> MeterReading | None:
        total = self._values.get("grid_power")
        phase_powers = [self._values.get(f"grid_l{i}_power") for i in (1, 2, 3)]
        available = [value for value in phase_powers if value is not None]
        if total is None and available:
            total = sum(available)
        if total is None:
            return None
        voltages = [self._values.get(f"grid_l{i}_voltage") or 230.0 for i in (1, 2, 3)]
        currents = [abs(power) / max(voltage, 1.0) if power is not None else abs(total) / 3.0 / max(voltage, 1.0) for power, voltage in zip(phase_powers, voltages, strict=True)]
        return MeterReading(ts=now, power_import_w=max(0.0, total), power_export_w=max(0.0, -total), current_l1_a=currents[0], current_l2_a=currents[1], current_l3_a=currents[2], voltage_l1_v=voltages[0], voltage_l2_v=voltages[1], voltage_l3_v=voltages[2], phases=3, source="deye_ct", extra={"profile": self.profile.id, "values": dict(self._values)})

    async def _release_legacy_remote_once(self) -> None:
        if self._legacy_remote_checked or not self.controller.enabled:
            return
        self._legacy_remote_checked = True
        with contextlib.suppress(Exception):
            await self.controller.release_legacy_remote()

    async def apply(self, command: ControlCommand) -> CommandResult:
        if command.action is CommandAction.SET_BATTERY_MODE:
            await self._release_legacy_remote_once()
            mode = {1: "normal", 2: "hold_discharge", 3: "charge", 4: "tou_discharge"}.get(int(command.value or 0))
            if mode is None:
                return self._result(command, ok=False, applied=False, message="Ongeldige Deye-batterijmodus")
            if mode == "tou_discharge":
                payload = command.payload or {}
                result = await self.controller.set_tou_discharge(
                    parse_datetime(str(payload.get("start", ""))),
                    parse_datetime(str(payload.get("end", ""))),
                    float(payload.get("power_w", 0.0)),
                    float(payload.get("floor_soc", self.controller.tou_floor_soc)),
                )
            else:
                result = await self.controller.set_mode(mode, target_soc=(command.payload or {}).get("target_soc"), charge_power_w=(command.payload or {}).get("charge_power_w"))
            return self._result(command, ok=bool(result.get("ok")), applied=bool(result.get("ok")), message=str(result.get("message", mode)))
        if command.action is CommandAction.SET_POWER and abs(float(command.value or 0.0)) < 1e-9 and self.controller.enabled:
            result = await self.controller.set_mode("normal")
            return self._result(command, ok=bool(result.get("ok")), applied=bool(result.get("ok")), message="Deye normal")
        return self._result(command, ok=False, applied=False, message="Deye-profiel is read-only; gebruik SET_BATTERY_MODE")

    async def set_native_mode(self, mode: str, *, target_soc: float | None = None, charge_power_w: float | None = None) -> dict[str, Any]:
        await self._release_legacy_remote_once()
        return await self.controller.set_mode(mode, target_soc=target_soc, charge_power_w=charge_power_w)

    async def set_tou_discharge(self, start: datetime, end: datetime, power_w: float, floor_soc: float | None = None) -> dict[str, Any]:
        await self._release_legacy_remote_once()
        return await self.controller.set_tou_discharge(start, end, power_w, floor_soc)

    async def restore_native(self) -> dict[str, Any]:
        return await self.controller.restore()

    async def native_status(self) -> dict[str, Any]:
        return await self.controller.status()

    async def start_mode_test(self, mode: str, **kwargs: Any) -> dict[str, Any]:
        await self._release_legacy_remote_once()
        return await self.controller.start_mode_test(mode, **kwargs)

    async def read_register_block(self, address: int, count: int) -> list[int]:
        if not 0 <= address <= 65535 or not 1 <= count <= 125:
            raise ValueError("ongeldig registerbereik")
        async with self._io_lock:
            return await self._transport.read_holding(address, count)

    def diagnostics(self) -> dict[str, Any]:
        data = super().diagnostics()
        native = {
            "enabled": self.controller.enabled,
            "mode": self.controller.mode,
            "test_progress": self.controller._test_progress,
            "test_result": self.controller._test_result,
        }
        data.update({
            "plugin": "deye",
            "profile": self.profile.id,
            "model": self.profile.model,
            "transport": self.transport_name,
            "host": self.host,
            "port": self.port,
            "last_read_at": self._last_ok.isoformat() if self._last_ok else None,
            "read_only": not self.controller.enabled,
            "native_control": native,
            "inverter_limits": {
                "grid_fuse_a": self.inverter_grid_fuse_a,
                "grid_limit_a": self.inverter_grid_limit_a,
                "load_fuse_a": self.inverter_load_fuse_a,
                "load_limit_a": self.inverter_load_limit_a,
                "load_phases": self.inverter_load_phases,
            },
            "decoded": dict(self._values),
            "points": [
                {"key": point.key, "address": point.address, "count": point.count, "data_type": point.data_type, "scale": point.scale, "unit": point.unit, "role": point.role, "raw": self._raw_values.get(point.key, []), "value": self._values.get(point.key)}
                for point in self.profile.points
            ],
        })
        return data
