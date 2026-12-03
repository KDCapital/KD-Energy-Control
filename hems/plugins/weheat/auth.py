"""Inloggen en verversen bij Weheat (Keycloak, OAuth2 password grant).

Er wordt nooit een wachtwoord opgeslagen: ``login()`` wisselt het eenmalig in
voor een access- en refresh-token, waarna alleen die tokens in een bestand met
mode 0600 staan. De rest van de plugin werkt uitsluitend met het access-token.

De community-client (``WeheatCommunityAPI``) is publiek en gebruikt geen secret.
Voor de third-party-route kunnen client-ID, secret en token-URL via de
adapteropties worden overschreven.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import httpx

from ...core.timeutil import UTC
from .._common.tokens import TokenBundle, TokenStore
from .errors import WeheatAuthError, WeheatRateLimited, WeheatUnavailable

DEFAULT_TOKEN_URL = "https://auth.weheat.nl/auth/realms/Weheat/protocol/openid-connect/token"
DEFAULT_CLIENT_ID = "WeheatCommunityAPI"
DEFAULT_API_BASE = "https://api.weheat.nl"
REFRESH_MARGIN_S = 60.0


class TokenManager:
    """Beheert één tokenbestand en houdt het access-token geldig."""

    def __init__(
        self,
        store: TokenStore,
        *,
        client_id: str = DEFAULT_CLIENT_ID,
        client_secret: str = "",
        api_base: str = DEFAULT_API_BASE,
        token_url: str = DEFAULT_TOKEN_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 15.0,
    ) -> None:
        self.store = store
        self.client_id = client_id
        self.client_secret = client_secret
        self.api_base = api_base.rstrip("/")
        self.token_url = token_url
        self.transport = transport
        self.timeout_s = timeout_s
        self._lock = asyncio.Lock()

    # -- inloggen -------------------------------------------------------------

    async def login(self, username: str, password: str) -> TokenBundle:
        payload = {
            "grant_type": "password",
            "client_id": self.client_id,
            "username": username,
            "password": password,
            "scope": "openid offline_access",
        }
        response = await self._post(payload)
        bundle = self._bundle_from_response(response, account=username.strip())
        self.store.save(bundle)
        return bundle

    async def refresh(self) -> TokenBundle:
        current = self.store.load()
        if current is None or not current.refresh_token:
            raise WeheatAuthError("Geen refresh token; log opnieuw in bij Weheat")
        payload = {
            "grant_type": "refresh_token",
            "client_id": current.client_id or self.client_id,
            "refresh_token": current.refresh_token,
        }
        response = await self._post(payload)
        bundle = self._bundle_from_response(
            response,
            account=current.account,
            fallback_refresh=current.refresh_token,
        )
        self.store.save(bundle)
        return bundle

    async def access_token(self, *, force: bool = False) -> str:
        async with self._lock:
            bundle = self.store.load()
            if bundle is None or not bundle.access_token:
                raise WeheatAuthError("Nog niet ingelogd bij Weheat")
            if force or bundle.is_expired(REFRESH_MARGIN_S):
                bundle = await self.refresh()
            return bundle.access_token

    def current(self) -> TokenBundle | None:
        return self.store.load()

    def status(self) -> dict[str, Any]:
        bundle = self.current()
        if bundle is None:
            return {"logged_in": False, "account": "", "expires_at": None}
        data = bundle.without_secrets()
        return {"logged_in": bool(bundle.access_token or bundle.refresh_token), **data}

    # -- intern ---------------------------------------------------------------

    async def _post(self, payload: dict[str, str]) -> dict[str, Any]:
        data = dict(payload)
        if self.client_secret and "client_secret" not in data:
            data["client_secret"] = self.client_secret
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout_s) as client:
                response = await client.post(
                    self.token_url,
                    data=data,
                    headers={"Accept": "application/json"},
                )
        except httpx.HTTPError as exc:
            raise WeheatUnavailable(f"Weheat-auth niet bereikbaar: {exc}") from exc

        if response.status_code == 429:
            raise WeheatRateLimited(
                "Weheat vraagt om langzamer in te loggen",
                retry_after_s=_retry_after(response),
            )
        if response.status_code >= 500:
            raise WeheatUnavailable(f"Weheat-auth storing (HTTP {response.status_code})")
        if response.status_code >= 400:
            detail = _error_detail(response)
            raise WeheatAuthError(f"Weheat weigert de login: {detail}")
        try:
            body = response.json()
        except ValueError as exc:
            raise WeheatUnavailable("Weheat-auth gaf geen JSON terug") from exc
        if not isinstance(body, dict) or not body.get("access_token"):
            raise WeheatAuthError("Weheat gaf geen access token terug")
        return body

    def _bundle_from_response(
        self,
        response: dict[str, Any],
        *,
        account: str,
        fallback_refresh: str = "",
    ) -> TokenBundle:
        expires_in = response.get("expires_in")
        try:
            lifetime = float(expires_in) if expires_in is not None else 300.0
        except (TypeError, ValueError):
            lifetime = 300.0
        return TokenBundle(
            access_token=str(response.get("access_token") or ""),
            refresh_token=str(response.get("refresh_token") or fallback_refresh),
            expires_at=datetime.now(UTC) + timedelta(seconds=max(30.0, lifetime)),
            client_id=self.client_id,
            client_secret=self.client_secret,
            account=account,
            api_base=self.api_base,
        )


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(1.0, float(raw))
    except ValueError:
        return None


def _error_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"
    if isinstance(body, dict):
        return str(body.get("error_description") or body.get("error") or f"HTTP {response.status_code}")
    return f"HTTP {response.status_code}"


__all__ = [
    "DEFAULT_API_BASE",
    "DEFAULT_CLIENT_ID",
    "DEFAULT_TOKEN_URL",
    "REFRESH_MARGIN_S",
    "TokenManager",
]
