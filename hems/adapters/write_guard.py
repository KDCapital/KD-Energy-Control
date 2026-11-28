"""Herbruikbare schrijfbegrenzer voor hardware-adapters.

Een batterij of laadpaal mag niet bij elke MPC-cyclus een nieuw setpoint
krijgen: dat slijt de omvormer, veroorzaakt flikkering en kan de fabrieksgarantie
raken. :class:`WriteGuard` combineert vier eenvoudige regels:

1. **Alleen bij wijziging** — dezelfde waarde nogmaals schrijven is zinloos.
2. **Minimaal interval** — tussen twee schrijfacties zit ``min_interval_s``.
3. **Hysteresis/dode band** — een kleine afwijking van de laatst geschreven
   waarde wordt genegeerd.
4. **Maximum per uur** — een harde bovengrens tegen schrijflussen.

De klasse is bewust synchroon en met een :class:`threading.Lock` beschermd,
zodat hij zowel vanuit de asyncio-lus als vanuit een executor-thread veilig te
gebruiken is. Er is geen I/O: de adapter beslist zelf wat hij met de uitslag
doet.

Voorbeeld::

    guard = WriteGuard(min_interval_s=30, hysteresis=50, max_per_hour=120)
    if guard.should_write("battery_power", 1200, now):
        await client.write_register(...)
        guard.record("battery_power", 1200, now)
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from hems.core.timeutil import UTC

SecondsLike = float | datetime | None


def _seconds(now: SecondsLike) -> float:
    """Normaliseer een tijdstip naar seconden op de monotone klok.

    ``None`` betekent "nu". Een :class:`datetime` wordt naar epoch-seconden
    omgezet; getallen worden als seconden gezien (meestal ``time.monotonic()``
    in tests).
    """
    if now is None:
        return time.monotonic()
    if isinstance(now, datetime):
        value = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
        return value.timestamp()
    return float(now)


@dataclass
class WriteAuditEntry:
    """Eén geëvalueerde schrijfpoging, voor diagnose en audit."""

    key: str
    value: float
    ts: float
    allowed: bool
    reason: str
    accepted_at: float | None = None


@dataclass
class _KeyState:
    last_value: float | None = None
    last_write_s: float | None = None
    writes: deque[float] = field(default_factory=deque)


class WriteGuard:
    """Begrens schrijfacties per sleutel met interval, hysteresis en quotum.

    Parameters
    ----------
    min_interval_s:
        Minimale tijd tussen twee toegestane schrijfacties voor dezelfde sleutel.
    hysteresis:
        Minimale absolute wijziging ten opzichte van de laatst geschreven waarde.
        ``0`` schakelt de dode band uit (maar "alleen bij wijziging" blijft).
    max_per_hour:
        Maximaal aantal schrijfacties per sleutel in een venster van 3600 s.
        ``<= 0`` betekent onbeperkt.
    clock:
        Optionele klokfunctie; default :func:`time.monotonic`. Handig in tests.
    """

    def __init__(
        self,
        min_interval_s: float = 30.0,
        hysteresis: float = 0.0,
        max_per_hour: int = 0,
        clock: Callable[[], float] | None = None,
        audit_size: int = 500,
    ) -> None:
        self.min_interval_s = max(0.0, float(min_interval_s))
        self.hysteresis = abs(float(hysteresis))
        self.max_per_hour = int(max_per_hour)
        self._clock = clock
        self._lock = threading.Lock()
        self._states: dict[str, _KeyState] = {}
        self.audit: deque[WriteAuditEntry] = deque(maxlen=max(1, audit_size))

    # ------------------------------------------------------------------
    # Publieke API
    # ------------------------------------------------------------------
    def should_write(self, key: str, value: float, now: SecondsLike = None) -> bool:
        """Mag *value* voor *key* nu geschreven worden?

        Deze methode verandert de schrijfhistorie **niet**; roep na een
        geslaagde schrijfactie :meth:`record` aan. Wel wordt de beslissing in
        het auditlog vastgelegd (zonder de laatste waarde te wijzigen).
        """
        allowed, reason = self.evaluate(key, value, now)
        with self._lock:
            self.audit.append(
                WriteAuditEntry(key=key, value=float(value), ts=self._now(now), allowed=allowed, reason=reason)
            )
        return allowed

    def evaluate(self, key: str, value: float, now: SecondsLike = None) -> tuple[bool, str]:
        """Geef ``(toegestaan, reden)`` zonder bijwerkingen."""
        moment = self._now(now)
        numeric = float(value)
        with self._lock:
            state = self._states.get(key)
            if state is None or state.last_value is None:
                return True, "eerste write"
            if numeric == state.last_value:
                return False, "waarde ongewijzigd"
            if self.hysteresis > 0 and abs(numeric - state.last_value) < self.hysteresis:
                return False, "binnen hysteresis"
            if state.last_write_s is not None and moment - state.last_write_s < self.min_interval_s:
                return False, "binnen min_interval_s"
            if self.max_per_hour > 0:
                cutoff = moment - 3600.0
                recent = [stamp for stamp in state.writes if stamp >= cutoff]
                if len(recent) >= self.max_per_hour:
                    return False, "max_per_hour bereikt"
            return True, "toegestaan"

    def record(self, key: str, value: float, now: SecondsLike = None) -> None:
        """Registreer een daadwerkelijk uitgevoerde schrijfactie."""
        moment = self._now(now)
        numeric = float(value)
        with self._lock:
            state = self._states.setdefault(key, _KeyState())
            state.last_value = numeric
            state.last_write_s = moment
            state.writes.append(moment)
            cutoff = moment - 3600.0
            while state.writes and state.writes[0] < cutoff:
                state.writes.popleft()
            self.audit.append(
                WriteAuditEntry(
                    key=key,
                    value=numeric,
                    ts=moment,
                    allowed=True,
                    reason="geschreven",
                    accepted_at=moment,
                )
            )

    def reset(self, key: str | None = None) -> None:
        """Vergeet de historie van één sleutel of van alle sleutels."""
        with self._lock:
            if key is None:
                self._states.clear()
            else:
                self._states.pop(key, None)

    def last_value(self, key: str) -> float | None:
        with self._lock:
            state = self._states.get(key)
            return state.last_value if state is not None else None

    def snapshot(self) -> list[dict[str, Any]]:
        """Compacte weergave van de audit-log (json-vriendelijk)."""
        with self._lock:
            return [
                {
                    "key": entry.key,
                    "value": entry.value,
                    "ts": entry.ts,
                    "allowed": entry.allowed,
                    "reason": entry.reason,
                }
                for entry in self.audit
            ]

    # ------------------------------------------------------------------
    # Intern
    # ------------------------------------------------------------------
    def _now(self, now: SecondsLike) -> float:
        if now is not None:
            return _seconds(now)
        return self._clock() if self._clock is not None else time.monotonic()
