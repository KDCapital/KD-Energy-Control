"""Read-only Deye hybride-omvormeradapter op basis van een modelprofiel."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta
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
from .profiles import DeyeProfile, profile_for
from .transports import DeyeTransportError, ModbusTcpTransport, SolarmanV5Transport

logger = logging.getLogger(__name__)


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
        default_stale = 3.0 if self.ct_as_grid_meter else 30.0
        self.stale_after_s = max(self.interval_s * 2, self._option_float(opts, "stale_after_s", default_stale))
        profile = profile_for(str(opts.get("profile", ""))) or profile_for("deye-sun-12k-sg05lp3-eu-sm2")
        if profile is None:
            raise ValueError("Geen Deye-modelprofiel gevonden")
        self.profile: DeyeProfile = profile
        self.rated_power_w = max(1, int(profile.rated_power_w or 12000))
        # Nieuwe expliciete namen; oude 1.19.0-opties blijven leesbaar.
        self.inverter_grid_fuse_a = max(
            0.1, self._option_float(opts, "inverter_grid_fuse_a", self._option_float(opts, "grid_fuse_a", 16.0))
        )
        self.inverter_grid_limit_a = max(
            0.1,
            min(
                self.inverter_grid_fuse_a,
                self._option_float(opts, "inverter_grid_limit_a", self._option_float(opts, "grid_limit_a", self.inverter_grid_fuse_a)),
            ),
        )
        self.inverter_load_fuse_a = max(
            0.1, self._option_float(opts, "inverter_load_fuse_a", self._option_float(opts, "load_fuse_a", 16.0))
        )
        self.inverter_load_limit_a = max(
            0.1,
            min(
                self.inverter_load_fuse_a,
                self._option_float(opts, "inverter_load_limit_a", self._option_float(opts, "load_limit_a", self.inverter_load_fuse_a)),
            ),
        )
        self.inverter_load_phases = max(
            1, min(3, self._option_int(opts, "inverter_load_phases", self._option_int(opts, "load_phases", 3)))
        )
        self.native_control_enabled = self._option_bool(opts, "native_control_enabled", False)
        self.native_max_discharge_current_a = max(
            1.0, self._option_float(opts, "native_max_discharge_current_a", 100.0)
        )
        self.native_grid_charge_current_a = max(
            1.0, self._option_float(opts, "native_grid_charge_current_a", 60.0)
        )
        self.native_tou_floor_soc = max(
            0.0, min(100.0, self._option_float(opts, "native_tou_floor_soc", 10.0))
        )
        self._native_snapshot: dict[int, int] | None = None
        self._native_mode = "normal" if self.native_control_enabled else "read_only"
        self._native_target_soc: float | None = None
        self._native_charge_current_a: float | None = None
        self._native_test_task: asyncio.Task[None] | None = None
        self._native_test_mode: str | None = None
        self._native_test_until: datetime | None = None
        self._native_test_result: dict[str, Any] | None = None
        self._full_test_task: asyncio.Task[None] | None = None
        self._full_test_result: dict[str, Any] | None = None
        self._full_test_progress = "idle"
        self._tou_snapshot: dict[int, int] | None = None
        self._tou_signature: tuple[Any, ...] | None = None
        self.tou_power_scale = max(1, self._option_int(opts, "tou_power_scale", 1))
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
        if self._native_test_task is not None:
            self._native_test_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._native_test_task
            self._native_test_task = None
        if self._full_test_task is not None:
            self._full_test_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._full_test_task
            self._full_test_task = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        with contextlib.suppress(Exception):
            if self._native_snapshot is not None:
                await self.restore_native()
            else:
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

    @property
    def supports_native_battery_mode(self) -> bool:
        return self.native_control_enabled

    async def _native_read(self, address: int) -> int:
        return int((await self._transport.read_holding(address, 1))[0])

    async def _native_write_verified(self, address: int, value: int) -> None:
        await self._transport.write_holding(address, value)
        await asyncio.sleep(0.08)
        actual = await self._native_read(address)
        if actual != value:
            raise DeyeTransportError(
                f"register {address} readback {actual} != {value}"
            )

    async def _native_snapshot_registers(self) -> dict[int, int]:
        if self._native_snapshot is None:
            self._native_snapshot = {
                address: await self._native_read(address)
                for address in (108, 109, 127, 128, 130, 141, 142, 145, 146, 172)
            }
        return dict(self._native_snapshot)

    async def set_native_mode(
        self,
        mode: str,
        *,
        target_soc: float | None = None,
        charge_power_w: float | None = None,
    ) -> dict[str, Any]:
        if not self.native_control_enabled:
            return {"ok": False, "message": "Native Deye-sturing is niet ingeschakeld"}
        if mode not in ("normal", "hold_discharge", "charge"):
            return {"ok": False, "message": f"Onbekende Deye-modus {mode}"}
        async with self._io_lock:
            snapshot = await self._native_snapshot_registers()
            try:
                if mode == "normal":
                    for address, value in snapshot.items():
                        if address == 109:
                            value = min(value, round(self.native_max_discharge_current_a))
                        await self._native_write_verified(address, value)
                    self._native_target_soc = None
                    self._native_charge_current_a = None
                    if self._tou_snapshot is not None:
                        await self._restore_tou()
                elif mode == "hold_discharge":
                    await self._native_write_verified(109, 0)
                    self._native_target_soc = None
                    self._native_charge_current_a = None
                else:
                    soc = float(target_soc if target_soc is not None else (self._values.get("battery_soc") or 100.0))
                    soc = max(0.0, min(100.0, soc))
                    voltage = float(self._values.get("battery_voltage") or 48.0)
                    power = max(0.0, float(charge_power_w or 0.0))
                    requested_current = power / max(voltage, 1.0) if power > 0 else self.native_grid_charge_current_a
                    current = max(0.0, min(self.native_grid_charge_current_a, requested_current))
                    await self._native_write_verified(128, round(current))
                    await self._native_write_verified(127, round(soc))
                    await self._native_write_verified(146, 0)
                    await self._native_write_verified(130, 1)
                    self._native_target_soc = soc
                    self._native_charge_current_a = current
                self._native_mode = mode
            except Exception as exc:
                self._native_mode = "error"
                return {"ok": False, "message": f"Deye native mode {mode} mislukt: {exc}", "snapshot": snapshot}
        return {
            "ok": True,
            "mode": mode,
            "snapshot": snapshot,
            "target_soc": self._native_target_soc,
            "charge_current_a": self._native_charge_current_a,
            "test_mode": self._native_test_mode,
            "test_until": self._native_test_until.isoformat() if self._native_test_until else None,
            "test_result": self._native_test_result,
        }

    async def restore_native(self) -> dict[str, Any]:
        if self._native_snapshot is None:
            return {"ok": False, "message": "Geen Deye-snapshot om te herstellen"}
        async with self._io_lock:
            errors: list[str] = []
            for address, value in self._native_snapshot.items():
                try:
                    await self._native_write_verified(address, value)
                except Exception as exc:
                    errors.append(f"{address}: {exc}")
            if self._tou_snapshot is not None:
                try:
                    await self._restore_tou()
                except Exception as exc:
                    errors.append(f"TOU: {exc}")
            self._native_mode = "normal"
            self._native_target_soc = None
            self._native_charge_current_a = None
        return {"ok": not errors, "mode": "normal", "snapshot": dict(self._native_snapshot), "errors": errors}

    async def native_status(self) -> dict[str, Any]:
        async with self._io_lock:
            values = {address: await self._native_read(address) for address in (109, 127, 128, 130, 142, 146, 154, 166)}
        return {
            "enabled": self.native_control_enabled,
            "mode": self._native_mode,
            "snapshot": dict(self._native_snapshot or {}),
            "values": values,
            "target_soc": self._native_target_soc,
            "charge_current_a": self._native_charge_current_a,
            "test_mode": self._native_test_mode,
            "test_until": self._native_test_until.isoformat() if self._native_test_until else None,
            "test_result": self._native_test_result,
            "full_test_result": self._full_test_result,
            "full_test_progress": self._full_test_progress,
        }

    async def _snapshot_tou(self) -> dict[int, int]:
        if self._tou_snapshot is None:
            addresses = (142, 146, *range(148, 154), *range(154, 160), *range(166, 172), *range(172, 178))
            self._tou_snapshot = {address: await self._native_read(address) for address in addresses}
        return dict(self._tou_snapshot)

    async def _restore_tou(self) -> None:
        if self._tou_snapshot is None:
            return
        for address, value in self._tou_snapshot.items():
            await self._native_write_verified(address, value)
        self._tou_snapshot = None
        self._tou_signature = None

    async def set_tou_discharge(
        self,
        start: datetime,
        end: datetime,
        power_w: float,
        floor_soc: float,
    ) -> dict[str, Any]:
        """Zet één TOU-ontlaadvenster met work mode Export First."""
        if not self.native_control_enabled:
            return {"ok": False, "message": "Native Deye-sturing is niet ingeschakeld"}
        local_start = start.astimezone(self.tz)
        local_end = end.astimezone(self.tz)
        start_hhmm = local_start.hour * 100 + local_start.minute
        end_hhmm = local_end.hour * 100 + local_end.minute
        if end_hhmm <= start_hhmm:
            end_hhmm = 2359
        floor = max(0.0, min(100.0, float(floor_soc)))
        power = max(0.0, float(power_w)) / self.tou_power_scale
        signature = (start_hhmm, end_hhmm, round(power), round(floor))
        if signature == self._tou_signature:
            return {"ok": True, "mode": "tou_discharge", "unchanged": True, "signature": signature}
        async with self._io_lock:
            await self._native_snapshot_registers()
            await self._snapshot_tou()
            try:
                await self._native_write_verified(142, 0)  # Selling First / Export First
                await self._native_write_verified(146, 255)  # TOU all week
                times = [start_hhmm, end_hhmm, end_hhmm, end_hhmm, end_hhmm, end_hhmm]
                powers = [round(power), 0, 0, 0, 0, 0]
                socs = [round(floor), round(floor), round(floor), round(floor), round(floor), round(floor)]
                for index in range(6):
                    await self._native_write_verified(148 + index, times[index])
                    await self._native_write_verified(154 + index, powers[index])
                    await self._native_write_verified(166 + index, socs[index])
                    await self._native_write_verified(172 + index, 0)
                self._tou_signature = signature
                self._native_mode = "tou_discharge"
            except Exception as exc:
                self._native_mode = "error"
                return {"ok": False, "message": f"Deye TOU-ontlading mislukt: {exc}"}
        return {
            "ok": True,
            "mode": "tou_discharge",
            "start": f"{start_hhmm:04d}",
            "end": f"{end_hhmm:04d}",
            "power_w": round(power * self.tou_power_scale),
            "floor_soc": floor,
        }

    async def _start_remote_discharge(self) -> None:
        """Forceer een korte ontlading via de bewezen Deye Remote Mode-volgorde."""
        async with self._io_lock:
            await self._native_snapshot_registers()
            voltage = float(self._values.get("battery_voltage") or 48.0)
            power_w = self.native_max_discharge_current_a * voltage
            # 1109: 0,1% van nominaal vermogen; positief = ontladen.
            raw = max(0, min(1200, round(power_w * 1000.0 / max(self.rated_power_w, 1))))
            for address, value in (
                (108, round(self.native_grid_charge_current_a)),
                (109, round(self.native_max_discharge_current_a)),
                (128, round(self.native_grid_charge_current_a)),
                (130, 0),
                (141, 1),
                (142, 0),
                (145, 1),
                (146, 0),
            ):
                await self._native_write_verified(address, value)
            # Remote Mode is not readable immediately after the enable write.
            # Write it without readback, finish the sequence, then verify after
            # the inverter has settled.
            await self._transport.write_holding(1100, 1)
            await asyncio.sleep(0.08)
            await self._native_write_verified(1101, 3600)
            await self._native_write_verified(1104, 1)
            await self._native_write_verified(1105, 2)
            await self._native_write_verified(1109, 0)
            await asyncio.sleep(1.0)
            if await self._native_read(1100) != 1:
                # One clean retry for firmware that needs a second enable pulse.
                await self._transport.write_holding(1100, 1)
                await asyncio.sleep(1.0)
            enabled = await self._native_read(1100)
            if enabled != 1:
                # Some firmware reports 0 here while still accepting the
                # setpoint. The actual battery-power check below decides
                # whether the test passed.
                logger.warning("Deye Remote Mode readback 1100=%s; setpoint wordt toch geprobeerd", enabled)
            await self._native_write_verified(1109, raw)

    async def _run_native_test(self, mode: str, duration_s: float) -> None:
        result: dict[str, Any] = {
            "ok": False,
            "mode": mode,
            "started_at": datetime.now(UTC).isoformat(),
            "finished_at": None,
            "message": "",
        }
        try:
            if mode == "charge":
                await self._native_snapshot_registers()
                voltage = float(self._values.get("battery_voltage") or 48.0)
                applied = await self.set_native_mode(
                    "charge",
                    target_soc=100.0,
                    charge_power_w=self.native_grid_charge_current_a * voltage,
                )
                if not applied.get("ok"):
                    raise DeyeTransportError(str(applied.get("message", "laadtest mislukt")))
            else:
                await self._start_remote_discharge()
            await asyncio.sleep(6.0)
            battery_power = float(self._values.get("battery_power") or 0.0)
            if mode == "charge" and battery_power < 100.0:
                raise DeyeTransportError(f"geen laadvermogen gemeten ({battery_power:.0f} W)")
            if mode == "discharge" and battery_power > -100.0:
                raise DeyeTransportError(f"geen ontlaadvermogen gemeten ({battery_power:.0f} W)")
            result["ok"] = True
            result["message"] = f"{mode}-test actief ({battery_power:.0f} W)"
            await asyncio.sleep(max(0.0, duration_s - 6.0))
            result["message"] = f"{mode}-test voltooid en hersteld ({battery_power:.0f} W)"
        except asyncio.CancelledError:
            result["message"] = f"{mode}-test geannuleerd"
            raise
        except Exception as exc:
            result["message"] = f"{mode}-test mislukt: {exc}"
            logger.warning("Deye-test %s mislukt: %s", mode, exc)
        finally:
            with contextlib.suppress(Exception):
                if mode == "discharge":
                    await self._disable_remote()
                await self.restore_native()
            result["finished_at"] = datetime.now(UTC).isoformat()
            self._native_test_mode = None
            self._native_test_until = None
            self._native_test_task = None
            self._native_test_result = result

    async def _check_power(self, mode: str, phase_s: float) -> dict[str, Any]:
        await asyncio.sleep(max(2.0, phase_s))
        power = float(self._values.get("battery_power") or 0.0)
        ok = power > 100.0 if mode == "charge" else power < -100.0 if mode == "discharge" else True
        return {"ok": ok, "battery_power_w": power, "expected": mode}

    async def _run_full_test(self, phase_s: float) -> None:
        checks: dict[str, Any] = {}
        started = datetime.now(UTC)
        try:
            self._full_test_progress = "snapshot"
            snapshot = await self._native_snapshot_registers()
            await self._snapshot_tou()
            checks["profile"] = {"ok": not self.profile.read_only, "read_only": self.profile.read_only}
            checks["snapshot"] = {"ok": True, "registers": dict(snapshot)}
            checks["connection"] = {
                "ok": self._last_ok is not None,
                "last_read_at": self._last_ok.isoformat() if self._last_ok else None,
                "soc_pct": self._values.get("battery_soc"),
                "battery_power_w": self._values.get("battery_power"),
            }
            self._full_test_progress = "normal"
            normal = await self.set_native_mode("normal")
            checks["normal"] = {
                "ok": bool(normal.get("ok")) and await self._native_read(109) == min(snapshot[109], round(self.native_max_discharge_current_a)),
                "readback_109": await self._native_read(109),
            }
            self._full_test_progress = "hold_discharge"
            hold = await self.set_native_mode("hold_discharge")
            hold_power = await self._check_power("hold", phase_s)
            checks["hold_discharge"] = {
                "ok": bool(hold.get("ok")) and await self._native_read(109) == 0 and hold_power["battery_power_w"] > -100,
                "readback_109": await self._native_read(109),
                "battery_power_w": hold_power["battery_power_w"],
            }
            await self.set_native_mode("normal")
            self._full_test_progress = "charge"
            voltage = float(self._values.get("battery_voltage") or 48.0)
            charge = await self.set_native_mode(
                "charge",
                target_soc=100.0,
                charge_power_w=self.native_grid_charge_current_a * voltage,
            )
            charge_power = await self._check_power("charge", phase_s)
            checks["charge"] = {
                "ok": bool(charge.get("ok")) and await self._native_read(130) == 1 and charge_power["battery_power_w"] > 100,
                "readback_130": await self._native_read(130),
                "battery_power_w": charge_power["battery_power_w"],
            }
            await self.set_native_mode("normal")
            self._full_test_progress = "tou_discharge"
            now = datetime.now(UTC)
            tou = await self.set_tou_discharge(
                now,
                now + timedelta(seconds=max(60.0, phase_s)),
                self.native_max_discharge_current_a * voltage,
                self.native_tou_floor_soc,
            )
            tou_power = await self._check_power("discharge", phase_s)
            checks["tou_discharge"] = {
                "ok": bool(tou.get("ok")) and await self._native_read(142) == 0 and await self._native_read(154) > 0 and tou_power["battery_power_w"] < -100,
                "readback_142": await self._native_read(142),
                "readback_154": await self._native_read(154),
                "battery_power_w": tou_power["battery_power_w"],
            }
            self._full_test_progress = "restore"
            restored = await self.restore_native()
            final = {address: await self._native_read(address) for address in snapshot}
            checks["restore"] = {
                "ok": bool(restored.get("ok")) and all(final[address] == snapshot[address] for address in snapshot),
                "registers": final,
            }
        except Exception as exc:
            checks["error"] = {"ok": False, "message": str(exc)}
        finally:
            with contextlib.suppress(Exception):
                await self.restore_native()
            self._full_test_progress = "done"
            self._full_test_result = {
                "ok": all(bool(value.get("ok")) for value in checks.values()),
                "adapter_id": self.adapter_id,
                "profile": self.profile.id,
                "started_at": started.isoformat(),
                "finished_at": datetime.now(UTC).isoformat(),
                "checks": checks,
            }
            self._full_test_task = None

    async def start_full_test(self, phase_s: float = 6.0) -> dict[str, Any]:
        if not self.native_control_enabled:
            return {"ok": False, "message": "Native Deye-sturing is niet ingeschakeld"}
        if self._full_test_task is not None and not self._full_test_task.done():
            return {"ok": False, "message": "Er loopt al een volledige Deye-test"}
        if self._native_test_task is not None and not self._native_test_task.done():
            return {"ok": False, "message": "Er loopt al een losse Deye-test"}
        phase_s = max(2.0, min(30.0, float(phase_s)))
        self._full_test_result = None
        self._full_test_progress = "starting"
        self._full_test_task = asyncio.create_task(self._run_full_test(phase_s), name=f"deye-full-{self.adapter_id}")
        return {"ok": True, "phase_s": phase_s, "message": "Volledige Deye-sweep gestart"}

    async def start_native_test(self, mode: str, duration_s: float = 60.0) -> dict[str, Any]:
        if not self.native_control_enabled:
            return {"ok": False, "message": "Native Deye-sturing is niet ingeschakeld"}
        if mode not in ("charge", "discharge"):
            return {"ok": False, "message": "Testmodus moet charge of discharge zijn"}
        if self._native_test_task is not None and not self._native_test_task.done():
            return {"ok": False, "message": "Er loopt al een Deye-test"}
        duration_s = max(5.0, min(300.0, float(duration_s)))
        self._native_test_mode = mode
        self._native_test_result = None
        self._native_test_until = datetime.now(UTC) + timedelta(seconds=duration_s)
        self._native_test_task = asyncio.create_task(
            self._run_native_test(mode, duration_s),
            name=f"deye-test-{self.adapter_id}",
        )
        return {
            "ok": True,
            "mode": mode,
            "duration_s": duration_s,
            "message": f"Deye {mode}-test gestart voor {duration_s:.0f} seconden",
        }

    async def apply(self, command: ControlCommand) -> CommandResult:
        if command.action is CommandAction.SET_BATTERY_MODE:
            mode = {1: "normal", 2: "hold_discharge", 3: "charge", 4: "tou_discharge"}.get(int(command.value or 0))
            if mode is None:
                return self._result(command, ok=False, applied=False, message="Ongeldige Deye-batterijmodus")
            if mode == "tou_discharge":
                payload = command.payload or {}
                result = await self.set_tou_discharge(
                    parse_datetime(str(payload.get("start", ""))),
                    parse_datetime(str(payload.get("end", ""))),
                    float(payload.get("power_w", 0.0)),
                    float(payload.get("floor_soc", 0.0)),
                )
            else:
                result = await self.set_native_mode(
                    mode,
                    target_soc=(command.payload.get("target_soc") if command.payload else None),
                    charge_power_w=(command.payload.get("charge_power_w") if command.payload else None),
                )
            return self._result(
                command,
                ok=bool(result.get("ok")),
                applied=bool(result.get("ok")),
                message=str(result.get("message", mode)),
            )
        if (
            command.action is CommandAction.SET_POWER
            and abs(float(command.value or 0.0)) < 1e-9
            and self.native_control_enabled
        ):
            result = await self.set_native_mode("normal")
            return self._result(command, ok=bool(result.get("ok")), applied=bool(result.get("ok")), message="Deye normal")
        return self._result(
            command,
            ok=False,
            applied=False,
            message="Deye-profiel is read-only; gebruik SET_BATTERY_MODE voor native modi",
        )


    async def read_register_block(self, address: int, count: int) -> list[int]:
        if not 0 <= address <= 65535 or not 1 <= count <= 125:
            raise ValueError("ongeldig registerbereik")
        async with self._io_lock:
            return await self._transport.read_holding(address, count)

    async def _read_remote_register(self, address: int) -> int:
        return int((await self._transport.read_holding(address, 1))[0])

    async def _disable_remote(self) -> dict[str, Any]:
        errors: list[str] = []
        for _attempt in range(5):
            try:
                async with self._io_lock:
                    await self._transport.write_holding(1109, 1)
                    await asyncio.sleep(0.05)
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

    async def stop_remote_mode(self) -> dict[str, Any]:
        return await self._disable_remote()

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
                "read_only": not self.native_control_enabled,
                "native_control": {
                    "test_mode": self._native_test_mode,
                    "test_until": self._native_test_until.isoformat() if self._native_test_until else None,
                    "test_result": self._native_test_result,
                    "tou_signature": self._tou_signature,
                    "tou_snapshot": self._tou_snapshot,
                    "full_test_result": self._full_test_result,
                    "full_test_progress": self._full_test_progress,
                    "enabled": self.native_control_enabled,
                    "mode": self._native_mode,
                    "max_discharge_current_a": self.native_max_discharge_current_a,
                    "grid_charge_current_a": self.native_grid_charge_current_a,
                    "snapshot": self._native_snapshot,
                    "target_soc": self._native_target_soc,
                    "charge_current_a": self._native_charge_current_a,
                },
                "ct_as_grid_meter": self.ct_as_grid_meter,
                "inverter_limits": {
                    "grid_fuse_a": self.inverter_grid_fuse_a,
                    "grid_limit_a": self.inverter_grid_limit_a,
                    "load_fuse_a": self.inverter_load_fuse_a,
                    "load_limit_a": self.inverter_load_limit_a,
                    "load_phases": self.inverter_load_phases,
                },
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
