"""Besturingslaag voor één Marstek-unit.

De controller vertaalt het HEMS-``SET_POWER`` naar de Marstek-API:

* positief = laden, negatief = ontladen, 0 = release;
* de geldigheidsduur van het commando wordt de lease op het apparaat
  (Open API ``cd_time``) of de adapter-side lease (Modbus);
* bij verloop, een expliciete release of een mode-wijziging gaat de unit
  terug naar de gekozen veilige stand.

De controller schrijft nooit persistente instellingen (WiFi, DOD, LED,
vermogensversie). Hij gebruikt alleen de besturingsregisters/methode.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from ...core.timeutil import UTC
from .client import MarstekClient, MarstekError
from .models import MarstekStatus

logger = logging.getLogger(__name__)

DEFAULT_LEASE_S = 900.0
MIN_LEASE_S = 60.0
MAX_LEASE_S = 3600.0


class ControlState(StrEnum):
    DISABLED = "disabled"
    IDLE = "idle"
    ACTIVE = "active"
    DEGRADED = "degraded"


@dataclass(frozen=True, slots=True)
class ControlOutcome:
    ok: bool
    applied: bool
    message: str
    requested_w: float = 0.0
    applied_w: float = 0.0


class MarstekController:
    """State machine voor één Marstek-accu."""

    def __init__(
        self,
        client: MarstekClient,
        *,
        control_enabled: bool = True,
        grid_control: str = "hems",
        on_control_loss: str = "idle",
        max_charge_w: float = 2500.0,
        max_discharge_w: float = 2500.0,
        min_soc_pct: float = 10.0,
        max_soc_pct: float = 100.0,
        reserve_soc_pct: float = 10.0,
        min_interval_s: float = 10.0,
        hysteresis_w: float = 50.0,
    ) -> None:
        self.client = client
        self.control_enabled = bool(control_enabled)
        self.grid_control = grid_control
        self.on_control_loss = on_control_loss
        self.max_charge_w = max(0.0, float(max_charge_w))
        self.max_discharge_w = max(0.0, float(max_discharge_w))
        self.min_soc_pct = max(0.0, min(100.0, float(min_soc_pct)))
        self.max_soc_pct = max(self.min_soc_pct, min(100.0, float(max_soc_pct)))
        self.reserve_soc_pct = max(
            self.min_soc_pct, min(self.max_soc_pct, float(reserve_soc_pct))
        )
        self.min_interval_s = max(1.0, float(min_interval_s))
        self.hysteresis_w = max(0.0, float(hysteresis_w))

        self._state = ControlState.IDLE if self.control_enabled else ControlState.DISABLED
        self._active = False
        self._last_power_w = 0.0
        self._last_write: datetime | None = None
        self._lease_until: datetime | None = None
        self._lease_duration_s = DEFAULT_LEASE_S
        self._last_error = ""
        self._failures = 0
        self._mode_drift = False
        self._last_status: MarstekStatus | None = None

    # ------------------------------------------------------------------
    # Eigenschappen
    # ------------------------------------------------------------------
    @property
    def state(self) -> ControlState:
        return self._state

    @property
    def active(self) -> bool:
        return self._active

    @property
    def available(self) -> bool:
        return self.control_enabled and self._state not in (
            ControlState.DISABLED,
            ControlState.DEGRADED,
        )

    @property
    def last_power_w(self) -> float:
        return self._last_power_w

    def note_status(self, status: MarstekStatus) -> None:
        """Onthoud de laatst gelezen status voor mode-driftdetectie."""
        self._last_status = status
        if not self._active:
            return
        mode = (status.mode or "").strip().lower()
        if self.client.transport_name.startswith("modbus"):
            # Modbus kent geen modemelding; de controlstatus komt uit de
            # registers en wordt door de client bijgehouden.
            return
        if mode and mode not in ("passive", "manual"):
            self._mode_drift = True

    def setpoint_valid(
        self, power_w: float | None = None, status: MarstekStatus | None = None
    ) -> bool:
        current = status or self._last_status
        if current is None or current.soc_pct is None:
            return True
        power = self._last_power_w if power_w is None else float(power_w)
        soc = float(current.soc_pct)
        return not (
            (power > 0 and soc >= self.max_soc_pct - 0.5)
            or (
                power < 0
                and soc <= max(self.min_soc_pct, self.reserve_soc_pct) + 0.5
            )
        )

    # ------------------------------------------------------------------
    # Levenscyclus
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if not self.control_enabled:
            self._state = ControlState.DISABLED
            return
        self._state = ControlState.IDLE
        self._last_error = ""
        self._failures = 0

    async def stop(self, *, release: bool = True) -> None:
        if release and self._active:
            try:
                await self.release("stop")
            except Exception:
                logger.debug("Marstek release bij stop mislukt", exc_info=True)

    # ------------------------------------------------------------------
    # Commando's
    # ------------------------------------------------------------------
    async def set_power(
        self,
        power_w: float,
        *,
        valid_until: datetime | None = None,
        reason: str = "",
        force: bool = False,
    ) -> ControlOutcome:
        if not self.control_enabled:
            return ControlOutcome(
                False, False, "Marstek-besturing staat uit (read-only)"
            )
        if self.grid_control == "marstek_ct":
            return ControlOutcome(
                False,
                False,
                "Marstek-CT-regeling is actief; HEMS stuurt geen setpoints",
            )
        if self._state is ControlState.DEGRADED:
            return ControlOutcome(
                False, False, self._last_error or "controller is gedeactiveerd"
            )
        now = datetime.now(UTC)
        if valid_until is not None and now > valid_until:
            return await self.release("commando verlopen")

        requested = float(power_w)
        target = self._clamp_power(requested)
        if target == 0.0:
            return await self.release(reason or "0 W")
        if not self.setpoint_valid(target):
            return await self.release("SOC-grens bereikt")

        duration = self._lease_seconds(valid_until, now)
        sign_change = self._last_power_w * target < 0
        if self._active and not force and not sign_change and not self._can_write(now):
            return ControlOutcome(
                True,
                False,
                "Setpoint wacht op het minimum schrijfinterval",
                requested_w=requested,
                applied_w=self._last_power_w,
            )
        if not self._should_write(target, now, duration):
            return ControlOutcome(
                True,
                False,
                f"Setpoint {target:.0f} W ongewijzigd; lease loopt",
                requested_w=requested,
                applied_w=self._last_power_w,
            )
        try:
            await self.client.set_power(target, duration)
        except MarstekError as exc:
            return self._failed(str(exc), requested)
        self._active = True
        self._state = ControlState.ACTIVE
        self._last_power_w = target
        self._last_write = now
        self._lease_duration_s = duration
        self._lease_until = now + _seconds(duration)
        self._last_error = ""
        self._failures = 0
        self._mode_drift = False
        return ControlOutcome(
            True,
            True,
            f"Marstek volgt {target:.0f} W ({duration / 60.0:.0f} min lease)",
            requested_w=requested,
            applied_w=target,
        )

    async def release(self, reason: str = "", *, idle: bool | None = None) -> ControlOutcome:
        if not self.control_enabled:
            return ControlOutcome(True, False, "Marstek-besturing staat uit")
        now = datetime.now(UTC)
        if (
            not self._active
            and self._state is ControlState.IDLE
            and self._last_write is not None
            and (now - self._last_write).total_seconds() < self.min_interval_s
        ):
            return ControlOutcome(True, False, "Marstek was al passief")
        if idle is None:
            idle = self.on_control_loss != "auto_ct"
        try:
            await self.client.release(idle=idle)
        except MarstekError as exc:
            return self._failed(str(exc), self._last_power_w)
        self._active = False
        self._last_power_w = 0.0
        self._lease_until = None
        self._state = ControlState.IDLE
        self._last_error = ""
        self._failures = 0
        self._mode_drift = False
        return ControlOutcome(
            True,
            True,
            f"Marstek passief ({'0 W' if idle else 'Auto/CT'})"
            + (f": {reason}" if reason else ""),
        )

    async def tick(self, now: datetime | None = None) -> ControlOutcome | None:
        """Onderhoud de lease en herstel mode-drift."""
        now = now or datetime.now(UTC)
        if not self._active:
            return None
        if self._lease_until is not None and now >= self._lease_until:
            return await self.release("lease verlopen")
        # Mode-drift: de app of firmware heeft de unit uit Passive gehaald.
        if self._mode_drift and self._can_write(now):
            try:
                await self.client.set_power(
                    self._last_power_w,
                    self._lease_seconds(self._lease_until, now),
                )
            except MarstekError:
                return None
            self._last_write = now
            self._mode_drift = False
            logger.warning("Marstek-mode-drift hersteld naar %s W", self._last_power_w)
        # Lease tijdig verlengen, maar niet bij elke poll.
        if self._lease_until is not None:
            remaining = (self._lease_until - now).total_seconds()
            if remaining < self._lease_duration_s * 0.5 and self._can_write(now):
                try:
                    await self.client.set_power(
                        self._last_power_w,
                        self._lease_duration_s,
                    )
                except MarstekError:
                    return None
                self._last_write = now
                self._lease_until = now + _seconds(self._lease_duration_s)
        return None

    # ------------------------------------------------------------------
    # Intern
    # ------------------------------------------------------------------
    def _clamp_power(self, power_w: float) -> float:
        value = max(-self.max_discharge_w, min(self.max_charge_w, float(power_w)))
        if abs(value) < 5.0:
            return 0.0
        return round(value, 1)

    def _lease_seconds(
        self, valid_until: datetime | None, now: datetime
    ) -> float:
        if valid_until is None:
            return DEFAULT_LEASE_S
        remaining = (valid_until - now).total_seconds()
        return max(MIN_LEASE_S, min(MAX_LEASE_S, remaining))

    def _can_write(self, now: datetime) -> bool:
        if self._last_write is None:
            return True
        return (now - self._last_write).total_seconds() >= self.min_interval_s

    def _should_write(self, target: float, now: datetime, duration: float) -> bool:
        if self._last_write is None or not self._active:
            return True
        if abs(target - self._last_power_w) >= self.hysteresis_w:
            return True
        if self._lease_until is None:
            return True
        remaining = (self._lease_until - now).total_seconds()
        return remaining < duration * 0.5

    def _failed(self, message: str, requested: float) -> ControlOutcome:
        self._failures += 1
        self._last_error = message
        if self._failures >= 3:
            self._state = ControlState.DEGRADED
        return ControlOutcome(
            False,
            False,
            f"Marstek-besturing mislukt: {message}",
            requested_w=requested,
            applied_w=self._last_power_w,
        )

    def status(self) -> dict[str, Any]:
        return {
            "state": self._state.value,
            "active": self._active,
            "last_power_w": self._last_power_w,
            "lease_until": self._lease_until.isoformat() if self._lease_until else None,
            "last_write": self._last_write.isoformat() if self._last_write else None,
            "last_error": self._last_error,
            "mode_drift": self._mode_drift,
            "grid_control": self.grid_control,
            "on_control_loss": self.on_control_loss,
            "soc": self._last_status.soc_pct if self._last_status else None,
            "device_mode": self._last_status.mode if self._last_status else None,
        }


def _seconds(value: float) -> Any:
    from datetime import timedelta

    return timedelta(seconds=float(value))
