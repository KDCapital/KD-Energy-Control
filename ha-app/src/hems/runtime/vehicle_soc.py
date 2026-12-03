"""Auto-SoC via de Home Assistant-bridge.

De laadpaal levert vaak geen accupercentage. Deze service leest één HA-entiteit
(bijvoorbeeld de Tibber-integratie) en bewaart de waarde met bron en leeftijd.
De planner gebruikt de waarde alleen zolang die vers genoeg is.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime

import httpx

from ..config import HemsConfig, VehicleProfile
from ..core.timeutil import UTC
from ..plugins.ha_bridge.discovery import normalize_url


@dataclass
class VehicleSocState:
    soc_pct: float | None = None
    range_km: float | None = None
    target_soc_pct: float | None = None
    source: str = ""
    updated_at: datetime | None = None
    stale: bool = True
    error: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "soc_pct": self.soc_pct,
            "range_km": self.range_km,
            "target_soc_pct": self.target_soc_pct,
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

    async def refresh(
        self,
        config: HemsConfig,
        profile: VehicleProfile | None = None,
        *,
        force: bool = False,
    ) -> VehicleSocState:
        profile = profile or config.ev.active_profile
        if profile.soc_source != "home_assistant":
            self.state = VehicleSocState(source="charger")
            return self.state
        if not profile.soc_entity.strip():
            self.state = VehicleSocState(
                source="home_assistant", stale=True, error="Geen SoC-entiteit ingesteld."
            )
            return self.state
        now = time.monotonic()
        if not force and now - self._last_try < max(60.0, float(config.ev.soc_refresh_s)):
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
        soc_entity = profile.soc_entity.strip()
        entities = [soc_entity]
        if profile.range_entity.strip():
            entities.append(profile.range_entity.strip())
        if profile.target_soc_entity.strip():
            entities.append(profile.target_soc_entity.strip())
        unique_entities = list(dict.fromkeys(entities))
        try:
            async with httpx.AsyncClient(
                base_url=normalize_url(url),
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=10.0,
                verify=verify,
                transport=self.transport,
            ) as client:
                responses = await asyncio.gather(
                    *(client.get(f"/api/states/{entity}") for entity in unique_entities),
                    return_exceptions=True,
                )
        except httpx.HTTPError as exc:
            self.state = self._failed(f"Home Assistant niet bereikbaar: {exc.__class__.__name__}")
            return self._mark_age(config)
        by_entity: dict[str, httpx.Response] = {}
        for entity, response in zip(unique_entities, responses, strict=True):
            if isinstance(response, httpx.Response):
                by_entity[entity] = response
        soc_response = by_entity.get(soc_entity)
        if soc_response is None:
            self.state = self._failed("Home Assistant gaf geen antwoord voor de SoC-entiteit.")
            return self._mark_age(config)
        if soc_response.status_code in (401, 403):
            self.state = self._failed("Home Assistant weigert het token.")
            return self._mark_age(config)
        if soc_response.status_code == 404:
            self.state = self._failed(f"Entiteit {soc_entity} bestaat niet.")
            return self._mark_age(config)
        if soc_response.status_code >= 400:
            self.state = self._failed(f"Home Assistant gaf HTTP {soc_response.status_code}.")
            return self._mark_age(config)
        value = _entity_number(soc_response)
        if value is None:
            self.state = self._failed(f"Entiteit {soc_entity} heeft geen numerieke SoC.")
            return self._mark_age(config)
        if not 0.0 <= value <= 100.0:
            self.state = self._failed(f"SoC {value} van {soc_entity} ligt buiten 0-100%.")
            return self._mark_age(config)
        range_km = None
        if profile.range_entity.strip():
            range_response = by_entity.get(profile.range_entity.strip())
            if range_response is not None and range_response.status_code < 400:
                range_km = _entity_number(range_response)
        target_soc = None
        if profile.target_soc_entity.strip():
            target_response = by_entity.get(profile.target_soc_entity.strip())
            if target_response is not None and target_response.status_code < 400:
                target_value = _entity_number(target_response)
                if target_value is not None and 0.0 <= target_value <= 100.0:
                    target_soc = round(target_value, 1)
        self.state = VehicleSocState(
            soc_pct=round(value, 1),
            range_km=round(range_km, 1) if range_km is not None else None,
            target_soc_pct=target_soc,
            source="home_assistant",
            updated_at=datetime.now(UTC),
            stale=False,
            error="",
        )
        return self.state

    def _failed(self, message: str) -> VehicleSocState:
        return VehicleSocState(
            soc_pct=self.state.soc_pct,
            range_km=self.state.range_km,
            target_soc_pct=self.state.target_soc_pct,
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

    async def refresh_plugs(self, config: HemsConfig) -> dict[str, bool]:
        profiles = [profile for profile in config.ev.vehicles if profile.plug_entity.strip()]
        if not profiles:
            return {}
        credentials = _ha_credentials(config)
        if credentials is None:
            return {}
        url, token, verify = credentials
        try:
            async with httpx.AsyncClient(
                base_url=normalize_url(url),
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=10.0,
                verify=verify,
                transport=self.transport,
            ) as client:
                responses = await asyncio.gather(
                    *(
                        client.get(f"/api/states/{profile.plug_entity.strip()}")
                        for profile in profiles
                    ),
                    return_exceptions=True,
                )
        except httpx.HTTPError:
            return {}
        result: dict[str, bool] = {}
        for profile, response in zip(profiles, responses, strict=True):
            if not isinstance(response, httpx.Response) or response.status_code >= 400:
                continue
            try:
                state = str(response.json().get("state", "")).strip().lower()
            except (TypeError, ValueError):
                continue
            result[profile.id] = state in ("on", "true", "plugged", "connected", "charging")
        return result

    def usable(self, config: HemsConfig, profile: VehicleProfile | None = None) -> VehicleSocState:
        return self._mark_age(config)


def _entity_number(response: httpx.Response) -> float | None:
    try:
        payload = response.json()
        return float(str(payload.get("state", "")).replace(",", "."))
    except (TypeError, ValueError):
        return None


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
