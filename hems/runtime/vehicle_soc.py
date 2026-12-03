"""Auto-SoC via de Home Assistant-bridge.

De laadpaal levert vaak geen accupercentage. Deze service leest één HA-entiteit
(bijvoorbeeld de Tibber-integratie) en bewaart de waarde met bron en leeftijd.
De planner gebruikt de waarde alleen zolang die vers genoeg is.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime

import httpx

from ..config import HemsConfig
from ..core.timeutil import UTC
from ..plugins.ha_bridge.discovery import normalize_url


@dataclass
class VehicleSocState:
    soc_pct: float | None = None
    source: str = ""
    updated_at: datetime | None = None
    stale: bool = True
    error: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "soc_pct": self.soc_pct,
            "source": self.source,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "stale": self.stale,
            "error": self.error,
        }


class VehicleSocService:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.state = VehicleSocState()
        self._last_try = 0.0
        self.transport = transport

    async def refresh(self, config: HemsConfig, *, force: bool = False) -> VehicleSocState:
        cfg = config.ev
        if cfg.soc_source != "home_assistant":
            self.state = VehicleSocState(source="charger")
            return self.state
        if not cfg.soc_entity.strip():
            self.state = VehicleSocState(
                source="home_assistant", stale=True, error="Geen SoC-entiteit ingesteld."
            )
            return self.state
        now = time.monotonic()
        if not force and now - self._last_try < max(60.0, float(cfg.soc_refresh_s)):
            return self._mark_age(config)
        self._last_try = now
        credentials = _ha_credentials(config)
        if credentials is None:
            self.state = VehicleSocState(
                source="home_assistant",
                stale=True,
                error="Geen Home Assistant URL/token gevonden (koppel eerst de HA-bridge).",
            )
            return self.state
        url, token, verify = credentials
        entity = cfg.soc_entity.strip()
        try:
            async with httpx.AsyncClient(
                base_url=normalize_url(url),
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=10.0,
                verify=verify,
                transport=self.transport,
            ) as client:
                response = await client.get(f"/api/states/{entity}")
        except httpx.HTTPError as exc:
            self.state = self._failed(f"Home Assistant niet bereikbaar: {exc.__class__.__name__}")
            return self._mark_age(config)
        if response.status_code in (401, 403):
            self.state = self._failed("Home Assistant weigert het token.")
            return self._mark_age(config)
        if response.status_code == 404:
            self.state = self._failed(f"Entiteit {entity} bestaat niet.")
            return self._mark_age(config)
        if response.status_code >= 400:
            self.state = self._failed(f"Home Assistant gaf HTTP {response.status_code}.")
            return self._mark_age(config)
        try:
            payload = response.json()
            value = float(str(payload.get("state", "")).replace(",", "."))
        except (TypeError, ValueError):
            self.state = self._failed(f"Entiteit {entity} heeft geen numerieke SoC.")
            return self._mark_age(config)
        if not 0.0 <= value <= 100.0:
            self.state = self._failed(f"SoC {value} van {entity} ligt buiten 0-100%.")
            return self._mark_age(config)
        self.state = VehicleSocState(
            soc_pct=round(value, 1),
            source="home_assistant",
            updated_at=datetime.now(UTC),
            stale=False,
            error="",
        )
        return self.state

    def _failed(self, message: str) -> VehicleSocState:
        return VehicleSocState(
            soc_pct=self.state.soc_pct,
            source="home_assistant",
            updated_at=self.state.updated_at,
            stale=True,
            error=message,
        )

    def _mark_age(self, config: HemsConfig) -> VehicleSocState:
        if self.state.updated_at is None:
            self.state.stale = True
            return self.state
        age = (datetime.now(UTC) - self.state.updated_at).total_seconds()
        self.state.stale = age > max(60.0, float(config.ev.soc_max_age_s))
        return self.state

    def usable(self, config: HemsConfig) -> VehicleSocState:
        return self._mark_age(config)


def _ha_credentials(config: HemsConfig) -> tuple[str, str, bool] | None:
    for adapter in config.adapters:
        if not adapter.enabled:
            continue
        if adapter.type not in ("ha_bridge", "weheat"):
            continue
        options = adapter.options
        url = str(options.get("url", "")).strip()
        token = str(options.get("token", "")).strip()
        if url and token:
            verify = str(options.get("verify_tls", "true")).strip().lower() not in (
                "false", "0", "no", "off"
            )
            return url, token, verify
    return None


__all__ = ["VehicleSocService", "VehicleSocState"]
