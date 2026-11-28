"""Alfen Eve-laadpaal via Modbus TCP, protocol zoals evcc/OpenEMS."""

from __future__ import annotations

import asyncio
import contextlib
import struct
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
from .transport import AlfenTcpTransport, AlfenTransportError

REG_VOLTAGES = 306
REG_CURRENTS = 320
REG_POWER = 344
REG_ENERGY = 374
REG_STATUS = 1201
REG_MAX_CURRENT = 1210
REG_PHASES = 1215


def _float32(registers: list[int]) -> float:
    if len(registers) < 2:
        raise ValueError("float32 verwacht twee registers")
    raw = struct.pack(">HH", registers[0] & 0xFFFF, registers[1] & 0xFFFF)
    return float(struct.unpack(">f", raw)[0])


def _float64(registers: list[int]) -> float:
    if len(registers) < 4:
        raise ValueError("float64 verwacht vier registers")
    raw = struct.pack(">HHHH", *(int(value) & 0xFFFF for value in registers[:4]))
    return float(struct.unpack(">d", raw)[0])


def _float32_registers(value: float) -> list[int]:
    raw = struct.pack(">f", float(value))
    return [int.from_bytes(raw[index : index + 2], "big") for index in range(0, 4, 2)]


class AlfenAdapter(Adapter):
    type = "alfen"

    def __init__(self, adapter_config: Any, assets: list[Any], tz: ZoneInfo = DEFAULT_TZ) -> None:
        super().__init__(adapter_config.id, adapter_config, assets, tz)
        opts = self.options
        self.host = str(opts.get("host", "")).strip()
        self.port = self._option_int(opts, "port", 502)
        self.unit_id = self._option_int(opts, "unit_id", 1)
        self.interval_s = max(1.0, self._option_float(opts, "interval_s", 2.0))
        self.timeout_s = max(2.0, self._option_float(opts, "timeout_s", 3.0))
        self.stale_after_s = max(self.interval_s * 3, self._option_float(opts, "stale_after_s", 10.0))
        self._transport = AlfenTcpTransport(self.host, self.port, self.unit_id, self.timeout_s)
        self._task: asyncio.Task[None] | None = None
        self._heartbeat: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._values: dict[str, Any] = {}
        self._raw: dict[str, list[int]] = {}
        self._last_ok: datetime | None = None
        self._enabled = False
        self._current_a = 6.0
        self._ev_asset = next((asset for asset in assets if asset.kind is AssetKind.EV_CHARGER), None)

    async def start(self) -> None:
        if not self.host:
            self._set_health(DeviceHealth.OFFLINE, "Alfen-host ontbreekt")
            self._warning("Alfen: host ontbreekt")
            return
        try:
            await self._transport.start()
        except (AlfenTransportError, OSError) as exc:
            self._set_health(DeviceHealth.OFFLINE, str(exc))
            self._warning(f"Alfen: {exc}")
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._poll_loop(), name=f"alfen-{self.adapter_id}")
        self._heartbeat = asyncio.create_task(self._heartbeat_loop(), name=f"alfen-heartbeat-{self.adapter_id}")
        self._set_health(DeviceHealth.UNKNOWN, "wacht op eerste meting")

    async def stop(self) -> None:
        self._stop.set()
        for task in (self._task, self._heartbeat):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._task = None
        self._heartbeat = None
        await self._transport.close()
        self._set_health(DeviceHealth.OFFLINE, "gestopt")

    async def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                voltages = await self._transport.read(REG_VOLTAGES, 6)
                currents = await self._transport.read(REG_CURRENTS, 6)
                power = await self._transport.read(REG_POWER, 2)
                energy = await self._transport.read(REG_ENERGY, 4)
                status = await self._transport.read(REG_STATUS, 5)
                max_current = await self._transport.read(REG_MAX_CURRENT, 2)
                phases = await self._transport.read(REG_PHASES, 1)
                status_text = bytes(
                    byte for value in status for byte in (value >> 8, value & 0xFF)
                ).replace(b"\x00", b" ").decode("ascii", errors="ignore").strip()
                self._raw = {
                    "voltages": voltages,
                    "currents": currents,
                    "power": power,
                    "energy": energy,
                    "status": status,
                    "max_current": max_current,
                    "phases": phases,
                }
                self._values = {
                    "voltages": [_float32(voltages[index : index + 2]) for index in (0, 2, 4)],
                    "currents": [_float32(currents[index : index + 2]) for index in (0, 2, 4)],
                    "power_w": _float32(power),
                    "energy_kwh": _float64(energy) / 1000.0,
                    "status": status_text,
                    "max_current_a": _float32(max_current),
                    "phases": int(phases[0]) if phases else 3,
                }
                self._enabled = float(self._values["max_current_a"]) > 0
                if float(self._values["max_current_a"]) > 0:
                    self._current_a = float(self._values["max_current_a"])
                self._last_ok = datetime.now(UTC)
                self._set_health(DeviceHealth.ONLINE, "Alfen online")
            except (AlfenTransportError, ValueError, IndexError) as exc:
                self._set_health(DeviceHealth.OFFLINE, str(exc))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_s)

    async def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=25.0)
            if self._stop.is_set():
                return
            current = self._current_a if self._enabled else 0.0
            with contextlib.suppress(AlfenTransportError):
                await self._transport.write(REG_MAX_CURRENT, _float32_registers(current))

    async def read(self) -> AdapterSnapshot:
        now = datetime.now(UTC)
        if self._last_ok is None or (now - self._last_ok).total_seconds() > self.stale_after_s:
            return self._make_snapshot(now, online=False)
        return self._make_snapshot(now, online=True)

    def _make_snapshot(self, now: datetime, *, online: bool) -> AdapterSnapshot:
        status = str(self._values.get("status", "")).upper() if online else ""
        first = status[:1]
        connected = first in ("B", "C")
        charging = first == "C" and float(self._values.get("power_w", 0.0)) > 50
        currents = self._values.get("currents", [0.0, 0.0, 0.0]) if online else [0.0, 0.0, 0.0]
        state = AssetState(
            asset_id=self._ev_asset.id if self._ev_asset else self.adapter_id,
            kind=AssetKind.EV_CHARGER,
            ts=now,
            online=online,
            power_w=float(self._values.get("power_w", 0.0)) if online else 0.0,
            current_a=max(currents) if currents else 0.0,
            phases=int(self._values.get("phases", 3)) if online else 3,
            health=DeviceHealth.ONLINE if online else DeviceHealth.OFFLINE,
            detail=f"Alfen {status or 'offline'}",
            extra={
                "connected": connected,
                "charging": charging,
                "status": status,
                "currents": currents,
                "voltages": self._values.get("voltages", []),
                "energy_kwh": self._values.get("energy_kwh"),
                "phases": self._values.get("phases", 3),
            },
        )
        return AdapterSnapshot(states=[state], warnings=[] if online else ["Alfen-meting is verouderd"])

    async def apply(self, command: ControlCommand) -> CommandResult:
        if self._last_ok is None or self.health() != DeviceHealth.ONLINE:
            return self._result(command, ok=False, applied=False, message="Alfen is niet online")
        try:
            if command.action is CommandAction.SET_CURRENT:
                current = max(0.0, min(32.0, float(command.value or 0.0)))
                await self._transport.write(REG_MAX_CURRENT, _float32_registers(current))
                self._current_a = current
                self._enabled = current > 0
            elif command.action is CommandAction.SET_ON_OFF:
                enabled = bool(command.value)
                current = self._current_a if enabled else 0.0
                await self._transport.write(REG_MAX_CURRENT, _float32_registers(current))
                self._enabled = enabled
            elif command.action is CommandAction.SET_PHASE_MODE:
                phases = 3 if int(float(command.value or 1)) >= 3 else 1
                await self._transport.write_single(REG_PHASES, phases)
            else:
                return self._result(command, ok=False, applied=False, message="Alfen ondersteunt deze actie niet")
        except (AlfenTransportError, ValueError) as exc:
            return self._result(command, ok=False, applied=False, message=str(exc))
        return self._result(command, ok=True, applied=True, message="Alfen-commando uitgevoerd")

    def diagnostics(self) -> dict[str, Any]:
        data = super().diagnostics()
        data.update({
            "plugin": "alfen",
            "host": self.host,
            "port": self.port,
            "last_read_at": self._last_ok.isoformat() if self._last_ok else None,
            "decoded": dict(self._values),
            "raw": dict(self._raw),
        })
        return data
