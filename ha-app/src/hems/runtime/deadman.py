"""Dead-man's switch en watchdog.

Als de veiligheids- of MPC-lus te lang niet heeft gedraaid, valt de installatie
terug op veilige standen: OCPP krijgt een laag TxDefaultProfile, de batterij
gaat passief en SG-Ready gaat naar stand 2 (Normaal). De supervisor en de
OCPP-server in de laadpaal zorgen daarnaast voor hun eigen terugval.
"""

from __future__ import annotations

import logging
from datetime import datetime

from ..core.domain import WatchdogStatus
from ..core.timeutil import UTC, ensure_utc

logger = logging.getLogger(__name__)


class DeadmanSwitch:
    def __init__(self, timeout_s: int = 300, enabled: bool = True) -> None:
        self.timeout_s = max(30, timeout_s)
        self.enabled = enabled
        self._last_seen: datetime | None = None
        self._triggered = False
        self._reason = ""

    def touch(self, now: datetime | None = None) -> None:
        self._last_seen = ensure_utc(now or datetime.now(UTC))
        if self._triggered:
            logger.warning("Dead-man hersteld; besturing is weer actief.")
        self._triggered = False
        self._reason = ""

    def check(self, now: datetime | None = None) -> tuple[bool, WatchdogStatus]:
        now = ensure_utc(now or datetime.now(UTC))
        if not self.enabled:
            return False, WatchdogStatus(last_seen=self._last_seen, ok=True)
        if self._last_seen is None:
            self._last_seen = now
        age = (now - self._last_seen).total_seconds()
        should_trigger = age > self.timeout_s and not self._triggered
        if should_trigger:
            self._triggered = True
            self._reason = f"geen besturingscyclus gedurende {age:.0f} s"
            logger.error("Dead-man geactiveerd: %s", self._reason)
        status = WatchdogStatus(
            last_seen=self._last_seen,
            age_s=round(age, 1),
            ok=age <= self.timeout_s,
            triggered=self._triggered,
            reason=self._reason,
        )
        return should_trigger, status

    @property
    def triggered(self) -> bool:
        return self._triggered

    def reset(self) -> None:
        self._triggered = False
        self._reason = ""
        self._last_seen = None
