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
        self.rated_power_w = max(1, int(profile.rated_power_w or 12000))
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
        self._remote_heartbeat_task: asyncio.Task[None] | None = None
        self._remote_heartbeat_count = 0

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
        if self._remote_heartbeat_task is not None:
            self._remote_heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._remote_heartbeat_task
            self._remote_heartbeat_task = None
        if self._remote_test_task is not None:
            self._remote_test_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._remote_test_task
            self._remote_test_task = None
        if self._remote_test and self._remote_test.get("test") == "direct_charge":
            with contextlib.suppress(Exception):
                await self._restore_direct_charge_settings(self._remote_test)
        if self._remote_test and self._remote_test.get("test") == "grid_side":
            with contextlib.suppress(Exception):
                await self._restore_grid_side_settings(self._remote_test)
        if self._remote_test and self._remote_test.get("test") == "fallback":
            with contextlib.suppress(Exception):
                await self._restore_fallback_settings(self._remote_test)
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        # Een test mag nooit Remote Mode actief achterlaten.
        await self._disable_remote()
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

    async def stop_remote_mode(self) -> dict[str, Any]:
        direct_state = None
        grid_state = None
        fallback_state = None
        if self._remote_test is not None:
            if self._remote_test.get("test") == "direct_charge":
                direct_state = self._remote_test
            elif self._remote_test.get("test") == "grid_side":
                grid_state = self._remote_test
            elif self._remote_test.get("test") == "fallback":
                fallback_state = self._remote_test
        if (direct_state is not None or grid_state is not None or fallback_state is not None) and self._remote_test_task is not None:
            self._remote_test_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._remote_test_task
            self._remote_test_task = None
            if direct_state is not None:
                await self._restore_direct_charge_settings(direct_state)
            if grid_state is not None:
                await self._restore_grid_side_settings(grid_state)
            if fallback_state is not None:
                await self._restore_fallback_settings(fallback_state)
        result = await self._disable_remote()
        if self._remote_test is not None and self._remote_test.get("status") == "running":
            self._remote_test.update(
                status="stopped",
                message="Test handmatig gestopt; laadopdracht en Remote Mode uitgeschakeld",
            )
        return result

    def remote_mode_test_status(self) -> dict[str, Any]:
        return dict(self._remote_test or {"status": "idle"})

    async def _read_remote_register(self, address: int) -> int:
        return int((await self._transport.read_holding(address, 1))[0])

    async def _enable_remote_for_test(
        self,
        state: dict[str, Any],
        *,
        setpoint: int = 0,
        watchdog_s: int = 60,
        battery_mode: int = 2,
        target_soc: int | None = None,
        battery_current: int | None = None,
        grid_charge: bool = False,
        control_side: int = 1,
    ) -> bool:
        try:
            async with self._io_lock:
                if await self._read_remote_register(1100) != 0:
                    state.update(
                        status="refused",
                        message="Remote Mode stond al aan; test afgebroken zonder wijzigingen",
                    )
                    return False
                addresses = {1101, 1104, 1105, 1109}
                if target_soc is not None:
                    addresses.add(1110)
                if battery_current is not None:
                    addresses.add(1108)
                if grid_charge:
                    addresses.add(130)
                current = {
                    address: await self._read_remote_register(address)
                    for address in addresses
                }
                writes = {1100: 1, 1101: watchdog_s, 1104: control_side, 1105: battery_mode, 1109: setpoint}
                if target_soc is not None:
                    writes[1110] = target_soc
                if battery_current is not None:
                    writes[1108] = battery_current
                if grid_charge:
                    writes[130] = 1
                performed: list[dict[str, int]] = []
                # Mode 5 (Power+SOC) vereist een expliciete target-SOC-write,
                # ook als de waarde al gelijk is.
                force_writes = {1110} if target_soc is not None and battery_mode == 5 else set()
                for address, value in writes.items():
                    if current.get(address) == value and address not in force_writes:
                        continue
                    await self._transport.write_holding(address, value)
                    await asyncio.sleep(0.05)
                    performed.append({"address": address, "value": value})
                state["writes"] = performed
                readback: dict[str, int] = {}
                for _attempt in range(10):
                    await asyncio.sleep(0.5)
                    readback = {
                        str(address): await self._read_remote_register(address)
                        for address in (1100, 1101, 1104, 1105, 1108, 1109, 1110)
                    }
                    if readback.get("1100") == 1:
                        break
                state["registers"] = readback
            if readback.get("1100") != 1:
                state.update(status="failed", message="Remote Mode werd niet actief na de writes")
                await self._disable_remote()
                return False
            self._remote_heartbeat_count = 0
            self._remote_heartbeat_task = asyncio.create_task(
                self._remote_heartbeat_loop(state),
                name=f"deye-remote-heartbeat-{self.adapter_id}",
            )
            return True
        except Exception as exc:
            state.update(status="failed", message=f"Remote Mode starten mislukt: {exc}")
            await self._disable_remote()
            return False

    async def _disable_remote(self) -> dict[str, Any]:
        errors: list[str] = []
        for _attempt in range(5):
            try:
                async with self._io_lock:
                    # Remote Mode eerst uitzetten. Daarna pas de charge-
                    # enables wissen; anders kan de inverter ze opnieuw
                    # actief maken tijdens mode 5.
                    await self._transport.write_holding(1109, 0)
                    await asyncio.sleep(0.2)
                    await self._transport.write_holding(1100, 0)
                    await asyncio.sleep(0.3)
                    await self._transport.write_holding(1110, 0)
                    await self._transport.write_holding(172, 0)
                    await self._transport.write_holding(130, 0)
                    await self._transport.write_holding(1108, 0)
                    await self._transport.write_holding(1105, 2)
                    await self._transport.write_holding(1111, 0)
                    await self._transport.write_holding(1104, 0)
                    await asyncio.sleep(0.2)
                    await self._transport.write_holding(1101, 65535)
                    await asyncio.sleep(0.3)
                    enabled = await self._read_remote_register(1100)
                    if enabled == 0:
                        return {"ok": True, "enabled": 0, "watchdog": 65535}
                    errors.append(f"1100 bleef {enabled}")
            except Exception as exc:
                errors.append(str(exc))
            await asyncio.sleep(0.5)
        return {"ok": False, "enabled": 1, "errors": errors}

    async def _remote_heartbeat_loop(self, state: dict[str, Any]) -> None:
        while state.get("status") == "running":
            await asyncio.sleep(10.0)
            if state.get("status") != "running":
                return
            try:
                async with self._io_lock:
                    await self._transport.write_holding(1101, 60)
                self._remote_heartbeat_count += 1
                state["heartbeats"] = self._remote_heartbeat_count
                state["last_heartbeat"] = datetime.now(UTC).isoformat()
            except Exception as exc:
                state.update(status="failed", message=f"Remote Mode-heartbeat mislukt: {exc}")
                return

    async def _read_battery_power(self) -> float | None:
        try:
            async with self._io_lock:
                registers = await self._transport.read_holding(590, 1)
            return self.profile.decode("battery_power", registers)
        except Exception:
            return None

    async def start_remote_heartbeat_test(self, duration_s: float = 120.0) -> dict[str, Any]:
        if self._remote_test_task is not None and not self._remote_test_task.done():
            return dict(self._remote_test or {"status": "running"})
        self._remote_test = {
            "status": "running",
            "test": "heartbeat",
            "started_at": datetime.now(UTC).isoformat(),
            "watchdog_s": 60,
            "duration_s": duration_s,
            "setpoint": 0,
            "heartbeats": 0,
            "message": "Heartbeat-test gestart; setpoint blijft 0",
        }
        state = self._remote_test
        if not await self._enable_remote_for_test(state):
            return dict(state)
        self._remote_test_task = asyncio.create_task(
            self._finish_remote_heartbeat_test(state, duration_s),
            name=f"deye-remote-heartbeat-test-{self.adapter_id}",
        )
        return dict(state)

    async def _finish_remote_heartbeat_test(self, state: dict[str, Any], duration_s: float) -> None:
        await asyncio.sleep(max(1.0, duration_s))
        if self._remote_heartbeat_task is not None:
            self._remote_heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._remote_heartbeat_task
            self._remote_heartbeat_task = None
        try:
            async with self._io_lock:
                enabled_before = await self._read_remote_register(1100)
                watchdog = await self._read_remote_register(1101)
                setpoint = await self._read_remote_register(1109)
            disable = await self._disable_remote()
            passed = int(enabled_before) == 1 and int(setpoint) == 0 and bool(disable.get("ok"))
            state.update(
                status="passed" if passed else "failed",
                final_registers={
                    "1100_before_disable": enabled_before,
                    "1100_after_disable": disable.get("enabled"),
                    "1101": watchdog,
                    "1109": setpoint,
                },
                watchdog_ok=passed,
                remote_disabled=bool(disable.get("ok")),
                disable_errors=disable.get("errors", []),
                message=(
                    "Heartbeat hield Remote Mode in leven; Remote Mode is uitgeschakeld"
                    if passed
                    else "Heartbeat-test uitgevoerd, maar Remote Mode kon niet betrouwbaar worden uitgeschakeld"
                ),
            )
        except Exception as exc:
            state.update(status="failed", message=f"Heartbeat-test mislukt: {exc}")
            await self._disable_remote()

    async def start_remote_setpoint_test(
        self,
        power_w: float,
        duration_s: float = 10.0,
    ) -> dict[str, Any]:
        if self._remote_test_task is not None and not self._remote_test_task.done():
            return dict(self._remote_test or {"status": "running"})
        if abs(power_w) > 300.0 or abs(power_w) < 1.0:
            return {"status": "refused", "message": "Alleen een test tussen 1 en 300 W is toegestaan"}
        duration_s = min(15.0, max(5.0, float(duration_s)))
        soc = self._values.get("battery_soc")
        if soc is not None and float(soc) < 25.0:
            return {"status": "refused", "message": "Batterij-SOC te laag voor setpointtest"}
        setpoint_register = round(-float(power_w) * 1000.0 / self.rated_power_w)
        setpoint_register = max(-1200, min(1200, setpoint_register))
        before_power = await self._read_battery_power()
        self._remote_test = {
            "status": "running",
            "test": "setpoint",
            "started_at": datetime.now(UTC).isoformat(),
            "watchdog_s": 60,
            "duration_s": duration_s,
            "power_w": float(power_w),
            "setpoint_register": setpoint_register,
            "battery_power_before_w": before_power,
            "soc_before": soc,
            "heartbeats": 0,
            "message": "Setpointtest gestart",
        }
        state = self._remote_test
        if not await self._enable_remote_for_test(state, setpoint=setpoint_register):
            return dict(state)
        self._remote_test_task = asyncio.create_task(
            self._finish_remote_setpoint_test(state, power_w, duration_s),
            name=f"deye-remote-setpoint-test-{self.adapter_id}",
        )
        return dict(state)

    async def start_remote_charge_test(
        self,
        power_w: float = 300.0,
        duration_s: float = 10.0,
    ) -> dict[str, Any]:
        if self._remote_test_task is not None and not self._remote_test_task.done():
            return dict(self._remote_test or {"status": "running"})
        if power_w <= 0 or power_w > 300.0:
            return {"status": "refused", "message": "Laadtest staat alleen 1-300 W toe"}
        duration_s = min(15.0, max(5.0, float(duration_s)))
        soc = self._values.get("battery_soc")
        if soc is not None and float(soc) < 25.0:
            return {"status": "refused", "message": "Batterij-SOC te laag voor laadtest"}
        if soc is not None and float(soc) > 98.0:
            return {"status": "refused", "message": "Batterij is te vol voor een laadtest"}
        original_1105 = 2
        original_1110 = 0
        try:
            async with self._io_lock:
                original_1105 = await self._read_remote_register(1105)
                original_1110 = await self._read_remote_register(1110)
        except Exception:
            pass
        setpoint_register = round(-float(power_w) * 1000.0 / self.rated_power_w)
        setpoint_register = max(-1200, min(-1, setpoint_register))
        self._remote_test = {
            "status": "running",
            "test": "charge_mode5",
            "started_at": datetime.now(UTC).isoformat(),
            "watchdog_s": 60,
            "duration_s": duration_s,
            "power_w": float(power_w),
            "setpoint_register": setpoint_register,
            "battery_mode": 5,
            "target_soc": 1000,
            "original_1105": original_1105,
            "original_1110": original_1110,
            "soc_before": soc,
            "heartbeats": 0,
            "message": "Laadtest mode 5 gestart",
        }
        state = self._remote_test
        ok = await self._enable_remote_for_test(
            state,
            setpoint=setpoint_register,
            battery_mode=5,
            target_soc=1000,
        )
        if not ok:
            await self._restore_charge_settings(original_1105, original_1110)
            return dict(state)
        self._remote_test_task = asyncio.create_task(
            self._finish_remote_charge_test(state, power_w, duration_s),
            name=f"deye-remote-charge-test-{self.adapter_id}",
        )
        return dict(state)

    async def _restore_charge_settings(self, battery_mode: int, target_soc: int) -> None:
        with contextlib.suppress(Exception):
            async with self._io_lock:
                await self._transport.write_holding(1110, int(target_soc))
                await self._transport.write_holding(1105, int(battery_mode))

    async def start_remote_current_charge_test(
        self,
        current_a: float = 5.7,
        duration_s: float = 10.0,
    ) -> dict[str, Any]:
        if self._remote_test_task is not None and not self._remote_test_task.done():
            return dict(self._remote_test or {"status": "running"})
        if current_a <= 0 or current_a > 10.0:
            return {"status": "refused", "message": "Laadstroomtest staat alleen 0.1-10 A toe"}
        duration_s = min(15.0, max(5.0, float(duration_s)))
        soc = self._values.get("battery_soc")
        if soc is not None and float(soc) < 25.0:
            return {"status": "refused", "message": "Batterij-SOC te laag voor laadstroomtest"}
        if soc is not None and float(soc) > 98.0:
            return {"status": "refused", "message": "Batterij is te vol voor een laadstroomtest"}
        original_1105 = 2
        original_1108 = 0
        original_1110 = 0
        original_130 = 0
        try:
            async with self._io_lock:
                original_1105 = await self._read_remote_register(1105)
                original_1108 = await self._read_remote_register(1108)
                original_1110 = await self._read_remote_register(1110)
                original_130 = await self._read_remote_register(130)
        except Exception:
            pass
        current_register = max(1, min(100, round(float(current_a) * 10)))
        self._remote_test = {
            "status": "running",
            "test": "current_charge",
            "started_at": datetime.now(UTC).isoformat(),
            "watchdog_s": 60,
            "duration_s": duration_s,
            "current_a": current_register / 10.0,
            "battery_mode": 1,
            "current_register": current_register,
            "target_soc": 1000,
            "original_1105": original_1105,
            "original_1108": original_1108,
            "original_1110": original_1110,
            "original_130": original_130,
            "soc_before": soc,
            "heartbeats": 0,
            "message": "Laadstroomtest gestart",
        }
        state = self._remote_test
        ok = await self._enable_remote_for_test(
            state,
            setpoint=0,
            battery_mode=1,
            target_soc=1000,
            battery_current=current_register,
            grid_charge=True,
        )
        if not ok:
            await self._restore_current_charge_settings(
                original_1105, original_1108, original_1110, original_130
            )
            return dict(state)
        self._remote_test_task = asyncio.create_task(
            self._finish_remote_current_charge_test(state, duration_s),
            name=f"deye-remote-current-charge-test-{self.adapter_id}",
        )
        return dict(state)

    async def _restore_current_charge_settings(
        self,
        battery_mode: int,
        current: int,
        target_soc: int,
        grid_charge: int = 0,
    ) -> None:
        with contextlib.suppress(Exception):
            async with self._io_lock:
                await self._transport.write_holding(130, int(grid_charge))
                await self._transport.write_holding(1108, int(current))
                await self._transport.write_holding(1110, int(target_soc))
                await self._transport.write_holding(1105, int(battery_mode))

    async def start_remote_soc_charge_test(
        self,
        target_soc_pct: float | None = None,
        duration_s: float = 10.0,
        current_limit_a: float = 5.7,
    ) -> dict[str, Any]:
        if self._remote_test_task is not None and not self._remote_test_task.done():
            return dict(self._remote_test or {"status": "running"})
        duration_s = min(15.0, max(5.0, float(duration_s)))
        soc = self._values.get("battery_soc")
        if soc is not None and float(soc) < 25.0:
            return {"status": "refused", "message": "Batterij-SOC te laag voor SOC-laadtest"}
        if target_soc_pct is None:
            target_soc_pct = min(100.0, float(soc if soc is not None else 50.0) + 2.0)
        target_soc_pct = max(25.0, min(100.0, float(target_soc_pct)))
        if soc is not None and target_soc_pct <= float(soc):
            return {"status": "refused", "message": "Doel-SOC moet boven de huidige SOC liggen"}
        current_limit_a = max(0.1, min(10.0, float(current_limit_a)))
        current_register = max(1, min(100, round(current_limit_a * 10)))
        original_1105 = 2
        original_1108 = 0
        original_1110 = 0
        original_130 = 0
        try:
            async with self._io_lock:
                original_1105 = await self._read_remote_register(1105)
                original_1108 = await self._read_remote_register(1108)
                original_1110 = await self._read_remote_register(1110)
                original_130 = await self._read_remote_register(130)
        except Exception:
            pass
        self._remote_test = {
            "status": "running",
            "test": "soc_charge",
            "started_at": datetime.now(UTC).isoformat(),
            "watchdog_s": 60,
            "duration_s": duration_s,
            "battery_mode": 3,
            "target_soc_pct": target_soc_pct,
            "target_soc_register": round(target_soc_pct * 10),
            "current_limit_a": current_register / 10.0,
            "current_register": current_register,
            "original_1105": original_1105,
            "original_1108": original_1108,
            "original_1110": original_1110,
            "original_130": original_130,
            "soc_before": soc,
            "heartbeats": 0,
            "message": "SOC-laadtest gestart",
        }
        state = self._remote_test
        ok = await self._enable_remote_for_test(
            state,
            setpoint=0,
            battery_mode=3,
            target_soc=round(target_soc_pct * 10),
            battery_current=current_register,
            grid_charge=True,
        )
        if not ok:
            await self._restore_soc_charge_settings(
                original_1105, original_1110, original_130, original_1108
            )
            return dict(state)
        self._remote_test_task = asyncio.create_task(
            self._finish_remote_soc_charge_test(state, duration_s),
            name=f"deye-remote-soc-charge-test-{self.adapter_id}",
        )
        return dict(state)

    async def _restore_soc_charge_settings(
        self,
        battery_mode: int,
        target_soc: int,
        grid_charge: int = 0,
        current: int = 0,
    ) -> None:
        with contextlib.suppress(Exception):
            async with self._io_lock:
                await self._transport.write_holding(130, int(grid_charge))
                await self._transport.write_holding(1108, int(current))
                await self._transport.write_holding(1110, int(target_soc))
                await self._transport.write_holding(1105, int(battery_mode))

    async def start_remote_grid_side_test(
        self,
        grid_power_w: float = -1500.0,
        duration_s: float = 10.0,
    ) -> dict[str, Any]:
        if self._remote_test_task is not None and not self._remote_test_task.done():
            return dict(self._remote_test or {"status": "running"})
        if grid_power_w < -3000.0 or grid_power_w > 3000.0:
            return {"status": "refused", "message": "Grid-side-test staat -3000 tot 3000 W toe"}
        duration_s = min(15.0, max(5.0, float(duration_s)))
        soc = self._values.get("battery_soc")
        if soc is not None and float(soc) < 25.0:
            return {"status": "refused", "message": "Batterij-SOC te laag voor grid-side-test"}
        target_soc_pct = min(100.0, float(soc if soc is not None else 50.0) + 2.0)
        setpoint = round(float(grid_power_w) * 1000.0 / self.rated_power_w)
        setpoint = max(-1200, min(1200, setpoint))
        addresses = (1106, 1110, 1111, 1115, 166, 130, 172)
        originals: dict[int, int] = {}
        try:
            async with self._io_lock:
                if await self._read_remote_register(1100) != 0:
                    return {"status": "refused", "message": "Remote Mode staat aan; zet die eerst uit"}
                for address in addresses:
                    originals[address] = await self._read_remote_register(address)
        except Exception as exc:
            return {"status": "failed", "message": f"Grid-side-test starten mislukt: {exc}"}
        self._remote_test = {
            "status": "running",
            "test": "grid_side",
            "started_at": datetime.now(UTC).isoformat(),
            "watchdog_s": 60,
            "duration_s": duration_s,
            "grid_power_w": float(grid_power_w),
            "setpoint_register": setpoint,
            "target_soc_pct": target_soc_pct,
            "target_soc_register": round(target_soc_pct * 10),
            "originals": {str(key): value for key, value in originals.items()},
            "soc_before": soc,
            "heartbeats": 0,
            "message": "Grid-side-test gestart",
        }
        state = self._remote_test
        ok = await self._enable_remote_for_test(
            state,
            setpoint=0,
            battery_mode=2,
            control_side=2,
        )
        if not ok:
            await self._restore_grid_side_settings(state)
            return dict(state)
        try:
            async with self._io_lock:
                writes = {
                    1106: 0,
                    1111: setpoint,
                    1115: 999,
                    1110: round(target_soc_pct * 10),
                    166: round(target_soc_pct * 10),
                    130: 1,
                    172: 3,
                }
                performed: list[dict[str, int]] = []
                for address, value in writes.items():
                    if originals.get(address) == value:
                        continue
                    await self._transport.write_holding(address, value)
                    await asyncio.sleep(0.05)
                    performed.append({"address": address, "value": value})
                state["writes"] = performed
        except Exception as exc:
            state.update(status="failed", message=f"Grid-side-test writes mislukt: {exc}")
            await self._disable_remote()
            await self._restore_grid_side_settings(state)
            return dict(state)
        self._remote_test_task = asyncio.create_task(
            self._finish_remote_grid_side_test(state, duration_s),
            name=f"deye-remote-grid-side-test-{self.adapter_id}",
        )
        return dict(state)

    async def _restore_grid_side_settings(self, state: dict[str, Any]) -> None:
        originals = {int(key): int(value) for key, value in dict(state.get("originals", {})).items()}
        with contextlib.suppress(Exception):
            async with self._io_lock:
                await self._transport.write_holding(1111, 0)
                await self._transport.write_holding(1100, 0)
                await self._transport.write_holding(1104, 0)
                for address in (1106, 1110, 1111, 1115, 166, 130, 172):
                    if address in originals:
                        await self._transport.write_holding(address, originals[address])

    async def _finish_remote_grid_side_test(self, state: dict[str, Any], duration_s: float) -> None:
        samples: list[float] = []
        try:
            end = asyncio.get_running_loop().time() + duration_s
            while asyncio.get_running_loop().time() < end:
                value = await self._read_battery_power()
                if value is not None:
                    samples.append(value)
                await asyncio.sleep(0.5)
            if self._remote_heartbeat_task is not None:
                self._remote_heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._remote_heartbeat_task
                self._remote_heartbeat_task = None
            disable = await self._disable_remote()
            await self._restore_grid_side_settings(state)
            average = sum(samples) / len(samples) if samples else None
            state.update(
                status="passed" if disable.get("ok") else "failed",
                battery_power_samples_w=samples,
                battery_power_average_w=average,
                battery_power_after_w=await self._read_battery_power(),
                final_1100=disable.get("enabled"),
                remote_disabled=bool(disable.get("ok")),
                disable_errors=disable.get("errors", []),
                message=(
                    f"Grid-side-test afgerond op {average:.0f} W gemiddeld"
                    if average is not None
                    else "Grid-side-test afgerond; geen batterijvermogen gemeten"
                ),
            )
        except Exception as exc:
            state.update(status="failed", message=f"Grid-side-test mislukt: {exc}")
            await self._disable_remote()
            await self._restore_grid_side_settings(state)

    async def start_direct_charge_test(
        self,
        current_a: float = 6.0,
        target_soc_pct: float | None = None,
        duration_s: float = 10.0,
    ) -> dict[str, Any]:
        if self._remote_test_task is not None and not self._remote_test_task.done():
            return dict(self._remote_test or {"status": "running"})
        if current_a < 0.5 or current_a > 10.0:
            return {"status": "refused", "message": "Directe laadtest staat 0,5-10 A toe"}
        duration_s = min(15.0, max(5.0, float(duration_s)))
        soc = self._values.get("battery_soc")
        if soc is not None and float(soc) < 25.0:
            return {"status": "refused", "message": "Batterij-SOC te laag voor directe laadtest"}
        if target_soc_pct is None:
            target_soc_pct = min(100.0, float(soc if soc is not None else 50.0) + 2.0)
        target_soc_pct = max(25.0, min(100.0, float(target_soc_pct)))
        if soc is not None and target_soc_pct <= float(soc):
            return {"status": "refused", "message": "Doel-SOC moet boven de huidige SOC liggen"}
        # 108/128 zijn in ampère (niet 0,1 A); gebruik hele ampères.
        current_register = max(1, min(10, round(float(current_a))))
        addresses = (108, 128, 130, 141, 142, 166, 172, 178)
        originals: dict[int, int] = {}
        try:
            async with self._io_lock:
                if await self._read_remote_register(1100) != 0:
                    return {"status": "refused", "message": "Remote Mode staat aan; zet die eerst uit"}
                for address in addresses:
                    originals[address] = await self._read_remote_register(address)
                if current_register == 0:
                    return {"status": "refused", "message": "Ongeldige laadstroom"}
                writes = {
                    178: 11816,
                    108: current_register,
                    128: current_register,
                    130: 1,
                    141: 3,
                    142: 2,
                    166: round(target_soc_pct * 10),
                    172: 3,
                }
                performed: list[dict[str, int]] = []
                for address, value in writes.items():
                    if originals.get(address) == value:
                        continue
                    await self._transport.write_holding(address, value)
                    performed.append({"address": address, "value": value})
        except Exception as exc:
            with contextlib.suppress(Exception):
                await self._restore_direct_charge_settings({"originals": originals})
            return {"status": "failed", "message": f"Directe laadtest starten mislukt: {exc}"}
        self._remote_test = {
            "status": "running",
            "test": "direct_charge",
            "started_at": datetime.now(UTC).isoformat(),
            "duration_s": duration_s,
            "current_a": current_register,
            "target_soc_pct": target_soc_pct,
            "target_soc_register": round(target_soc_pct * 10),
            "soc_before": soc,
            "originals": {str(key): value for key, value in originals.items()},
            "writes": performed,
            "battery_power_before_w": await self._read_battery_power(),
            "heartbeats": 0,
            "message": "Directe laadtest gestart",
        }
        state = self._remote_test
        self._remote_test_task = asyncio.create_task(
            self._finish_direct_charge_test(state, duration_s),
            name=f"deye-direct-charge-test-{self.adapter_id}",
        )
        return dict(state)

    async def _finish_direct_charge_test(self, state: dict[str, Any], duration_s: float) -> None:
        samples: list[float] = []
        try:
            end = asyncio.get_running_loop().time() + duration_s
            while asyncio.get_running_loop().time() < end:
                value = await self._read_battery_power()
                if value is not None:
                    samples.append(value)
                await asyncio.sleep(0.5)
            await self._restore_direct_charge_settings(state)
            average = sum(samples) / len(samples) if samples else None
            state.update(
                status="passed",
                battery_power_samples_w=samples,
                battery_power_average_w=average,
                battery_power_after_w=await self._read_battery_power(),
                message=(
                    f"Directe laadtest afgerond op {average:.0f} W gemiddeld"
                    if average is not None
                    else "Directe laadtest afgerond; geen batterijvermogen gemeten"
                ),
            )
        except Exception as exc:
            state.update(status="failed", message=f"Directe laadtest mislukt: {exc}")
            with contextlib.suppress(Exception):
                await self._restore_direct_charge_settings(state)

    async def _restore_direct_charge_settings(self, state: dict[str, Any]) -> None:
        originals = {int(key): int(value) for key, value in dict(state.get("originals", {})).items()}
        async with self._io_lock:
            # Stop de laadopdracht eerst.
            await self._transport.write_holding(108, 0)
            await self._transport.write_holding(130, 0)
            await self._transport.write_holding(172, 0)
            for address in (108, 141, 142, 178, 166, 128, 130, 172):
                if address in originals:
                    await self._transport.write_holding(address, originals[address])

    async def start_remote_fallback_test(
        self,
        wait_s: float = 65.0,
    ) -> dict[str, Any]:
        if self._remote_test_task is not None and not self._remote_test_task.done():
            return dict(self._remote_test or {"status": "running"})
        wait_s = max(5.0, min(90.0, float(wait_s)))
        soc = self._values.get("battery_soc")
        if soc is not None and float(soc) < 25.0:
            return {"status": "refused", "message": "Batterij-SOC te laag voor fallback-test"}
        target_soc_pct = min(100.0, float(soc if soc is not None else 50.0) + 2.0)
        originals: dict[int, int] = {}
        try:
            async with self._io_lock:
                if await self._read_remote_register(1100) != 0:
                    return {"status": "refused", "message": "Remote Mode staat aan; zet die eerst uit"}
                for address in (108, 130, 172, 1105, 1108, 1110):
                    originals[address] = await self._read_remote_register(address)
        except Exception as exc:
            return {"status": "failed", "message": f"Fallback-test starten mislukt: {exc}"}
        self._remote_test = {
            "status": "running",
            "test": "fallback",
            "started_at": datetime.now(UTC).isoformat(),
            "wait_s": wait_s,
            "watchdog_s": 60,
            "target_soc_pct": target_soc_pct,
            "target_soc_register": round(target_soc_pct * 10),
            "originals": {str(key): value for key, value in originals.items()},
            "soc_before": soc,
            "heartbeats": 0,
            "message": "Fallback-test gestart; heartbeat wordt opzettelijk gestopt",
        }
        state = self._remote_test
        # Een max. laadstroom van 0 kan de charge-modus blokkeren. Zet vooraf
        # een veilige cap; de oorspronkelijke waarde wordt later hersteld.
        try:
            async with self._io_lock:
                await self._transport.write_holding(108, 6)
                await asyncio.sleep(0.1)
        except Exception as exc:
            state.update(status="failed", message=f"Fallback-test current cap mislukt: {exc}")
            await self._restore_fallback_settings(state)
            return dict(state)
        ok = await self._enable_remote_for_test(
            state,
            setpoint=-25,
            battery_mode=5,
            target_soc=round(target_soc_pct * 10),
            grid_charge=True,
        )
        if not ok:
            # Soms weigert de eerste activatie na een eerdere Remote-sessie.
            # Een korte reset + tweede poging voorkomt een valse fallback-test.
            await asyncio.sleep(2.0)
            state["attempts"] = 2
            ok = await self._enable_remote_for_test(
                state,
                setpoint=-25,
                battery_mode=5,
                target_soc=round(target_soc_pct * 10),
                grid_charge=True,
            )
        if not ok:
            await self._restore_fallback_settings(state)
            return dict(state)
        try:
            async with self._io_lock:
                await self._transport.write_holding(172, 3)
                await asyncio.sleep(0.1)
                # De watchdog pas als laatste armeren: eerdere mode/charge-
                # writes kunnen hem resetten. Deye kan snelle writes negeren.
                await self._transport.write_holding(1101, 60)
        except Exception as exc:
            state.update(status="failed", message=f"Fallback-test charge-enable mislukt: {exc}")
            await self._disable_remote()
            await self._restore_fallback_settings(state)
            return dict(state)
        if self._remote_heartbeat_task is not None:
            self._remote_heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._remote_heartbeat_task
            self._remote_heartbeat_task = None
        state["message"] = "Heartbeat gestopt; wacht op de native watchdog"
        self._remote_test_task = asyncio.create_task(
            self._finish_remote_fallback_test(state, wait_s),
            name=f"deye-remote-fallback-test-{self.adapter_id}",
        )
        return dict(state)

    async def _finish_remote_fallback_test(self, state: dict[str, Any], wait_s: float) -> None:
        try:
            await asyncio.sleep(wait_s)
            async with self._io_lock:
                enabled = await self._read_remote_register(1100)
                charge_enable = await self._read_remote_register(172)
                grid_charge = await self._read_remote_register(130)
                current_limit = await self._read_remote_register(108)
            battery = await self._read_battery_power()
            leak = int(charge_enable) != 0 or int(grid_charge) != 0
            watchdog_ok = int(enabled) == 0
            await self._disable_remote()
            await self._restore_fallback_settings(state)
            state.update(
                status="passed" if watchdog_ok and not leak else ("warning" if watchdog_ok else "failed"),
                watchdog_ok=watchdog_ok,
                charge_enable_after_watchdog=charge_enable,
                grid_charge_after_watchdog=grid_charge,
                current_limit_after_watchdog=current_limit,
                battery_power_after_watchdog_w=battery,
                leak_detected=leak,
                final_1100=0,
                message=(
                    "Native watchdog werkte; geen charge-lek"
                    if watchdog_ok and not leak
                    else (
                        "Native watchdog werkte, maar 172/130 bleven actief; externe fallback nodig"
                        if watchdog_ok and leak
                        else "Native watchdog schakelde Remote Mode niet uit"
                    )
                ),
            )
        except Exception as exc:
            state.update(status="failed", message=f"Fallback-test mislukt: {exc}")
            await self._disable_remote()
            await self._restore_fallback_settings(state)

    async def _restore_fallback_settings(self, state: dict[str, Any]) -> None:
        originals = {int(key): int(value) for key, value in dict(state.get("originals", {})).items()}
        with contextlib.suppress(Exception):
            async with self._io_lock:
                await self._transport.write_holding(108, 0)
                await self._transport.write_holding(172, 0)
                await self._transport.write_holding(130, 0)
                await self._transport.write_holding(1109, 0)
                await self._transport.write_holding(1110, 0)
                await self._transport.write_holding(1105, 2)
                await self._transport.write_holding(1111, 0)
                await self._transport.write_holding(1100, 0)
                for address in (108, 130, 172, 1105, 1108, 1110):
                    if address in originals:
                        await self._transport.write_holding(address, originals[address])

    async def start_remote_charge_sweep(
        self,
        segment_s: float = 10.0,
    ) -> dict[str, Any]:
        if self._remote_test_task is not None and not self._remote_test_task.done():
            return dict(self._remote_test or {"status": "running"})
        segment_s = min(15.0, max(5.0, float(segment_s)))
        soc = self._values.get("battery_soc")
        if soc is not None and float(soc) < 25.0:
            return {"status": "refused", "message": "Batterij-SOC te laag voor setpoint-sweep"}
        if soc is not None and float(soc) > 96.0:
            return {"status": "refused", "message": "Batterij is te vol voor setpoint-sweep"}
        target_soc_pct = min(100.0, float(soc if soc is not None else 50.0) + 2.0)
        original_1105 = 2
        original_1108 = 0
        original_1110 = 0
        original_130 = 0
        original_172 = 0
        try:
            async with self._io_lock:
                original_1105 = await self._read_remote_register(1105)
                original_1108 = await self._read_remote_register(1108)
                original_1110 = await self._read_remote_register(1110)
                original_130 = await self._read_remote_register(130)
                original_172 = await self._read_remote_register(172)
        except Exception:
            pass
        self._remote_test = {
            "status": "running",
            "test": "charge_sweep",
            "started_at": datetime.now(UTC).isoformat(),
            "watchdog_s": 60,
            "segment_s": segment_s,
            "segments_requested_w": [0, 300, 600, 1000, 0],
            "battery_mode": 5,
            "target_soc_pct": target_soc_pct,
            "target_soc_register": round(target_soc_pct * 10),
            "original_1105": original_1105,
            "original_1108": original_1108,
            "original_1110": original_1110,
            "original_130": original_130,
            "original_172": original_172,
            "soc_before": soc,
            "heartbeats": 0,
            "segments": [],
            "message": "Setpoint-sweep gestart",
        }
        state = self._remote_test
        ok = await self._enable_remote_for_test(
            state,
            setpoint=0,
            battery_mode=5,
            target_soc=round(target_soc_pct * 10),
            grid_charge=True,
        )
        if not ok:
            await self._restore_battery_charge_settings(state)
            return dict(state)
        try:
            async with self._io_lock:
                await self._transport.write_holding(172, 3)
        except Exception as exc:
            state.update(status="failed", message=f"Setpoint-sweep charge-enable mislukt: {exc}")
            await self._disable_remote()
            await self._restore_battery_charge_settings(state)
            return dict(state)
        self._remote_test_task = asyncio.create_task(
            self._finish_remote_charge_sweep(state, segment_s),
            name=f"deye-remote-charge-sweep-{self.adapter_id}",
        )
        return dict(state)

    def _sweep_setpoint(self, power_w: float) -> int:
        if abs(power_w) < 1:
            return 0
        value = round(-float(power_w) * 1000.0 / self.rated_power_w)
        return max(-1200, min(1200, value))

    async def _finish_remote_charge_sweep(self, state: dict[str, Any], segment_s: float) -> None:
        segments: list[dict[str, Any]] = []
        try:
            for power_w in (0, 300, 600, 1000, 0):
                setpoint = self._sweep_setpoint(float(power_w))
                async with self._io_lock:
                    await self._transport.write_holding(1109, setpoint)
                settle_s = min(4.0, segment_s / 2)
                await asyncio.sleep(settle_s)
                samples: list[float] = []
                end = asyncio.get_running_loop().time() + max(1.0, segment_s - settle_s)
                while asyncio.get_running_loop().time() < end:
                    value = await self._read_battery_power()
                    if value is not None:
                        samples.append(value)
                    await asyncio.sleep(0.5)
                steady = samples[-3:]
                segments.append({
                    "requested_w": power_w,
                    "setpoint_register": setpoint,
                    "samples_w": samples,
                    "steady_state_w": sum(steady) / len(steady) if steady else None,
                    "max_w": max(samples) if samples else None,
                    "min_w": min(samples) if samples else None,
                })
                state["segments"] = list(segments)
            if self._remote_heartbeat_task is not None:
                self._remote_heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._remote_heartbeat_task
                self._remote_heartbeat_task = None
            async with self._io_lock:
                await self._transport.write_holding(1109, 0)
            disable = await self._disable_remote()
            await self._restore_battery_charge_settings(state)
            charged = any(
                segment.get("steady_state_w") is not None
                and float(segment["steady_state_w"]) > 50
                for segment in segments
            )
            state.update(
                status="passed" if disable.get("ok") else "failed",
                segments=segments,
                charge_observed=charged,
                battery_power_after_w=await self._read_battery_power(),
                final_1100=disable.get("enabled"),
                remote_disabled=bool(disable.get("ok")),
                disable_errors=disable.get("errors", []),
                message=(
                    "Setpoint-sweep afgerond; laden waargenomen en Remote Mode uitgeschakeld"
                    if charged and disable.get("ok")
                    else (
                        "Setpoint-sweep afgerond; laden waargenomen, maar Remote Mode-stop mislukt"
                        if charged
                        else "Setpoint-sweep afgerond; geen betrouwbaar laden waargenomen"
                    )
                ),
            )
        except Exception as exc:
            state.update(status="failed", message=f"Setpoint-sweep mislukt: {exc}")
            await self._disable_remote()
            await self._restore_battery_charge_settings(state)

    async def start_remote_battery_charge_test(
        self,
        power_w: float = 300.0,
        target_soc_pct: float | None = None,
        duration_s: float = 5.0,
    ) -> dict[str, Any]:
        if self._remote_test_task is not None and not self._remote_test_task.done():
            return dict(self._remote_test or {"status": "running"})
        if power_w <= 0 or power_w > 300.0:
            return {"status": "refused", "message": "Batterij-laadtest staat 1-300 W toe"}
        duration_s = min(15.0, max(5.0, float(duration_s)))
        soc = self._values.get("battery_soc")
        if soc is not None and float(soc) < 25.0:
            return {"status": "refused", "message": "Batterij-SOC te laag voor batterij-laadtest"}
        if soc is not None and float(soc) > 98.0:
            return {"status": "refused", "message": "Batterij is te vol voor batterij-laadtest"}
        if target_soc_pct is None:
            target_soc_pct = min(100.0, float(soc if soc is not None else 50.0) + 2.0)
        target_soc_pct = max(25.0, min(100.0, float(target_soc_pct)))
        original_1105 = 2
        original_1108 = 0
        original_1110 = 0
        original_130 = 0
        original_172 = 0
        try:
            async with self._io_lock:
                original_1105 = await self._read_remote_register(1105)
                original_1108 = await self._read_remote_register(1108)
                original_1110 = await self._read_remote_register(1110)
                original_130 = await self._read_remote_register(130)
                original_172 = await self._read_remote_register(172)
        except Exception:
            pass
        setpoint = -max(1, min(1200, round(float(power_w) * 1000.0 / self.rated_power_w)))
        self._remote_test = {
            "status": "running",
            "test": "battery_charge_mode5",
            "started_at": datetime.now(UTC).isoformat(),
            "watchdog_s": 60,
            "duration_s": duration_s,
            "power_w": -float(power_w),
            "setpoint_register": setpoint,
            "battery_mode": 5,
            "target_soc_pct": target_soc_pct,
            "target_soc_register": round(target_soc_pct * 10),
            "original_1105": original_1105,
            "original_1108": original_1108,
            "original_1110": original_1110,
            "original_130": original_130,
            "original_172": original_172,
            "soc_before": soc,
            "heartbeats": 0,
            "message": "Batterij-laadtest mode 5 gestart",
        }
        state = self._remote_test
        ok = await self._enable_remote_for_test(
            state,
            setpoint=setpoint,
            battery_mode=5,
            target_soc=round(target_soc_pct * 10),
            grid_charge=True,
        )
        if not ok:
            await self._restore_battery_charge_settings(state)
            return dict(state)
        try:
            async with self._io_lock:
                await self._transport.write_holding(172, 3)
        except Exception as exc:
            state.update(status="failed", message=f"Batterij-laadtest charge-enable mislukt: {exc}")
            await self._disable_remote()
            await self._restore_battery_charge_settings(state)
            return dict(state)
        self._remote_test_task = asyncio.create_task(
            self._finish_remote_battery_charge_test(state, duration_s),
            name=f"deye-remote-battery-charge-test-{self.adapter_id}",
        )
        return dict(state)

    async def _restore_battery_charge_settings(self, state: dict[str, Any]) -> None:
        with contextlib.suppress(Exception):
            async with self._io_lock:
                await self._transport.write_holding(130, int(state.get("original_130", 0)))
                await self._transport.write_holding(1108, int(state.get("original_1108", 0)))
                await self._transport.write_holding(1110, int(state.get("original_1110", 0)))
                await self._transport.write_holding(1105, int(state.get("original_1105", 2)))
                await self._transport.write_holding(172, int(state.get("original_172", 0)))

    async def _finish_remote_battery_charge_test(self, state: dict[str, Any], duration_s: float) -> None:
        samples: list[float] = []
        try:
            end = asyncio.get_running_loop().time() + duration_s
            while asyncio.get_running_loop().time() < end:
                value = await self._read_battery_power()
                if value is not None:
                    samples.append(value)
                await asyncio.sleep(0.5)
            if self._remote_heartbeat_task is not None:
                self._remote_heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._remote_heartbeat_task
                self._remote_heartbeat_task = None
            disable = await self._disable_remote()
            await self._restore_battery_charge_settings(state)
            average = sum(samples) / len(samples) if samples else None
            state.update(
                status="passed" if disable.get("ok") else "failed",
                battery_power_samples_w=samples,
                battery_power_average_w=average,
                battery_power_after_w=await self._read_battery_power(),
                final_1100=disable.get("enabled"),
                remote_disabled=bool(disable.get("ok")),
                disable_errors=disable.get("errors", []),
                message=(
                    f"Batterij-laadtest afgerond op {average:.0f} W gemiddeld"
                    if average is not None
                    else "Batterij-laadtest afgerond; geen batterijvermogen gemeten"
                ),
            )
        except Exception as exc:
            state.update(status="failed", message=f"Batterij-laadtest mislukt: {exc}")
            await self._disable_remote()
            await self._restore_battery_charge_settings(state)

    async def start_remote_power_soc_test(
        self,
        power_w: float = 300.0,
        target_soc_pct: float | None = None,
        duration_s: float = 10.0,
    ) -> dict[str, Any]:
        if self._remote_test_task is not None and not self._remote_test_task.done():
            return dict(self._remote_test or {"status": "running"})
        if power_w <= 0 or power_w > 300.0:
            return {"status": "refused", "message": "Power+SOC-test staat alleen 1-300 W toe"}
        duration_s = min(15.0, max(5.0, float(duration_s)))
        soc = self._values.get("battery_soc")
        if soc is not None and float(soc) < 25.0:
            return {"status": "refused", "message": "Batterij-SOC te laag voor Power+SOC-test"}
        if target_soc_pct is None:
            target_soc_pct = min(100.0, float(soc if soc is not None else 50.0) + 2.0)
        target_soc_pct = max(25.0, min(100.0, float(target_soc_pct)))
        if soc is not None and target_soc_pct <= float(soc):
            return {"status": "refused", "message": "Doel-SOC moet boven de huidige SOC liggen"}
        original_1105 = 2
        original_1108 = 0
        original_1110 = 0
        original_130 = 0
        try:
            async with self._io_lock:
                original_1105 = await self._read_remote_register(1105)
                original_1108 = await self._read_remote_register(1108)
                original_1110 = await self._read_remote_register(1110)
                original_130 = await self._read_remote_register(130)
        except Exception:
            pass
        setpoint_register = round(float(power_w) * 1000.0 / self.rated_power_w)
        setpoint_register = max(1, min(1200, setpoint_register))
        self._remote_test = {
            "status": "running",
            "test": "power_soc",
            "started_at": datetime.now(UTC).isoformat(),
            "watchdog_s": 60,
            "duration_s": duration_s,
            "power_w": float(power_w),
            "setpoint_register": setpoint_register,
            "battery_mode": 5,
            "target_soc_pct": target_soc_pct,
            "target_soc_register": round(target_soc_pct * 10),
            "original_1105": original_1105,
            "original_1108": original_1108,
            "original_1110": original_1110,
            "original_130": original_130,
            "soc_before": soc,
            "heartbeats": 0,
            "message": "Power+SOC-test gestart",
        }
        state = self._remote_test
        ok = await self._enable_remote_for_test(
            state,
            setpoint=setpoint_register,
            battery_mode=5,
            target_soc=round(target_soc_pct * 10),
            grid_charge=True,
        )
        if not ok:
            await self._restore_soc_charge_settings(
                original_1105, original_1110, original_130, original_1108
            )
            return dict(state)
        self._remote_test_task = asyncio.create_task(
            self._finish_remote_power_soc_test(state, duration_s),
            name=f"deye-remote-power-soc-test-{self.adapter_id}",
        )
        return dict(state)

    async def _finish_remote_power_soc_test(self, state: dict[str, Any], duration_s: float) -> None:
        samples: list[float] = []
        try:
            end = asyncio.get_running_loop().time() + duration_s
            while asyncio.get_running_loop().time() < end:
                value = await self._read_battery_power()
                if value is not None:
                    samples.append(value)
                await asyncio.sleep(0.5)
            if self._remote_heartbeat_task is not None:
                self._remote_heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._remote_heartbeat_task
                self._remote_heartbeat_task = None
            with contextlib.suppress(Exception):
                async with self._io_lock:
                    await self._transport.write_holding(1109, 0)
            disable = await self._disable_remote()
            await self._restore_soc_charge_settings(
                int(state.get("original_1105", 2)),
                int(state.get("original_1110", 0)),
                int(state.get("original_130", 0)),
                int(state.get("original_1108", 0)),
            )
            average = sum(samples) / len(samples) if samples else None
            state.update(
                status="passed" if disable.get("ok") else "failed",
                battery_power_samples_w=samples,
                battery_power_average_w=average,
                battery_power_after_w=await self._read_battery_power(),
                final_1100=disable.get("enabled"),
                remote_disabled=bool(disable.get("ok")),
                disable_errors=disable.get("errors", []),
                message=(
                    f"Power+SOC-test afgerond op {average:.0f} W gemiddeld"
                    if average is not None
                    else "Power+SOC-test afgerond; geen batterijvermogen gemeten"
                ),
            )
        except Exception as exc:
            state.update(status="failed", message=f"Power+SOC-test mislukt: {exc}")
            await self._disable_remote()
            await self._restore_soc_charge_settings(
                int(state.get("original_1105", 2)),
                int(state.get("original_1110", 0)),
                int(state.get("original_130", 0)),
                int(state.get("original_1108", 0)),
            )

    async def _finish_remote_soc_charge_test(self, state: dict[str, Any], duration_s: float) -> None:
        samples: list[float] = []
        try:
            end = asyncio.get_running_loop().time() + duration_s
            while asyncio.get_running_loop().time() < end:
                value = await self._read_battery_power()
                if value is not None:
                    samples.append(value)
                await asyncio.sleep(0.5)
            if self._remote_heartbeat_task is not None:
                self._remote_heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._remote_heartbeat_task
                self._remote_heartbeat_task = None
            disable = await self._disable_remote()
            await self._restore_soc_charge_settings(
                int(state.get("original_1105", 2)),
                int(state.get("original_1110", 0)),
                int(state.get("original_130", 0)),
                int(state.get("original_1108", 0)),
            )
            average = sum(samples) / len(samples) if samples else None
            state.update(
                status="passed" if disable.get("ok") else "failed",
                battery_power_samples_w=samples,
                battery_power_average_w=average,
                battery_power_after_w=await self._read_battery_power(),
                final_1100=disable.get("enabled"),
                remote_disabled=bool(disable.get("ok")),
                disable_errors=disable.get("errors", []),
                message=(
                    f"SOC-laadtest afgerond op {average:.0f} W gemiddeld"
                    if average is not None
                    else "SOC-laadtest afgerond; geen batterijvermogen gemeten"
                ),
            )
        except Exception as exc:
            state.update(status="failed", message=f"SOC-laadtest mislukt: {exc}")
            await self._disable_remote()
            await self._restore_soc_charge_settings(
                int(state.get("original_1105", 2)),
                int(state.get("original_1110", 0)),
                int(state.get("original_130", 0)),
                int(state.get("original_1108", 0)),
            )

    async def _finish_remote_current_charge_test(
        self,
        state: dict[str, Any],
        duration_s: float,
    ) -> None:
        samples: list[float] = []
        try:
            end = asyncio.get_running_loop().time() + duration_s
            while asyncio.get_running_loop().time() < end:
                value = await self._read_battery_power()
                if value is not None:
                    samples.append(value)
                await asyncio.sleep(0.5)
            if self._remote_heartbeat_task is not None:
                self._remote_heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._remote_heartbeat_task
                self._remote_heartbeat_task = None
            disable = await self._disable_remote()
            await self._restore_current_charge_settings(
                int(state.get("original_1105", 2)),
                int(state.get("original_1108", 0)),
                int(state.get("original_1110", 0)),
                int(state.get("original_130", 0)),
            )
            average = sum(samples) / len(samples) if samples else None
            state.update(
                status="passed" if disable.get("ok") else "failed",
                battery_power_samples_w=samples,
                battery_power_average_w=average,
                battery_power_after_w=await self._read_battery_power(),
                final_1100=disable.get("enabled"),
                remote_disabled=bool(disable.get("ok")),
                disable_errors=disable.get("errors", []),
                message=(
                    f"Laadstroomtest afgerond op {average:.0f} W gemiddeld"
                    if average is not None
                    else "Laadstroomtest afgerond; geen batterijvermogen gemeten"
                ),
            )
        except Exception as exc:
            state.update(status="failed", message=f"Laadstroomtest mislukt: {exc}")
            await self._disable_remote()
            await self._restore_current_charge_settings(
                int(state.get("original_1105", 2)),
                int(state.get("original_1108", 0)),
                int(state.get("original_1110", 0)),
                int(state.get("original_130", 0)),
            )

    async def _finish_remote_charge_test(
        self,
        state: dict[str, Any],
        power_w: float,
        duration_s: float,
    ) -> None:
        samples: list[float] = []
        try:
            end = asyncio.get_running_loop().time() + duration_s
            while asyncio.get_running_loop().time() < end:
                value = await self._read_battery_power()
                if value is not None:
                    samples.append(value)
                await asyncio.sleep(0.5)
            if self._remote_heartbeat_task is not None:
                self._remote_heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._remote_heartbeat_task
                self._remote_heartbeat_task = None
            with contextlib.suppress(Exception):
                async with self._io_lock:
                    await self._transport.write_holding(1109, 0)
            disable = await self._disable_remote()
            await self._restore_charge_settings(
                int(state.get("original_1105", 2)),
                int(state.get("original_1110", 0)),
            )
            average = sum(samples) / len(samples) if samples else None
            state.update(
                status="passed" if disable.get("ok") else "failed",
                battery_power_samples_w=samples,
                battery_power_average_w=average,
                battery_power_after_w=await self._read_battery_power(),
                final_1100=disable.get("enabled"),
                remote_disabled=bool(disable.get("ok")),
                disable_errors=disable.get("errors", []),
                message=(
                    f"Laadtest afgerond op {average:.0f} W gemiddeld"
                    if average is not None
                    else "Laadtest afgerond; geen batterijvermogen gemeten"
                ),
            )
        except Exception as exc:
            state.update(status="failed", message=f"Laadtest mislukt: {exc}")
            await self._disable_remote()
            await self._restore_charge_settings(
                int(state.get("original_1105", 2)),
                int(state.get("original_1110", 0)),
            )

    async def _finish_remote_setpoint_test(
        self,
        state: dict[str, Any],
        power_w: float,
        duration_s: float,
    ) -> None:
        samples: list[float] = []
        try:
            end = asyncio.get_running_loop().time() + duration_s
            while asyncio.get_running_loop().time() < end:
                value = await self._read_battery_power()
                if value is not None:
                    samples.append(value)
                await asyncio.sleep(0.5)
            if self._remote_heartbeat_task is not None:
                self._remote_heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._remote_heartbeat_task
                self._remote_heartbeat_task = None
            disable = await self._disable_remote()
            average = sum(samples) / len(samples) if samples else None
            state.update(
                status="passed" if disable.get("ok") else "failed",
                battery_power_samples_w=samples,
                battery_power_average_w=average,
                battery_power_after_w=await self._read_battery_power(),
                final_1100=disable.get("enabled"),
                remote_disabled=bool(disable.get("ok")),
                disable_errors=disable.get("errors", []),
                message=(
                    f"Setpointtest afgerond op {average:.0f} W gemiddeld"
                    if average is not None
                    else "Setpointtest afgerond; geen batterijvermogen gemeten"
                ),
            )
        except Exception as exc:
            state.update(status="failed", message=f"Setpointtest mislukt: {exc}")
            await self._disable_remote()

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
