"""Native Deye batterijcontroller.

De controller kent alleen de bewezen native modi en TOU. Er is bewust geen
Remote-Mode-pad meer: dat bleek firmware-afhankelijk en slecht voorspelbaar.

Alle writes worden teruggelezen. Een snapshot van de oorspronkelijke registers
wordt bij de eerste write gemaakt en bij ``self_consumption`` of ``restore``
teruggezet.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ...core.timeutil import UTC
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
        max_charge_current_a: float,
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
        self.max_charge_current_a = max(1.0, float(max_charge_current_a))
        self.grid_charge_current_a = max(1.0, float(grid_charge_current_a))
        self.tou_floor_soc = max(0.0, min(100.0, float(tou_floor_soc)))
        self.tou_power_scale = max(1, int(tou_power_scale))
        self.enabled = bool(enabled)
        self.profile_id = profile_id
        self.profile_read_only = bool(profile_read_only)
        self.adapter_id = adapter_id

        self._lock = lock or asyncio.Lock()
        self._snapshot: dict[int, int] | None = None
        self._mode = "self_consumption" if self.enabled else "read_only"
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

    def _active_tou_slot(self) -> tuple[int, int]:
        """Geef (slotindex, lokale HHMM) voor het nu actieve TOU-venster."""
        now = datetime.now(self.tz)
        now_hhmm = now.hour * 100 + now.minute
        times = []
        for index in range(6):
            value = int((self._snapshot or {}).get(148 + index, 0) or 0)
            if 0 <= value <= 2359:
                times.append((index, value))
        if not times:
            return 0, now_hhmm
        valid = [(index, value) for index, value in times if value > 0]
        if not valid:
            return 0, now_hhmm
        before = [(index, value) for index, value in valid if value <= now_hhmm]
        if before:
            return max(before, key=lambda item: item[1])
        return max(valid, key=lambda item: item[1])

    async def _write_slot(self, index: int, *, power_w: float, soc: float, flag: int) -> None:
        await self._write(154 + index, max(0, round(float(power_w) / self.tou_power_scale)))
        await self._write(166 + index, max(0, min(100, round(float(soc)))))
        await self._write(172 + index, int(flag))

    async def set_mode(
        self,
        mode: str,
        *,
        target_soc: float | None = None,
        charge_power_w: float | None = None,
        floor_soc: float | None = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"ok": False, "message": "Native Deye-sturing is niet ingeschakeld"}
        allowed = ("self_consumption", "hold", "max_charge", "charge", "max_discharge", "discharge")
        if mode not in allowed:
            return {"ok": False, "message": f"Onbekende Deye-modus {mode}"}
        async with self._lock:
            await self.snapshot()
            self._target_soc = None
            self._charge_current_a = None
            try:
                voltage = float(self.values().get("battery_voltage") or 48.0)
                current_soc = float(self.values().get("battery_soc") or 50.0)
                slot, now_hhmm = self._active_tou_slot()
                if mode == "self_consumption":
                    await self._apply_self_consumption()
                elif mode == "hold":
                    await self._write(142, 2)
                    await self._write(141, 1)
                    await self._write(145, 1)
                    await self._write(130, 0)
                    await self._write(146, 255)
                    await self._write(109, 0)
                    await self._zero_tou_power()
                    await self._write(154 + slot, 0)
                    await self._write(172 + slot, 0)
                    self._target_soc = current_soc
                elif mode in ("max_charge", "charge"):
                    max_power = (self.max_charge_current_a if mode == "max_charge" else self.grid_charge_current_a) * voltage
                    power = max_power if charge_power_w is None else max(0.0, float(charge_power_w))
                    current = max(0.0, min(self.max_charge_current_a, power / max(voltage, 1.0)))
                    soc = 100.0 if target_soc is None else max(0.0, min(100.0, float(target_soc)))
                    await self._write(142, 2)
                    await self._write(141, 1)
                    await self._write(145, 1)
                    await self._write(108, round(self.max_charge_current_a))
                    await self._write(128, round(current))
                    await self._write(127, round(soc))
                    await self._write(130, 1)
                    await self._write(146, 255)
                    await self._write_slot(slot, power_w=power, soc=soc, flag=1)
                    self._target_soc = soc
                    self._charge_current_a = current
                else:
                    max_power = self.max_discharge_current_a * voltage
                    power = max_power if (mode == "max_discharge" or charge_power_w is None) else max(0.0, float(charge_power_w))
                    floor = self.tou_floor_soc if floor_soc is None else max(0.0, min(100.0, float(floor_soc)))
                    if (self._snapshot or {}).get(148, 0) in (0, None):
                        await self._write(148 + slot, now_hhmm)
                    await self._write(142, 2)  # Zero Export to CT: laat TOU-ontlading toe
                    await self._write(141, 1)
                    await self._write(145, 1)
                    await self._write(130, 0)
                    await self._write(146, 255)
                    await self._write(109, round(self.max_discharge_current_a))
                    await self._zero_tou_power()
                    await self._write_slot(slot, power_w=power, soc=floor, flag=34)  # Sell/ontladen
                    self._target_soc = floor
                self._mode = mode
                self._tou_signature = None
            except Exception as exc:
                self._mode = "error"
                return {"ok": False, "message": f"Deye modus {mode} mislukt: {exc}"}
        return {
            "ok": True,
            "mode": mode,
            "target_soc": self._target_soc,
            "charge_current_a": self._charge_current_a,
        }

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
            self._mode = "self_consumption"
            self._target_soc = None
            self._charge_current_a = None
            self._tou_signature = None
        return {"ok": not errors, "mode": "self_consumption", "errors": errors}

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
            voltage = float(self.values().get("battery_voltage") or 48.0)
            requested_power: float | None = None
            if mode == "self_consumption":
                applied = await self.set_mode("self_consumption")
            elif mode == "hold":
                applied = await self.set_mode("hold")
            elif mode == "max_charge":
                requested_power = self.max_charge_current_a * voltage
                applied = await self.set_mode("max_charge", target_soc=target_soc or 100.0)
            elif mode == "charge":
                requested_power = power_w if power_w is not None else self.grid_charge_current_a * voltage
                applied = await self.set_mode("charge", target_soc=target_soc or 100.0, charge_power_w=requested_power)
            elif mode == "max_discharge":
                requested_power = self.max_discharge_current_a * voltage
                applied = await self.set_mode("max_discharge", floor_soc=floor_soc)
            elif mode == "discharge":
                requested_power = power_w if power_w is not None else self.max_discharge_current_a * voltage
                applied = await self.set_mode("discharge", charge_power_w=requested_power, floor_soc=floor_soc)
            else:
                raise DeyeTransportError(f"Onbekende testmodus {mode}")
            result["checks"]["apply"] = applied
            if not applied.get("ok"):
                raise DeyeTransportError(str(applied.get("message", "toepassen mislukt")))
            result["checks"]["registers"] = {
                "109": await self._read(109),
                "127": await self._read(127),
                "128": await self._read(128),
                "130": await self._read(130),
                "142": await self._read(142),
                "146": await self._read(146),
                "154": await self._read(154),
                "166": await self._read(166),
                "172": await self._read(172),
            }
            measure_mode = "charge" if mode in ("max_charge", "charge") else "discharge" if mode in ("max_discharge", "discharge") else "hold"
            self._test_progress = f"{mode}: meten"
            measured = await self.wait_power(measure_mode, duration_s, requested_power)
            result["checks"]["measurement"] = measured
            result["checks"]["requested_power_w"] = requested_power
            if mode == "self_consumption":
                result["ok"] = bool(applied.get("ok"))
            elif mode == "hold":
                result["ok"] = bool(applied.get("ok")) and await self._read(109) == 0 and measured["battery_power_w"] > -100
            elif mode in ("max_charge", "charge"):
                result["ok"] = bool(applied.get("ok")) and await self._read(130) == 1 and measured["battery_power_w"] > (measured.get("threshold_w") or 100)
            else:
                result["ok"] = bool(applied.get("ok")) and await self._read(142) == 0 and measured["battery_power_w"] < -(measured.get("threshold_w") or 100)
            result["message"] = f"{mode}-test {'geslaagd' if result['ok'] else 'geen verwacht vermogen of readback'}"
        except asyncio.CancelledError:
            result["message"] = f"{mode}-test geannuleerd"
            raise
        except Exception as exc:
            result["message"] = f"{mode}-test mislukt: {exc}"
        finally:
            self._test_progress = "self_consumption"
            with contextlib.suppress(Exception):
                await self.set_mode("self_consumption")
            with contextlib.suppress(Exception):
                await asyncio.sleep(6.0)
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
        if mode not in ("self_consumption", "hold", "max_charge", "charge", "max_discharge", "discharge"):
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
