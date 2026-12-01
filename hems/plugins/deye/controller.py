"""Native Deye batterijcontroller.

De controller kent alleen de bewezen native modi en TOU. Er is bewust geen
Remote-Mode-pad meer: dat bleek firmware-afhankelijk en slecht voorspelbaar.

Alle writes worden teruggelezen. Een snapshot van de oorspronkelijke registers
wordt bij de eerste write gemaakt en bij ``normal`` of ``restore`` teruggezet.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ...core.timeutil import UTC, ensure_utc
from .transports import DeyeTransport, DeyeTransportError

logger = logging.getLogger(__name__)

# Instellingen die de controller mag wijzigen. 148-177 is het TOU-blok.
SNAPSHOT_REGISTERS = (
    108,
    109,
    127,
    128,
    130,
    141,
    142,
    145,
    146,
    172,
    *range(148, 154),
    *range(154, 160),
    *range(166, 172),
    *range(173, 178),
)
TOU_REGISTERS = (*range(148, 154), *range(154, 160), *range(166, 172), *range(172, 178))


class DeyeBatteryController:
    def __init__(
        self,
        *,
        transport: DeyeTransport,
        values: Callable[[], dict[str, float]],
        rated_power_w: int,
        tz: ZoneInfo,
        max_discharge_current_a: float,
        grid_charge_current_a: float,
        tou_floor_soc: float,
        tou_power_scale: int = 1,
        enabled: bool = False,
        profile_id: str = "",
        profile_read_only: bool = True,
        adapter_id: str = "",
        lock: asyncio.Lock | None = None,
    ) -> None:
        self.transport = transport
        self.values = values
        self.rated_power_w = max(1, int(rated_power_w))
        self.tz = tz
        self.max_discharge_current_a = max(1.0, float(max_discharge_current_a))
        self.grid_charge_current_a = max(1.0, float(grid_charge_current_a))
        self.tou_floor_soc = max(0.0, min(100.0, float(tou_floor_soc)))
        self.tou_power_scale = max(1, int(tou_power_scale))
        self.enabled = bool(enabled)
        self.profile_id = profile_id
        self.profile_read_only = bool(profile_read_only)
        self.adapter_id = adapter_id

        self._lock = lock or asyncio.Lock()
        self._snapshot: dict[int, int] | None = None
        self._mode = "normal" if self.enabled else "read_only"
        self._target_soc: float | None = None
        self._charge_current_a: float | None = None
        self._tou_signature: tuple[Any, ...] | None = None
        self._test_task: asyncio.Task[None] | None = None
        self._test_progress = "idle"
        self._test_result: dict[str, Any] | None = None

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def supports_native_battery_mode(self) -> bool:
        return self.enabled

    async def _read(self, address: int) -> int:
        return int((await self.transport.read_holding(address, 1))[0])

    async def _write(self, address: int, value: int) -> None:
        await self.transport.write_holding(address, value)
        await asyncio.sleep(0.05)
        actual = await self._read(address)
        if actual != value:
            raise DeyeTransportError(f"register {address} readback {actual} != {value}")

    async def snapshot(self) -> dict[int, int]:
        if self._snapshot is None:
            self._snapshot = {address: await self._read(address) for address in SNAPSHOT_REGISTERS}
        return dict(self._snapshot)

    async def release_legacy_remote(self) -> dict[str, Any]:
        """Eenmalige compatibiliteitsstop voor een Remote Mode uit oudere versies."""
        errors: list[str] = []
        for address, value in ((1109, 0), (1100, 0), (1101, 65535)):
            try:
                await self._write(address, value)
            except Exception as exc:
                errors.append(f"{address}: {exc}")
        return {"ok": not errors, "errors": errors}

    async def _zero_tou_power(self) -> None:
        for address in range(154, 160):
            await self._write(address, 0)

    async def _apply_self_consumption(self) -> None:
        """Zet de Deye terug naar native self-consumption zonder TOU-ontlading."""
        await self._write(142, 2)  # Zero export to CT / self-consumption
        await self._write(141, 1)  # Load first
        await self._write(145, 1)  # Solar sell enabled
        await self._write(130, 0)  # Grid charging off
        await self._write(146, 0)  # TOU off
        await self._zero_tou_power()
        if self._snapshot and 172 in self._snapshot:
            await self._write(172, self._snapshot[172])
        await self._write(109, round(self.max_discharge_current_a))

    async def set_mode(
        self,
        mode: str,
        *,
        target_soc: float | None = None,
        charge_power_w: float | None = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"ok": False, "message": "Native Deye-sturing is niet ingeschakeld"}
        if mode not in ("normal", "hold_discharge", "charge"):
            return {"ok": False, "message": f"Onbekende Deye-modus {mode}"}
        async with self._lock:
            await self.snapshot()
            try:
                if mode == "normal":
                    await self._apply_self_consumption()
                    self._target_soc = None
                    self._charge_current_a = None
                    self._tou_signature = None
                elif mode == "hold_discharge":
                    await self._write(109, 0)
                    await self._zero_tou_power()
                else:
                    voltage = float(self.values().get("battery_voltage") or 48.0)
                    requested = (float(charge_power_w or 0.0) / max(voltage, 1.0)) if charge_power_w else self.grid_charge_current_a
                    current = max(0.0, min(self.grid_charge_current_a, requested))
                    soc = target_soc if target_soc is not None else (self.values().get("battery_soc") or 100.0)
                    # TOU wordt tijdens charge uitgeschakeld; de bestaande
                    # TOU-power blijft ongemoeid en wordt via de snapshot hersteld.
                    await self._write(128, round(current))
                    await self._write(127, round(max(0.0, min(100.0, float(soc)))))
                    await self._write(146, 0)
                    await self._write(172, 1)  # grid charge enable for TOU slot 1
                    await self._write(130, 1)
                    self._target_soc = float(soc)
                    self._charge_current_a = current
                self._mode = mode
            except Exception as exc:
                self._mode = "error"
                return {"ok": False, "message": f"Deye native mode {mode} mislukt: {exc}"}
        return {"ok": True, "mode": mode, "target_soc": self._target_soc, "charge_current_a": self._charge_current_a}

    async def set_tou_discharge(
        self,
        start: datetime,
        end: datetime,
        power_w: float,
        floor_soc: float | None = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"ok": False, "message": "Native Deye-sturing is niet ingeschakeld"}
        start = ensure_utc(start)
        end = ensure_utc(end)
        local_start = start.astimezone(self.tz)
        local_end = end.astimezone(self.tz)
        start_hhmm = local_start.hour * 100 + (local_start.minute // 5) * 5
        end_hhmm = local_end.hour * 100 + (local_end.minute // 5) * 5
        if end_hhmm <= start_hhmm:
            end_hhmm = 2355
        floor = max(0.0, min(100.0, float(floor_soc if floor_soc is not None else self.tou_floor_soc)))
        power = max(0.0, float(power_w)) / self.tou_power_scale
        signature = (start_hhmm, end_hhmm, round(power), round(floor))
        if signature == self._tou_signature:
            return {"ok": True, "mode": "tou_discharge", "unchanged": True}
        async with self._lock:
            await self.snapshot()
            try:
                await self._write(142, 0)  # Selling First / Export First
                await self._write(146, 255)
                times = (start_hhmm, end_hhmm, end_hhmm, end_hhmm, end_hhmm, end_hhmm)
                for index in range(6):
                    await self._write(148 + index, times[index])
                    await self._write(154 + index, round(power) if index == 0 else 0)
                    await self._write(166 + index, round(floor))
                    await self._write(172 + index, 0)
                self._tou_signature = signature
                self._mode = "tou_discharge"
            except Exception as exc:
                self._mode = "error"
                return {"ok": False, "message": f"Deye TOU-ontlading mislukt: {exc}"}
        return {"ok": True, "mode": "tou_discharge", "start": f"{start_hhmm:04d}", "end": f"{end_hhmm:04d}", "power_w": round(power * self.tou_power_scale), "floor_soc": floor}

    async def restore(self) -> dict[str, Any]:
        if self._snapshot is None:
            return {"ok": False, "message": "Geen Deye-snapshot om te herstellen"}
        async with self._lock:
            errors: list[str] = []
            for address, value in self._snapshot.items():
                try:
                    await self._write(address, value)
                except Exception as exc:
                    errors.append(f"{address}: {exc}")
            self._mode = "normal"
            self._target_soc = None
            self._charge_current_a = None
            self._tou_signature = None
        return {"ok": not errors, "mode": "normal", "errors": errors}

    async def status(self) -> dict[str, Any]:
        async with self._lock:
            values = {address: await self._read(address) for address in (109, 127, 128, 130, 142, 146, 154, 166)}
        return {
            "enabled": self.enabled,
            "mode": self._mode,
            "snapshot": dict(self._snapshot or {}),
            "values": values,
            "target_soc": self._target_soc,
            "charge_current_a": self._charge_current_a,
            "test_progress": self._test_progress,
            "test_result": self._test_result,
        }

    async def wait_power(self, mode: str, seconds: float, target_w: float | None = None) -> dict[str, Any]:
        deadline = asyncio.get_running_loop().time() + max(2.0, seconds)
        threshold = max(100.0, (target_w or 0.0) * 0.5)
        while True:
            power = float(self.values().get("battery_power") or 0.0)
            if mode == "charge":
                ok = power > threshold
            elif mode == "discharge":
                ok = power < -threshold
            elif mode == "hold":
                ok = power > -100.0
            else:
                ok = True
            if ok or asyncio.get_running_loop().time() >= deadline:
                return {"ok": ok, "battery_power_w": power, "expected": mode, "threshold_w": threshold}
            await asyncio.sleep(1.0)

    async def cancel_tests(self) -> None:
        if self._test_task is not None:
            self._test_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._test_task
            self._test_task = None

    async def run_mode_test(
        self,
        mode: str,
        *,
        duration_s: float = 30.0,
        power_w: float | None = None,
        target_soc: float | None = None,
        floor_soc: float | None = None,
    ) -> None:
        result: dict[str, Any] = {
            "ok": False,
            "mode": mode,
            "started_at": datetime.now(UTC).isoformat(),
            "finished_at": None,
            "checks": {},
        }
        duration_s = max(5.0, min(300.0, float(duration_s)))
        try:
            self._test_progress = f"{mode}: setup"
            if mode == "normal":
                applied = await self.set_mode("normal")
            elif mode == "hold_discharge":
                applied = await self.set_mode("hold_discharge")
            elif mode == "charge":
                voltage = float(self.values().get("battery_voltage") or 48.0)
                applied = await self.set_mode(
                    "charge",
                    target_soc=target_soc if target_soc is not None else 100.0,
                    charge_power_w=power_w if power_w is not None else self.grid_charge_current_a * voltage,
                )
            elif mode == "tou_discharge":
                now = datetime.now(UTC)
                applied = await self.set_tou_discharge(
                    now,
                    now + timedelta(seconds=duration_s),
                    power_w if power_w is not None else self.max_discharge_current_a * float(self.values().get("battery_voltage") or 48.0),
                    floor_soc,
                )
            else:
                raise DeyeTransportError(f"Onbekende testmodus {mode}")
            result["checks"]["apply"] = applied
            if not applied.get("ok"):
                raise DeyeTransportError(str(applied.get("message", "toepassen mislukt")))
            requested_power = None
            if mode == "charge":
                requested_power = power_w if power_w is not None else self.grid_charge_current_a * float(self.values().get("battery_voltage") or 48.0)
            elif mode == "tou_discharge":
                requested_power = power_w if power_w is not None else self.max_discharge_current_a * float(self.values().get("battery_voltage") or 48.0)
            self._test_progress = f"{mode}: meten"
            measured = await self.wait_power(
                "charge" if mode == "charge" else "discharge" if mode == "tou_discharge" else "hold",
                duration_s,
                requested_power,
            )
            result["checks"]["measurement"] = measured
            result["checks"]["requested_power_w"] = requested_power
            if mode == "normal":
                result["ok"] = bool(applied.get("ok"))
            elif mode == "hold_discharge":
                result["ok"] = bool(applied.get("ok")) and await self._read(109) == 0 and measured["battery_power_w"] > -100
            elif mode == "charge":
                threshold = max(100.0, (requested_power or 0.0) * 0.5)
                result["ok"] = bool(applied.get("ok")) and await self._read(130) == 1 and await self._read(172) & 1 == 1 and measured["battery_power_w"] > threshold
            else:
                threshold = max(100.0, (requested_power or 0.0) * 0.5)
                result["ok"] = bool(applied.get("ok")) and await self._read(142) == 0 and await self._read(154) > 0 and measured["battery_power_w"] < -threshold
            result["message"] = f"{mode}-test {'geslaagd' if result['ok'] else 'geen verwacht vermogen of readback'}"
        except asyncio.CancelledError:
            result["message"] = f"{mode}-test geannuleerd"
            raise
        except Exception as exc:
            result["message"] = f"{mode}-test mislukt: {exc}"
        finally:
            self._test_progress = "self_consumption"
            with contextlib.suppress(Exception):
                await self._apply_self_consumption()
            with contextlib.suppress(Exception):
                await asyncio.sleep(2.0)
                result["checks"]["self_consumption"] = {
                    "battery_power_w": float(self.values().get("battery_power") or 0.0),
                }
            result["finished_at"] = datetime.now(UTC).isoformat()
            self._test_progress = "done"
            self._test_result = result
            self._test_task = None

    async def start_mode_test(
        self,
        mode: str,
        *,
        duration_s: float = 30.0,
        power_w: float | None = None,
        target_soc: float | None = None,
        floor_soc: float | None = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"ok": False, "message": "Native Deye-sturing is niet ingeschakeld"}
        if mode not in ("normal", "hold_discharge", "charge", "tou_discharge"):
            return {"ok": False, "message": "Onbekende testmodus"}
        if self._test_task is not None and not self._test_task.done():
            return {"ok": False, "message": "Er loopt al een Deye-test"}
        self._test_result = None
        self._test_progress = "starting"
        self._test_task = asyncio.create_task(
            self.run_mode_test(mode, duration_s=duration_s, power_w=power_w, target_soc=target_soc, floor_soc=floor_soc),
            name=f"deye-test-{mode}",
        )
        return {"ok": True, "mode": mode, "duration_s": duration_s, "message": f"{mode}-test gestart"}
