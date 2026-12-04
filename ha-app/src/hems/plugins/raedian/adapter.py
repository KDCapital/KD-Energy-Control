"""Raedian NEO/NEX laadpaal via het lokale Modbus-protocol (evcc-compatibel)."""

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
)
from ...core.timeutil import DEFAULT_TZ, UTC
from .transport import RaedianTransportError, SerialTransport, TcpTransport

REG_STATUS = 0x800C
REG_CURRENTS = 0x8010
REG_VOLTAGES = 0x8016
REG_POWER = 0x801C
REG_ENERGY = 0x801E
REG_MAX_CURRENT = 0x8100
REG_PHASES = 0x8102
REG_START_STOP = 0x8105

STATUS_LABELS = {
    0x00: "idle",
    0x01: "plugged_in_pending_auth",
    0x02: "plugged_in_ready",
    0x03: "vehicle_ready",
    0x04: "charging",
}


def _u32(registers: list[int]) -> int:
    if len(registers) < 2:
        raise ValueError("uint32 verwacht twee registers")
    return (int(registers[0]) << 16) | int(registers[1])


def _u32_registers(value: int) -> list[int]:
    value = max(0, min(0xFFFFFFFF, int(value)))
    return [(value >> 16) & 0xFFFF, value & 0xFFFF]


class RaedianAdapter(Adapter):
    type = "raedian"

    def __init__(self, adapter_config: Any, assets: list[Any], tz: ZoneInfo = DEFAULT_TZ) -> None:
        super().__init__(adapter_config.id, adapter_config, assets, tz)
        opts = self.options
        self.transport_name = str(opts.get("transport", "tcpip")).strip() or "tcpip"
        self.host = str(opts.get("host", "")).strip()
        self.port = self._option_int(opts, "port", 502)
        self.unit_id = self._option_int(opts, "unit_id", 1)
        self.device = str(opts.get("device", "")).strip()
        self.baudrate = self._option_int(opts, "baudrate", 9600)
        self.bytesize = self._option_int(opts, "bytesize", 8)
        self.parity = str(opts.get("parity", "N")).strip() or "N"
        self.stopbits = self._option_int(opts, "stopbits", 1)
        self.interval_s = max(1.0, self._option_float(opts, "interval_s", 2.0))
        self.timeout_s = max(2.0, self._option_float(opts, "timeout_s", 3.0))
        self.stale_after_s = max(self.interval_s * 3, self._option_float(opts, "stale_after_s", 10.0))
        self._transport = self._build_transport()
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._values: dict[str, Any] = {}
        self._raw: dict[str, list[int]] = {}
        self._last_ok: datetime | None = None
        self._last_error = ""
        self._current_ma = 6000
        self._enabled = False
        self._session_id: str | None = None
        self._session_start_kwh: float | None = None
        self._session_last_emit = 0.0
        self.mid_meter = str(opts.get("mid_meter", "true")).strip().lower() not in (
            "false", "0", "no", "off"
        )
        self._ev_asset = next((asset for asset in assets if asset.kind is AssetKind.EV_CHARGER), None)

    def _build_transport(self) -> TcpTransport | SerialTransport:
        if self.transport_name == "rs485":
            return SerialTransport(
                self.device,
                baudrate=self.baudrate,
                unit_id=self.unit_id,
                bytesize=self.bytesize,
                parity=self.parity,
                stopbits=self.stopbits,
                timeout_s=self.timeout_s,
            )
        return TcpTransport(
            self.host,
            self.port,
            self.unit_id,
            self.timeout_s,
            rtu=self.transport_name == "rtu_tcp",
        )

    async def start(self) -> None:
        if self.transport_name == "rs485" and not self.device:
            self._set_health(DeviceHealth.OFFLINE, "RS485-apparaat ontbreekt")
            self._warning("Raedian: RS485-apparaat ontbreekt")
            return
        if self.transport_name != "rs485" and not self.host:
            self._set_health(DeviceHealth.OFFLINE, "Raedian-host ontbreekt")
            self._warning("Raedian: host ontbreekt")
            return
        try:
            await self._transport.start()
        except (RaedianTransportError, OSError) as exc:
            self._set_health(DeviceHealth.OFFLINE, str(exc))
            self._warning(f"Raedian: {exc}")
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._poll_loop(), name=f"raedian-{self.adapter_id}")
        self._set_health(DeviceHealth.UNKNOWN, "wacht op eerste meting")

    async def stop(self) -> None:
        if self._session_id is not None:
            energy = float(self._values.get("energy_kwh", 0.0) or 0.0)
            self._emit(
                "ev_session_stopped",
                self._ev_asset.id if self._ev_asset else self.adapter_id,
                {
                    "session_id": self._session_id,
                    "meter_stop_kwh": energy,
                    "energy_kwh": max(0.0, energy - (self._session_start_kwh or energy)),
                    "reason": "adapter_stop",
                },
            )
            self._session_id = None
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
                status = await self._transport.read(REG_STATUS, 2)
                power = await self._transport.read(REG_POWER, 2)
                energy = await self._transport.read(REG_ENERGY, 2)
                currents = await self._transport.read(REG_CURRENTS, 6)
                voltages = await self._transport.read(REG_VOLTAGES, 6)
                self._raw = {
                    "status": status,
                    "power": power,
                    "energy": energy,
                    "currents": currents,
                    "voltages": voltages,
                }
                current_values = [_u32(currents[index : index + 2]) / 1000.0 for index in (0, 2, 4)]
                voltage_values = [_u32(voltages[index : index + 2]) / 10.0 for index in (0, 2, 4)]
                status_byte = ((status[1] >> 8) & 0xFF) if len(status) >= 2 else 0
                self._values = {
                    "status_code": status_byte & 0x7F,
                    "status_flag": bool(status_byte & 0x80),
                    "power_w": float(_u32(power)),
                    "energy_kwh": float(_u32(energy)) / 1000.0,
                    "currents": current_values,
                    "voltages": voltage_values,
                    "phases": 3 if any(value > 0.1 for value in current_values[1:]) else 1,
                }
                self._last_ok = datetime.now(UTC)
                self._set_health(DeviceHealth.ONLINE, "Raedian online")
                self._update_session(
                    int(self._values.get("status_code", 0)),
                    float(self._values.get("power_w", 0.0)),
                    current_values,
                )
            except (RaedianTransportError, ValueError, IndexError) as exc:
                self._last_error = str(exc)
                self._set_health(DeviceHealth.OFFLINE, str(exc))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_s)

    def _update_session(self, status_code: int, power_w: float, currents: list[float]) -> None:
        """Maak en bewaak een laadsessie zonder OCPP-transacties.

        De RAEDIAN-adapter leest alleen Modbus-registers. Zonder deze vertaling
        zou het grootboek nooit een actieve sessie zien, ook al laadt de auto.
        """
        asset_id = self._ev_asset.id if self._ev_asset else self.adapter_id
        # Alleen 0x00 betekent idle/losgekoppeld. Overige statuscodes
        # (bijvoorbeeld pauze, afgerond of een onbekende code) betekenen nog
        # steeds dat de stekker in de auto zit; de sessie mag dan niet splitsen.
        connected = status_code != 0x00
        energy = float(self._values.get("energy_kwh", 0.0) or 0.0)
        now = datetime.now(UTC)
        if connected and self._session_id is None:
            self._session_id = f"raedian-{asset_id}-{int(now.timestamp() * 1000)}"
            self._session_start_kwh = energy
            self._session_last_emit = 0.0
            self._emit(
                "ev_session_started",
                asset_id,
                {
                    "session_id": self._session_id,
                    "asset_id": asset_id,
                    "meter_start_kwh": round(energy, 6),
                    "meter_source": "raedian_mid" if self.mid_meter else "raedian_meter",
                    "tag": "",
                    "vehicle": "",
                },
                now,
            )
        elif connected and self._session_id is not None:
            if now.timestamp() - self._session_last_emit >= 30.0:
                self._session_last_emit = now.timestamp()
                self._emit(
                    "ev_meter",
                    asset_id,
                    {
                        "session_id": self._session_id,
                        "meter_kwh": round(energy, 6),
                        "energy_kwh": round(max(0.0, energy - (self._session_start_kwh or energy)), 6),
                        "power_w": round(power_w, 1),
                        "current_a": max(currents) if currents else 0.0,
                        "source": "raedian",
                    },
                    now,
                )
        elif not connected and self._session_id is not None:
            self._emit(
                "ev_session_stopped",
                asset_id,
                {
                    "session_id": self._session_id,
                    "meter_stop_kwh": round(energy, 6),
                    "energy_kwh": round(max(0.0, energy - (self._session_start_kwh or energy)), 6),
                    "reason": "unplugged",
                },
                now,
            )
            self._session_id = None
            self._session_start_kwh = None
            self._session_last_emit = 0.0

    async def read(self) -> AdapterSnapshot:
        now = datetime.now(UTC)
        if self._last_ok is None or (now - self._last_ok).total_seconds() > self.stale_after_s:
            warning = "nog geen Raedian-meting" if self._last_ok is None else "Raedian-meting is verouderd"
            return self._make_snapshot(now, online=False, warnings=[warning])
        return self._make_snapshot(now, online=True, warnings=[])

    def _make_snapshot(self, now: datetime, *, online: bool, warnings: list[str]) -> AdapterSnapshot:
        status_code = int(self._values.get("status_code", 0))
        power = float(self._values.get("power_w", 0.0)) if online else 0.0
        currents = self._values.get("currents", [0.0, 0.0, 0.0]) if online else [0.0, 0.0, 0.0]
        connected = status_code != 0x00
        charging = status_code == 0x04 or (status_code == 0x03 and power > 50)
        state = AssetState(
            asset_id=self._ev_asset.id if self._ev_asset else self.adapter_id,
            kind=AssetKind.EV_CHARGER,
            ts=now,
            online=online,
            power_w=power,
            current_a=max(currents) if currents else 0.0,
            phases=int(self._values.get("phases", 1)),
            health=DeviceHealth.ONLINE if online else DeviceHealth.OFFLINE,
            detail=f"Raedian {STATUS_LABELS.get(status_code, 'unknown')}",
            extra={
                "connected": connected if online else False,
                "charging": charging if online else False,
                "status_code": status_code,
                "status_label": STATUS_LABELS.get(status_code, "unknown"),
                "currents": currents,
                "voltages": self._values.get("voltages", []),
                "energy_kwh": self._values.get("energy_kwh"),
                "phases": self._values.get("phases", 1),
            },
        )
        return AdapterSnapshot(states=[state], warnings=warnings)

    async def apply(self, command: ControlCommand) -> CommandResult:
        if not self._started_ok():
            return self._result(command, ok=False, applied=False, message="Raedian is niet online")
        try:
            if command.action is CommandAction.SET_CURRENT:
                current = max(0.0, float(command.value or 0.0))
                await self._transport.write(REG_MAX_CURRENT, _u32_registers(int(current * 1000)))
                self._current_ma = int(current * 1000)
                self._enabled = current > 0
            elif command.action is CommandAction.SET_ON_OFF:
                enabled = bool(command.value)
                current = self._current_ma if enabled else 0
                await self._transport.write(REG_MAX_CURRENT, _u32_registers(current))
                self._enabled = enabled
            elif command.action is CommandAction.SET_PHASE_MODE:
                phases = int(float(command.value or 1))
                await self._transport.write_single(REG_PHASES, 2 if phases >= 3 else 1)
            elif command.action is CommandAction.SET_CHARGING_PROFILE:
                current = max(0.0, float((command.payload or {}).get("max_current_a", 0.0)))
                await self._transport.write(REG_MAX_CURRENT, _u32_registers(int(current * 1000)))
                self._current_ma = int(current * 1000)
            else:
                return self._result(command, ok=False, applied=False, message="Raedian ondersteunt deze actie niet")
        except (RaedianTransportError, ValueError) as exc:
            return self._result(command, ok=False, applied=False, message=str(exc))
        return self._result(command, ok=True, applied=True, message="Raedian-commando uitgevoerd")

    def _started_ok(self) -> bool:
        return self._last_ok is not None and self.health() == DeviceHealth.ONLINE

    def diagnostics(self) -> dict[str, Any]:
        data = super().diagnostics()
        data.update({
            "plugin": "raedian",
            "transport": self.transport_name,
            "host": self.host,
            "port": self.port,
            "device": self.device,
            "last_read_at": self._last_ok.isoformat() if self._last_ok else None,
            "decoded": dict(self._values),
            "raw": dict(self._raw),
        })
        return data
