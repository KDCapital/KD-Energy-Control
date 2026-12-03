"""Minimale Weheat-API-client (alleen lezen).

Alleen de endpoints die de plugin gebruikt, met een injecteerbaar
``httpx``-transport zodat tests zonder netwerk werken. De client kent geen
``asyncio``-lus en bewaart geen verbinding: elke call opent en sluit een
korte HTTP-verbinding. Dat is bij twee requests per minuut ruim voldoende en
voorkomt een levenscyclus die de adapter moet bewaken.
"""

from __future__ import annotations

from typing import Any

import httpx

from ...config import VERSION
from .auth import TokenManager
from .errors import WeheatAuthError, WeheatError, WeheatRateLimited, WeheatUnavailable
from .models import (
    EnergyTotals,
    HeatPumpSummary,
    LatestLog,
    parse_energy_totals,
    parse_latest_log,
    parse_pumps,
)

USER_AGENT = f"KD-Energy-Control/{VERSION}"


class WeheatClient:
    """Leest pompen, de laatste log en de energietotalen."""

    def __init__(
        self,
        base_url: str,
        tokens: TokenManager,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 20.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.tokens = tokens
        self.transport = transport
        self.timeout_s = timeout_s

    # -- endpoints ------------------------------------------------------------

    async def list_pumps(self) -> list[HeatPumpSummary]:
        payload = await self._get("/api/v1/heat-pumps", params={"page": 1, "pageSize": 1000, "state": 3})
        return parse_pumps(payload)

    async def latest_log(self, heat_pump_id: str) -> LatestLog:
        payload = await self._get(f"/api/v1/heat-pumps/{heat_pump_id}/logs/latest")
        return parse_latest_log(payload)

    async def energy_totals(self, heat_pump_id: str) -> EnergyTotals:
        payload = await self._get(f"/api/v1/energy-logs/{heat_pump_id}/total")
        return parse_energy_totals(payload)

    async def current_user(self) -> dict[str, object]:
        payload = await self._get("/api/v1/users/me")
        return payload if isinstance(payload, dict) else {}

    # -- transport ------------------------------------------------------------

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> object:
        token = await self.tokens.access_token()
        response = await self._request(path, params, token)
        if response.status_code == 401:
            token = await self.tokens.access_token(force=True)
            response = await self._request(path, params, token)
        return self._decode(path, response)

    async def _request(
        self,
        path: str,
        params: dict[str, Any] | None,
        token: str,
    ) -> httpx.Response:
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout_s) as client:
                return await client.get(
                    f"{self.base_url}{path}",
                    params=params,
                    headers={
                        "Accept": "application/json",
                        "Authorization": f"Bearer {token}",
                        "User-Agent": USER_AGENT,
                    },
                )
        except httpx.HTTPError as exc:
            raise WeheatUnavailable(f"Weheat niet bereikbaar: {exc}") from exc

    @staticmethod
    def _decode(path: str, response: httpx.Response) -> object:
        if response.status_code == 429:
            raise WeheatRateLimited(
                "Weheat vraagt om langzamer te pollen",
                retry_after_s=_retry_after(response),
            )
        if response.status_code >= 500:
            raise WeheatUnavailable(f"Weheat storing (HTTP {response.status_code})")
        if response.status_code in (401, 403):
            raise WeheatAuthError("Weheat weigert het token; log opnieuw in")
        if response.status_code == 404:
            raise WeheatError(f"Weheat: {path} niet gevonden")
        if response.status_code >= 400:
            raise WeheatError(f"Weheat: HTTP {response.status_code} op {path}")
        try:
            return response.json()
        except ValueError as exc:
            raise WeheatUnavailable("Weheat gaf geen JSON terug") from exc


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(1.0, float(raw))
    except ValueError:
        return None


__all__ = ["USER_AGENT", "WeheatClient"]
