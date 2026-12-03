"""Remote-Mode-controller voor Deye hybride omvormers.

De controller vertaalt het EMS-``SET_POWER`` (+ laden, - ontladen, 0 = hold)
naar de Deye-registers 1100/1101/1104/1105/1109/1110. Hij bewaakt:

* de write-whitelist en de schrijfvolgorde;
* de watchdog en de heartbeat;
* de SOC- en vermogensgrenzen;
* een gesloten laadlimiter die netimport voorkomt (zero export);
* de effectiviteit: als de omvormer niet volgt, gaat hij naar ``DEGRADED``.

Er worden geen persistente Deye-registers geschreven. ``release()`` zet alleen
1109 op 0 en 1100 op 0; de lokale werkmodus blijft ongemoeid.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from ...core.domain import ControlSource
from ...core.timeutil import UTC
from .identity import DeyeIdentity
from .profiles import ControlConfig, FamilyProfile
from .transports import DeyeTransport, DeyeTransportError

logger = logging.getLogger(__name__)

WRITE_WHITELIST = frozenset({1100, 1101, 1104, 1105, 1109, 1110})
MIN_WATCHDOG_S = 10
MAX_WATCHDOG_S = 18000
WRITE_GAP_S = 0.05
SETTLE_S = 1.0


class ControlState(StrEnum):
    DISABLED = "disabled"
    IDLE = "idle"
    ACTIVE = "active"
    HOLD = "hold"
    DEGRADED = "degraded"
    OFFLINE = "offline"


@dataclass(frozen=True)
class ControlOutcome:
    ok: bool
    applied: bool
    message: str
    requested_w: float = 0.0
    applied_w: float = 0.0


class DeyeRemoteController:
    """State machine voor één Deye-omvormer."""

    def __init__(
        self,
        *,
        transport: DeyeTransport,
        lock: asyncio.Lock,
        identity: DeyeIdentity,
        profile: FamilyProfile,
        options: dict[str, Any],
        values: Callable[[], dict[str, float]],
        control_enabled: bool,
    ) -> None:
        self.transport = transport
        self.lock = lock
        self.identity = identity
        self.profile = profile
        self.options = dict(options)
        self.values = values
        self.control_enabled = control_enabled
        control = profile.control
        if control is None:
            raise ValueError("Dit Deye-profiel heeft geen control-blok")
        self.control: ControlConfig = control

        self.rated_power_w = max(1.0, float(identity.rated_power_w or 0.0))
        self.max_charge_w = max(
            0.0, _option_float(options, "battery_max_charge_w", 5000.0)
        )
        self.max_discharge_w = max(
            0.0, _option_float(options, "battery_max_discharge_w", 5000.0)
        )
        self.min_soc_pct = _clamp(
            _option_float(options, "battery_min_soc_pct", 10.0), 0.0, 100.0
        )
        self.max_soc_pct = _clamp(
            _option_float(options, "battery_max_soc_pct", 100.0), 0.0, 100.0
        )
        if self.max_soc_pct < self.min_soc_pct:
            self.max_soc_pct = self.min_soc_pct
        self.reserve_soc_pct = _clamp(
            _option_float(options, "battery_reserve_soc_pct", self.min_soc_pct),
            self.min_soc_pct,
            self.max_soc_pct,
        )
        self.watchdog_s = int(
            _clamp(float(self.control.watchdog_s), MIN_WATCHDOG_S, MAX_WATCHDOG_S)
        )
        self.heartbeat_s = int(
            _clamp(float(self.control.heartbeat_s), 5.0, float(self.watchdog_s - 5))
        )

        self._state = ControlState.IDLE if control_enabled else ControlState.DISABLED
        self._remote_active = False
        self._arm_lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._last_written: dict[int, int] = {}
        self._last_pct = 0
        self._last_direction = "hold"
        self._requested_w = 0.0
        self._applied_w = 0.0
        self._target_until: datetime | None = None
        self._charge_limit_w = 0.0
        self._allow_grid_charge = False
        self._grid_import_streak = 0
        self._grid_export_streak = 0
        self._grid_zero_streak = 0
        self._pending_check_at: datetime | None = None
        self._pending_target = 0.0
        self._mismatch_count = 0
        self._remote_lost_count = 0
        self._rearmed = False
        self._heartbeat_failures = 0
        self._last_heartbeat: datetime | None = None
        self._last_write: datetime | None = None
        self._last_error = ""
        self._audit: deque[dict[str, Any]] = deque(maxlen=100)

    # ------------------------------------------------------------------
    # Eigenschappen
    # ------------------------------------------------------------------
    @property
    def state(self) -> ControlState:
        return self._state

    @property
    def remote_active(self) -> bool:
        return self._remote_active

    @property
    def ready(self) -> bool:
        return bool(
            self.control_enabled
            and self.identity.control_ready
            and self.profile.control is not None
            and self.rated_power_w > 1
        )

    @property
    def available(self) -> bool:
        """Gereed én niet gedeactiveerd door een eerdere fout."""
        return self.ready and self._state not in (
            ControlState.DEGRADED,
            ControlState.OFFLINE,
            ControlState.DISABLED,
        )

    # ------------------------------------------------------------------
    # Levenscyclus
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if not self.control_enabled:
            self._state = ControlState.DISABLED
            return
        if not self.ready:
            self._state = ControlState.DEGRADED
            self._last_error = self._readiness_error()
            return
        if self._state is ControlState.DISABLED:
            self._state = ControlState.IDLE
        if self._heartbeat_task is None or self._heartbeat_task.done():
            self._stop.clear()
            self._heartbeat_task = asyncio.create_task(
                self._heartbeat_loop(), name="deye-heartbeat"
            )

    async def stop(self, *, release: bool = True) -> None:
        self._stop.set()
        task = self._heartbeat_task
        self._heartbeat_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if release and self._remote_active:
            with contextlib.suppress(Exception):
                await self._release("stop")

    async def release(self) -> ControlOutcome:
        if not self._remote_active:
            self._state = ControlState.IDLE if self.control_enabled else ControlState.DISABLED
            return ControlOutcome(True, False, "Remote Mode was niet actief")
        try:
            await self._release("release")
            return ControlOutcome(True, True, "Remote Mode uit; lokale regeling hervat")
        except Exception as exc:
            self._state = ControlState.DEGRADED
            self._last_error = str(exc)
            return ControlOutcome(False, False, f"Remote Mode uitzetten mislukt: {exc}")

    # ------------------------------------------------------------------
    # Commando's
    # ------------------------------------------------------------------
    async def set_power(
        self,
        power_w: float,
        *,
        valid_until: datetime | None = None,
        source: ControlSource = ControlSource.OPTIMIZER,
        reason: str = "",
        respect_charge_limiter: bool = True,
        allow_grid_charge: bool = False,
    ) -> ControlOutcome:
        if not self.ready:
            return ControlOutcome(False, False, self._readiness_error())
        if self._state in (ControlState.DEGRADED, ControlState.OFFLINE):
            return ControlOutcome(
                False,
                False,
                self._last_error or "Deye-controller is gedeactiveerd na een fout",
            )
        now = datetime.now(UTC)
        if valid_until is not None and now > valid_until:
            power_w = 0.0
        requested = float(power_w)
        self._requested_w = requested
        self._target_until = valid_until
        try:
            target = self._clamp_target(requested)
            self._allow_grid_charge = bool(allow_grid_charge and target > 0)
            if target > 0:
                # Netladen is expliciet toegestaan: dan geen zero-export-
                # laadlimiter, want de energie mag van het net komen. Anders
                # beginnen we conservatief en regelt de limiter bij.
                if self._allow_grid_charge:
                    self._charge_limit_w = target
                else:
                    self._charge_limit_w = (
                        min(target, 300.0) if respect_charge_limiter else target
                    )
                target = self._charge_limit_w
            else:
                self._charge_limit_w = 0.0
            if not self._remote_active:
                await self._ensure_armed()
            await self._apply(target, reason=reason or source.value)
            self._last_error = ""
            return ControlOutcome(
                True,
                True,
                self._outcome_message(requested, target),
                requested_w=requested,
                applied_w=self._applied_w,
            )
        except Exception as exc:
            self._last_error = str(exc)
            logger.warning("Deye SET_POWER mislukt: %s", exc)
            return ControlOutcome(
                False,
                False,
                f"Deye SET_POWER mislukt: {exc}",
                requested_w=requested,
                applied_w=self._applied_w,
            )

    async def observe(self, values: dict[str, float] | None = None) -> None:
        """Laat de controller reageren op een nieuwe telemetriepoll."""
        if not self._remote_active or not self.ready:
            return
        values = values if values is not None else self.values()
        now = datetime.now(UTC)

        relay = values.get("grid_relay")
        if relay is not None and (int(relay) & 0x04) == 0:
            with contextlib.suppress(Exception):
                await self._release("off-grid")
            self._state = ControlState.OFFLINE
            self._last_error = "off-grid: netrelais open"
            return

        remote_raw = values.get("remote_mode_raw")
        if remote_raw is not None and int(remote_raw) == 0:
            self._remote_lost_count += 1
            if self._remote_lost_count >= 2 and not self._rearmed:
                logger.warning("Deye Remote Mode viel weg; eenmalig opnieuw armeren")
                with contextlib.suppress(Exception):
                    await self._ensure_armed()
                self._rearmed = True
            elif self._remote_lost_count >= 4:
                self._state = ControlState.DEGRADED
                self._last_error = "Remote Mode bleef uit na herarmen"
                self._remote_active = False
                return
        else:
            self._remote_lost_count = 0
            self._rearmed = False

        if self._target_until is not None and now > self._target_until:
            self._target_until = None
            self._requested_w = 0.0
            with contextlib.suppress(Exception):
                await self._set_hold("setpoint verlopen")

        soc = values.get("battery_soc")
        if soc is None and self._last_direction in {"charge", "discharge"}:
            self._requested_w = 0.0
            self._charge_limit_w = 0.0
            with contextlib.suppress(Exception):
                await self._set_hold("SOC onbekend")
            return
        if self._last_direction == "charge" and self._requested_w > 0:
            if soc is not None and float(soc) >= self.max_soc_pct - 0.5:
                self._requested_w = 0.0
                self._charge_limit_w = 0.0
                with contextlib.suppress(Exception):
                    await self._set_hold("max. SOC bereikt")
                return
            if not self._allow_grid_charge:
                with contextlib.suppress(Exception):
                    await self._regulate_charge(values)
        elif self._last_direction == "discharge" and self._requested_w < 0:  # noqa: SIM102
            if soc is not None and float(soc) <= self.reserve_soc_pct + 0.5:
                self._requested_w = 0.0
                with contextlib.suppress(Exception):
                    await self._set_hold("reserve-SOC bereikt")
                return

        await self._check_effectiveness(values, now)

    async def heartbeat(self) -> None:
        if not self._remote_active or self._state is ControlState.DEGRADED:
            return
        try:
            await self._write(1101, self.watchdog_s, always=True)
            self._last_heartbeat = datetime.now(UTC)
            self._heartbeat_failures = 0
        except Exception as exc:
            self._heartbeat_failures += 1
            self._last_error = f"heartbeat: {exc}"
            if self._heartbeat_failures >= 3:
                self._state = ControlState.DEGRADED
                self._remote_active = False
                logger.warning("Deye-heartbeat faalt %s keer; controller degradeert", self._heartbeat_failures)

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.control_enabled,
            "ready": self.ready,
            "state": self._state.value,
            "remote_active": self._remote_active,
            "requested_w": round(self._requested_w, 1),
            "applied_w": round(self._applied_w, 1),
            "last_pct": self._last_pct,
            "direction": self._last_direction,
            "watchdog_s": self.watchdog_s,
            "heartbeat_s": self.heartbeat_s,
            "last_heartbeat": self._last_heartbeat.isoformat() if self._last_heartbeat else None,
            "last_write": self._last_write.isoformat() if self._last_write else None,
            "charge_limit_w": round(self._charge_limit_w, 1),
            "allow_grid_charge": self._allow_grid_charge,
            "mismatch_count": self._mismatch_count,
            "last_error": self._last_error,
            "audit": list(self._audit)[-20:],
        }

    def update(self, identity: DeyeIdentity, profile: FamilyProfile) -> None:
        self.identity = identity
        self.profile = profile
        if profile.control is not None:
            self.control = profile.control
        self.rated_power_w = max(1.0, float(identity.rated_power_w or 0.0))
        if not self.ready and self._remote_active:
            self._state = ControlState.DEGRADED
            self._last_error = self._readiness_error()

    # ------------------------------------------------------------------
    # Interne stappen
    # ------------------------------------------------------------------
    def _readiness_error(self) -> str:
        if not self.control_enabled:
            return "Deye-besturing staat uit (control_enabled=false)"
        if self.profile.control is None:
            return "Dit profiel ondersteunt geen Remote Mode"
        if self.identity.grid_relay_closed is not True:
            return "Netrelais open (off-grid) of onbekend; Remote Mode is niet beschikbaar"
        if self.rated_power_w <= 1:
            return "Nominaal vermogen kon niet worden gelezen"
        return "Deye-controller is niet gereed"

    def _soc(self) -> float | None:
        value = self.values().get("battery_soc")
        return None if value is None else float(value)

    def _clamp_target(self, requested: float) -> float:
        if abs(requested) < max(20.0, self.rated_power_w / 1000.0):
            return 0.0
        soc = self._soc()
        if soc is None:
            return 0.0
        if requested > 0:
            limit = min(self.max_charge_w, self.rated_power_w)
            target = min(requested, limit)
            if soc is not None and soc >= self.max_soc_pct - 0.5:
                return 0.0
            return max(0.0, target)
        limit = min(self.max_discharge_w, self.rated_power_w)
        target = max(requested, -limit)
        if soc is not None and soc <= self.reserve_soc_pct + 0.5:
            return 0.0
        return min(0.0, target)

    def _pct(self, power_w: float) -> int:
        pct = round(-power_w / self.rated_power_w * self.control.power_full_scale)
        return int(_clamp(float(pct), -1000.0, 1000.0))

    async def _apply(self, target_w: float, *, reason: str) -> None:
        if abs(target_w) < 1.0:
            await self._set_hold(reason)
        elif target_w > 0:
            await self._set_charge(target_w, reason)
        else:
            await self._set_discharge(target_w, reason)

    async def _set_hold(self, reason: str) -> None:
        async with self.lock:
            await self._write(1104, self.control.side_battery, reason=reason)
            if self._last_pct != 0:
                await self._write(1109, 1, reason=reason)
                await self._write(1109, 0, reason=reason)
            elif self._last_written.get(1109, 0) != 0:
                await self._write(1109, 0, reason=reason)
            await self._write(1105, self.control.strategy_power, reason=reason)
        self._last_pct = 0
        self._last_direction = "hold"
        self._applied_w = 0.0
        self._state = ControlState.HOLD
        self._pending_target = 0.0
        self._pending_check_at = datetime.now(UTC)

    async def _set_charge(self, power_w: float, reason: str) -> None:
        pct = self._pct(power_w)
        if pct == 0:
            await self._set_hold(reason)
            return
        soc_target = int(_clamp(self.max_soc_pct * self.control.soc_scale, 0, 1000))
        async with self.lock:
            await self._write(1104, self.control.side_battery, reason=reason)
            # Pure power mode (2). De 1110-write blijft nodig: sommige
            # firmware bewaart de laatst gezette SOC-grens en weigert anders
            # te laden wanneer die grens onder de huidige SOC ligt.
            await self._write(1105, self.control.strategy_power, reason=reason)
            await self._write(1110, soc_target, reason=reason)
            await self._write(1109, pct, reason=reason)
        self._last_pct = pct
        self._last_direction = "charge"
        self._applied_w = float(power_w)
        self._state = ControlState.ACTIVE
        self._pending_target = float(power_w)
        self._pending_check_at = datetime.now(UTC)

    async def _set_discharge(self, power_w: float, reason: str) -> None:
        pct = self._pct(power_w)
        if pct == 0:
            await self._set_hold(reason)
            return
        soc_target = int(_clamp(self.reserve_soc_pct * self.control.soc_scale, 0, 1000))
        async with self.lock:
            await self._write(1104, self.control.side_battery, reason=reason)
            await self._write(1105, self.control.strategy_power, reason=reason)
            await self._write(1110, soc_target, reason=reason)
            await self._write(1109, pct, reason=reason)
        self._last_pct = pct
        self._last_direction = "discharge"
        self._applied_w = float(power_w)
        self._state = ControlState.ACTIVE
        self._pending_target = float(power_w)
        self._pending_check_at = datetime.now(UTC)

    async def _regulate_charge(self, values: dict[str, float]) -> None:
        if self._allow_grid_charge:
            return
        grid = values.get("grid_power")
        if grid is None:
            new_limit = 0.0
        else:
            grid = float(grid)
            if grid > 100.0:
                self._grid_import_streak += 1
                self._grid_export_streak = 0
                self._grid_zero_streak = 0
                new_limit = self._charge_limit_w
                if self._grid_import_streak >= 2:
                    new_limit = max(0.0, new_limit - 500.0)
            elif grid < -100.0:
                self._grid_export_streak += 1
                self._grid_import_streak = 0
                self._grid_zero_streak = 0
                new_limit = self._charge_limit_w
                if self._grid_export_streak >= 2:
                    new_limit = min(self._requested_w, new_limit + 500.0)
            else:
                self._grid_zero_streak += 1
                self._grid_import_streak = 0
                self._grid_export_streak = 0
                new_limit = self._charge_limit_w
                if self._grid_zero_streak >= 3:
                    new_limit = min(self._requested_w, new_limit + 250.0)
        new_limit = max(0.0, min(self._requested_w, new_limit))
        if abs(new_limit - self._charge_limit_w) < 100.0 and new_limit > 0:
            return
        self._charge_limit_w = new_limit
        if new_limit <= 1.0:
            await self._set_hold("laadlimiter: geen PV-overschot")
        else:
            await self._set_charge(new_limit, "laadlimiter")

    async def _check_effectiveness(
        self, values: dict[str, float], now: datetime
    ) -> None:
        if self._pending_check_at is None or self._state not in (ControlState.ACTIVE, ControlState.HOLD):
            return
        if (now - self._pending_check_at).total_seconds() < 10.0:
            return
        measured = values.get("battery_power")
        if measured is None:
            return
        target = self._pending_target
        tolerance = max(300.0, abs(target) * 0.3)
        if abs(target) < 1.0:
            mismatch = abs(measured) > tolerance
        elif target > 0:
            # Nul, ontladen of veel te veel is fout; gedeeltelijke levering
            # (0 < gemeten < target) is toegestaan bij zero export.
            mismatch = measured <= tolerance or measured > target + tolerance
            if tolerance < measured <= target + tolerance:
                mismatch = False
        else:
            mismatch = measured >= -tolerance or measured < target - tolerance
            if target - tolerance <= measured < -tolerance:
                mismatch = False
        if mismatch:
            self._mismatch_count += 1
        else:
            self._mismatch_count = 0
        if self._mismatch_count >= 3:
            self._last_error = (
                f"omvormer volgt setpoint niet (target {target:.0f} W, gemeten {measured:.0f} W)"
            )
            logger.warning("Deye degradeert: %s", self._last_error)
            with contextlib.suppress(Exception):
                await self._release("geen effect")
            self._state = ControlState.DEGRADED
            self._remote_active = False
            return
        self._pending_check_at = now

    async def _ensure_armed(self) -> None:
        async with self._arm_lock:
            if not self._remote_active:
                await self._arm()

    async def _arm(self) -> None:
        if self._remote_active:
            return
        if not self.ready:
            raise DeyeTransportError(self._readiness_error())
        self._last_written.clear()
        try:
            async with self.lock:
                # Watchdog eerst (veiligheid), daarna Remote Mode aan en de
                # control-registers opnieuw schrijven. Sommige firmware negeert
                # 1104/1105/1109 zolang 1100 nog 0 is; daarom staan ze hier
                # bewust na 1100 en met always=True.
                await self._write(1101, self.watchdog_s, always=True)
                await self._write(1100, self.control.remote_mode_value, always=True)
                await self._write(1101, self.watchdog_s, always=True)
                await self._write(1104, self.control.side_battery, always=True)
                await self._write(1105, self.control.strategy_power, always=True)
                # Wiggle: een achtergebleven 1109-waarde kan anders blijven
                # hangen op firmware met een setpoint-latch.
                await self._write(1109, 1, always=True)
                await self._write(1109, 0, always=True)
            await asyncio.sleep(SETTLE_S)
            with contextlib.suppress(Exception):
                await self.transport.read_holding(self.control.enabled_register, 1)
        except Exception:
            self._state = ControlState.DEGRADED
            raise
        self._remote_active = True
        self._state = ControlState.ACTIVE
        self._last_pct = 0
        self._last_direction = "hold"
        self._rearmed = False
        self._remote_lost_count = 0
        self._audit_append("arm", "Remote Mode geactiveerd")

    async def _release(self, reason: str) -> None:
        if not self._remote_active:
            self._state = ControlState.IDLE
            return
        async with self.lock:
            if self._last_pct != 0:
                await self._write(1109, 1, reason=reason)
            await self._write(1109, 0, reason=reason)
            await self._write(1100, 0, reason=reason, always=True)
        self._remote_active = False
        self._last_pct = 0
        self._last_direction = "hold"
        self._requested_w = 0.0
        self._applied_w = 0.0
        self._allow_grid_charge = False
        self._target_until = None
        self._state = ControlState.IDLE
        self._audit_append("release", reason)

    async def _write(
        self, address: int, value: int, *, reason: str = "", always: bool = False
    ) -> None:
        if address not in WRITE_WHITELIST:
            raise DeyeTransportError(f"register {address} staat niet op de write-whitelist")
        value = int(value)
        if not always and self._last_written.get(address) == value:
            return
        await self.transport.write_register(address, value)
        self._last_written[address] = value
        self._last_write = datetime.now(UTC)
        self._audit_append("write", f"{address}={value}", reason=reason)
        await asyncio.sleep(WRITE_GAP_S)

    def _audit_append(self, kind: str, message: str, *, reason: str = "") -> None:
        self._audit.append(
            {
                "ts": datetime.now(UTC).isoformat(),
                "kind": kind,
                "message": message,
                "reason": reason,
            }
        )

    def _outcome_message(self, requested: float, target: float) -> str:
        if abs(target) < 1.0:
            return "hold (0 W)"
        if abs(target - requested) > 1.0:
            return f"setpoint begrensd van {requested:.0f} W naar {target:.0f} W"
        return f"{'laden' if target > 0 else 'ontladen'} {abs(target):.0f} W"

    async def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self.heartbeat_s)
            if self._stop.is_set():
                break
            await self.heartbeat()


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _option_float(options: dict[str, Any], key: str, default: float) -> float:
    value = options.get(key)
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
