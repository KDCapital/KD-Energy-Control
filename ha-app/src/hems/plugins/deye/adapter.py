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
    MeterReading,
)
from ...core.timeutil import DEFAULT_TZ, UTC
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
        default_interval = 1.0 if self.ct_as_grid_meter else 5.0
        self.interval_s = max(1.0 if self.ct_as_grid_meter else 2.0, self._option_float(opts, "interval_s", default_interval))
        self.timeout_s = max(2.0, self._option_float(opts, "timeout_s", 10.0))
        self.remote_test_wait_s = max(0.1, self._option_float(opts, "remote_test_wait_s", 65.0))
        default_stale = 3.0 if self.ct_as_grid_meter else 30.0
        self.stale_after_s = max(self.interval_s * 2, self._option_float(opts, "stale_after_s", default_stale))
        profile = profile_for(str(opts.get("profile", ""))) or profile_for("deye-sun-12k-sg05lp3-eu-sm2")
        if profile is None:
            raise ValueError("Geen Deye-modelprofiel gevonden")
        self.profile: DeyeProfile = profile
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
        self._remote_test: dict[str, Any] | None = None
        self._remote_test_task: asyncio.Task[None] | None = None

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
        if self._remote_test_task is not None:
            self._remote_test_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._remote_test_task
            self._remote_test_task = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        # Een test mag nooit Remote Mode actief achterlaten.
        with contextlib.suppress(Exception):
            async with self._io_lock:
                await self._transport.write_holding(1109, 0)
                await self._transport.write_holding(1100, 0)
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
        meter = self._grid_meter(now) if online and self.ct_as_grid_meter else None
        if meter is not None:
            for asset in self.grid_assets:
                states.append(AssetState(
                    asset_id=asset.id,
                    kind=AssetKind.GRID_METER,
                    ts=now,
                    online=True,
                    power_w=meter.net_power_w,
                    current_a=meter.max_current_a,
                    phases=3,
                    health=DeviceHealth.ONLINE,
                    detail=f"Deye CT {self.profile.model}",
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
        return AdapterSnapshot(states=states, meter=meter, warnings=warnings)

    def _grid_meter(self, now: datetime) -> MeterReading | None:
        total = self._values.get("grid_power")
        phase_powers = [
            self._values.get(f"grid_l{i}_power")
            for i in (1, 2, 3)
        ]
        available_phase_powers = [value for value in phase_powers if value is not None]
        if total is None and available_phase_powers:
            total = sum(available_phase_powers)
        if total is None:
            return None
        voltages = [
            self._values.get(f"grid_l{i}_voltage") or 230.0
            for i in (1, 2, 3)
        ]
        currents: list[float] = []
        for power, voltage in zip(phase_powers, voltages, strict=True):
            if power is None:
                currents.append(abs(total) / 3.0 / max(voltage, 1.0))
            else:
                currents.append(abs(power) / max(voltage, 1.0))
        return MeterReading(
            ts=now,
            power_import_w=max(0.0, total),
            power_export_w=max(0.0, -total),
            current_l1_a=currents[0],
            current_l2_a=currents[1],
            current_l3_a=currents[2],
            voltage_l1_v=voltages[0],
            voltage_l2_v=voltages[1],
            voltage_l3_v=voltages[2],
            phases=3,
            source="deye_ct",
            extra={"profile": self.profile.id, "values": dict(self._values)},
        )

    async def apply(self, command: ControlCommand) -> CommandResult:
        return self._result(
            command,
            ok=False,
            applied=False,
            message="Deye-profiel is read-only; schrijven is nog niet ingeschakeld",
        )


    async def read_register_block(self, address: int, count: int) -> list[int]:
        if not 0 <= address <= 65535 or not 1 <= count <= 125:
            raise ValueError("ongeldig registerbereik")
        async with self._io_lock:
            return await self._transport.read_holding(address, count)

    async def start_remote_mode_test(self) -> dict[str, Any]:
        """Schakel Remote Mode 60 s in met setpoint 0 en test de watchdog.

        Deze test schrijft géén batterijvermogen. Hij controleert alleen of de
        Remote-Mode-registers reageren en of de Deye na de watchdog terugvalt.
        """
        if self._remote_test_task is not None and not self._remote_test_task.done():
            return dict(self._remote_test or {"status": "running"})
        self._remote_test = {
            "status": "running",
            "started_at": datetime.now(UTC).isoformat(),
            "watchdog_s": 60,
            "setpoint": 0,
            "message": "Remote Mode test gestart",
        }
        try:
            async with self._io_lock:
                before = await self._transport.read_holding(1100, 1)
                if before and int(before[0]) != 0:
                    self._remote_test.update(
                        status="refused",
                        message="Remote Mode stond al aan; test afgebroken zonder wijzigingen",
                    )
                    return dict(self._remote_test)
                current = {}
                for address in (1101, 1104, 1105, 1109):
                    current[address] = int((await self._transport.read_holding(address, 1))[0])
                # Zelfde volgorde als de bewezen Remote-Mode-initialisatie.
                writes = {1100: 1, 1101: 60, 1104: 1, 1105: 2, 1109: 0}
                for address, value in writes.items():
                    if current.get(address) == value:
                        continue
                    await self._transport.write_holding(address, value)
                # Solarman kan na een write nog heel even de oude waarde
                # teruggeven. Lees daarom een paar keer opnieuw.
                readback: dict[str, int] = {}
                for _attempt in range(10):
                    await asyncio.sleep(0.5)
                    readback = {}
                    for address in (1100, 1101, 1104, 1105, 1109):
                        readback[str(address)] = int(
                            (await self._transport.read_holding(address, 1))[0]
                        )
                    if readback.get("1100") == 1:
                        break
                self._remote_test["registers"] = readback
                self._remote_test["message"] = (
                    "Remote Mode actief; wacht op watchdog"
                    if readback.get("1100") == 1
                    else "Remote Mode-writes uitgevoerd; readback nog niet zichtbaar"
                )
        except Exception as exc:
            self._remote_test.update(status="failed", message=f"Remote Mode test mislukt: {exc}")
            with contextlib.suppress(Exception):
                async with self._io_lock:
                    await self._transport.write_holding(1109, 0)
                    await self._transport.write_holding(1100, 0)
            return dict(self._remote_test)
        self._remote_test_task = asyncio.create_task(self._finish_remote_test(), name=f"deye-remote-test-{self.adapter_id}")
        return dict(self._remote_test)

    async def _finish_remote_test(self) -> None:
        await asyncio.sleep(self.remote_test_wait_s)
        try:
            async with self._io_lock:
                enabled = (await self._transport.read_holding(1100, 1))[0]
                watchdog_remaining = (await self._transport.read_holding(1101, 1))[0]
                setpoint = (await self._transport.read_holding(1109, 1))[0]
                watchdog_ok = int(enabled) == 0 and int(setpoint) == 0
                restored = int(enabled) == 0
                if not restored:
                    await self._transport.write_holding(1109, 0)
                    await self._transport.write_holding(1100, 0)
                    await asyncio.sleep(0.2)
                    enabled_after = (await self._transport.read_holding(1100, 1))[0]
                    restored = int(enabled_after) == 0
                if self._remote_test is None:
                    return
                self._remote_test.update(
                    status="passed" if watchdog_ok else ("failed" if not restored else "warning"),
                    watchdog_ok=watchdog_ok,
                    restored=restored,
                    final_registers={
                        "1100": int(enabled),
                        "1101": int(watchdog_remaining),
                        "1109": int(setpoint),
                    },
                    message=(
                        "Watchdog werkte: Remote Mode is automatisch uitgeschakeld"
                        if watchdog_ok
                        else ("Remote Mode is handmatig hersteld" if restored else "Remote Mode kon niet worden uitgeschakeld")
                    ),
                )
        except Exception as exc:
            if self._remote_test is not None:
                self._remote_test.update(status="failed", message=f"Watchdog-test mislukt: {exc}")

    def remote_mode_test_status(self) -> dict[str, Any]:
        return dict(self._remote_test or {"status": "idle"})

    def diagnostics(self) -> dict[str, Any]:
        data = super().diagnostics()
        data.update(
            {
                "plugin": "deye",
                "profile": self.profile.id,
                "model": self.profile.model,
                "transport": self.transport_name,
                "host": self.host,
                "port": self.port,
                "last_read_at": self._last_ok.isoformat() if self._last_ok else None,
                "read_only": True,
                "ct_as_grid_meter": self.ct_as_grid_meter,
                "decoded": dict(self._values),
                "points": [
                    {
                        "key": point.key,
                        "address": point.address,
                        "count": point.count,
                        "data_type": point.data_type,
                        "scale": point.scale,
                        "unit": point.unit,
                        "role": point.role,
                        "raw": self._raw_values.get(point.key, []),
                        "value": self._values.get(point.key),
                    }
                    for point in self.profile.points
                ],
            }
        )
        return data
