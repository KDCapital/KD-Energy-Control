"""OAuth2-login en tokenbeheer voor Weheat (Keycloak).

Weheat heeft de oude gedeelde client gesloten. De officiële route is een eigen
client (client ID + secret) van Weheat support, met een login op de Weheat-pagina
zelf. Er komt dus nooit een Weheat-wachtwoord in deze app.

Twee stromen worden ondersteund:

* **Apparaatcode** ( voorkeur): de gebruiker opent de Weheat-pagina, voert een
  code in en de app polt tot het account is gekoppeld. Geen redirect-URI nodig;
  dat werkt ook achter een Home Assistant Ingress.
* **Autorisatiecode met PKCE**: als de client geen apparaatcode toestaat. De
  plugin opent de Weheat-login in een popup; de terugkeer-URL wordt geplakt
  (of via de callback van de app opgevangen).

Alleen tokens worden bewaard, in een bestand met mode 0600. Client-secret en
refresh-token staan nooit in ``config.json``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from ...core.timeutil import UTC
from .._common.tokens import TokenBundle, TokenStore
from .errors import WeheatAuthError, WeheatRateLimited, WeheatUnavailable

AUTH_BASE = "https://auth.weheat.nl/auth/realms/Weheat/protocol/openid-connect"
DEFAULT_TOKEN_URL = f"{AUTH_BASE}/token"
DEFAULT_AUTHORIZE_URL = f"{AUTH_BASE}/auth"
DEFAULT_DEVICE_URL = f"{AUTH_BASE}/auth/device"
DEFAULT_API_BASE = "https://api.weheat.nl/third_party"
DEFAULT_SCOPE = "openid offline_access"
REFRESH_MARGIN_S = 60.0


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def pkce_pair() -> tuple[str, str]:
    """Return (verifier, S256 challenge)."""
    verifier = _base64url(secrets.token_bytes(64))
    challenge = _base64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


class TokenManager:
    """Beheert één tokenbestand, login en verversing."""

    def __init__(
        self,
        store: TokenStore,
        *,
        client_id: str,
        client_secret: str = "",
        api_base: str = DEFAULT_API_BASE,
        token_url: str = DEFAULT_TOKEN_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 20.0,
    ) -> None:
        self.store = store
        self.client_id = client_id
        self.client_secret = client_secret
        self.api_base = api_base.rstrip("/")
        self.token_url = token_url
        self.transport = transport
        self.timeout_s = timeout_s
        self._lock = asyncio.Lock()

    # -- autorisatiecode ------------------------------------------------------

    async def exchange_code(self, code: str, redirect_uri: str, verifier: str) -> TokenBundle:
        payload = {
            "grant_type": "authorization_code",
            "client_id": self.client_id,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }
        body = await self._post(payload)
        bundle = self._bundle_from_response(body)
        self.store.save(bundle)
        return bundle

    def authorize_url(self, authorize_url: str, redirect_uri: str, state: str, challenge: str) -> str:
        query = urlencode(
            {
                "client_id": self.client_id,
                "response_type": "code",
                "scope": DEFAULT_SCOPE,
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{authorize_url}?{query}"

    # -- apparaatcode ---------------------------------------------------------

    async def device_authorization(self, device_url: str) -> dict[str, Any]:
        payload: dict[str, str] = {"client_id": self.client_id, "scope": DEFAULT_SCOPE}
        if self.client_secret:
            payload["client_secret"] = self.client_secret
        status, body = await self._post_raw(payload, url=device_url)
        if status == 429:
            raise WeheatRateLimited("Weheat vraagt om langzamer in te loggen")
        if status >= 500:
            raise WeheatUnavailable(f"Weheat-auth storing (HTTP {status})")
        if status >= 400 or not body.get("device_code"):
            detail = body.get("error_description") or body.get("error") or f"HTTP {status}"
            raise WeheatAuthError(f"Weheat weigert de apparaatlogin: {detail}")
        return body

    async def device_token(self, device_code: str) -> tuple[str, TokenBundle | None]:
        """Poll het token-endpoint; retourneert ``ok``, ``pending`` of ``slow_down``."""
        payload = {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": device_code,
            "client_id": self.client_id,
        }
        status, body = await self._post_raw(payload)
        if status == 200 and body.get("access_token"):
            bundle = self._bundle_from_response(body)
            self.store.save(bundle)
            return "ok", bundle
        error = str(body.get("error") or "")
        if error == "authorization_pending":
            return "pending", None
        if error == "slow_down":
            return "slow_down", None
        if status == 429:
            raise WeheatRateLimited("Weheat vraagt om langzamer te pollen", retry_after_s=_retry_after(body))
        if status >= 500:
            raise WeheatUnavailable(f"Weheat-auth storing (HTTP {status})")
        detail = body.get("error_description") or error or f"HTTP {status}"
        raise WeheatAuthError(f"Weheat weigert de login: {detail}")

    async def check_client(self) -> dict[str, Any]:
        """Controleer of Weheat deze client kent, zonder dat er iemand inlogt.

        We sturen een autorisatiecode-aanvraag met een ongeldige code. Keycloak
        controleert eerst de client: een onbekende client of fout secret geeft
        ``invalid_client``; een geldige client geeft ``invalid_grant`` (code
        ongeldig) of ``unauthorized_client`` (grant niet toegestaan). Zo weten
        we vóór de login of de client-ID/secret bruikbaar zijn.
        """
        payload = {
            "grant_type": "authorization_code",
            "client_id": self.client_id,
            "code": "kd-energy-control-client-check",
            "redirect_uri": "https://example.invalid/kd-energy-control/callback",
        }
        status, body = await self._post_raw(payload)
        error = str(body.get("error") or "")
        if status == 429:
            raise WeheatRateLimited("Weheat vraagt om langzamer te proberen")
        if status >= 500:
            raise WeheatUnavailable(f"Weheat-auth storing (HTTP {status})")
        if error == "invalid_client" or (status in (401, 403) and not error):
            return {
                "ok": True,
                "accepted": False,
                "error": error or f"HTTP {status}",
                "message": "Weheat kent deze client niet, of het client-secret klopt niet.",
            }
        detail = error or f"HTTP {status}"
        return {
            "ok": True,
            "accepted": True,
            "error": error,
            "message": f"Weheat accepteert deze client (controle: {detail}).",
        }

    # -- tokens ---------------------------------------------------------------

    async def refresh(self) -> TokenBundle:
        current = self.store.load()
        if current is None or not current.refresh_token:
            raise WeheatAuthError("Geen refresh token; log opnieuw in bij Weheat")
        payload = {
            "grant_type": "refresh_token",
            "client_id": current.client_id or self.client_id,
            "refresh_token": current.refresh_token,
        }
        body = await self._post(payload)
        bundle = self._bundle_from_response(body, fallback_refresh=current.refresh_token)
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
        status, body = await self._post_raw(payload)
        if status == 429:
            raise WeheatRateLimited("Weheat vraagt om langzamer in te loggen", retry_after_s=_retry_after(body))
        if status >= 500:
            raise WeheatUnavailable(f"Weheat-auth storing (HTTP {status})")
        if status >= 400:
            detail = body.get("error_description") or body.get("error") or f"HTTP {status}"
            raise WeheatAuthError(f"Weheat weigert de login: {detail}")
        if not body.get("access_token"):
            raise WeheatAuthError("Weheat gaf geen access token terug")
        return body

    async def _post_raw(self, payload: dict[str, str], *, url: str | None = None) -> tuple[int, dict[str, Any]]:
        data = dict(payload)
        if self.client_secret and "client_secret" not in data:
            data["client_secret"] = self.client_secret
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout_s) as client:
                response = await client.post(
                    url or self.token_url,
                    data=data,
                    headers={"Accept": "application/json"},
                )
        except httpx.HTTPError as exc:
            raise WeheatUnavailable(f"Weheat-auth niet bereikbaar: {exc}") from exc
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        return response.status_code, body

    def _bundle_from_response(
        self,
        response: dict[str, Any],
        *,
        fallback_refresh: str = "",
        account: str = "",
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


def _retry_after(body: dict[str, Any]) -> float | None:
    raw = body.get("retry_after")
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return max(1.0, value)


__all__ = [
    "AUTH_BASE",
    "DEFAULT_API_BASE",
    "DEFAULT_AUTHORIZE_URL",
    "DEFAULT_DEVICE_URL",
    "DEFAULT_SCOPE",
    "DEFAULT_TOKEN_URL",
    "REFRESH_MARGIN_S",
    "TokenManager",
    "pkce_pair",
]
