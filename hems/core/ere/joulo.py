"""Joulo ERE API-client.

Documentatie: https://developer.joulo.nl/
De persoonlijke API-token wordt als Bearer-token verstuurd. De token wordt
nooit gelogd of in foutmeldingen opgenomen.
"""

from __future__ import annotations

from typing import Any

import httpx


class JouloError(RuntimeError):
    """Joulo is onbereikbaar of heeft de aanvraag geweigerd."""


class JouloClient:
    def __init__(
        self,
        token: str,
        base_url: str = "https://api.joulo.nl/functions/v1/api",
        timeout_s: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        token = token.strip()
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        self.token = token
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.transport = transport

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not self.token:
            raise JouloError("Joulo API-token ontbreekt")
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        url = f"{self.base_url}/{path.lstrip('/')}"
        try:
            async with httpx.AsyncClient(
                headers=headers,
                timeout=self.timeout_s,
                transport=self.transport,
            ) as client:
                response = await client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise JouloError(f"Joulo-verbinding mislukt: {exc.__class__.__name__}") from exc
        if response.status_code in (401, 403):
            raise JouloError("Joulo API-token is ongeldig of heeft onvoldoende rechten")
        if response.status_code >= 400:
            raise JouloError(f"Joulo API-fout: HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError as exc:
            raise JouloError("Joulo gaf geen geldige JSON terug") from exc

    async def ere_position(self, year: int | None = None) -> dict[str, Any]:
        params = {"year": year} if year is not None else None
        data = await self._get("/ere-position", params=params)
        if not isinstance(data, dict):
            raise JouloError("Onverwacht ERE-position-antwoord")
        return data

    async def chargers(self) -> dict[str, Any]:
        data = await self._get("/chargers")
        return data if isinstance(data, dict) else {"chargers": data}

    async def energy(self) -> dict[str, Any]:
        data = await self._get("/energy")
        return data if isinstance(data, dict) else {"data": data}

    async def sessions(self, limit: int = 100) -> dict[str, Any]:
        data = await self._get("/sessions", params={"limit": max(1, min(1000, int(limit)))})
        return data if isinstance(data, dict) else {"sessions": data}


async def fetch_ere_price(
    url: str = "https://joulo.nl/api/ere-price",
    timeout_s: float = 10.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Publieke wekelijkse ERE-marktprijs; geen token nodig."""
    try:
        async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as client:
            response = await client.get(url)
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise JouloError(f"ERE-prijsfeed onbereikbaar: {exc.__class__.__name__}") from exc
    if not isinstance(data, dict) or data.get("ok") is False:
        raise JouloError(data.get("message", "ERE-prijsfeed gaf een fout terug") if isinstance(data, dict) else "Ongeldige ERE-prijsfeed")
    return data
