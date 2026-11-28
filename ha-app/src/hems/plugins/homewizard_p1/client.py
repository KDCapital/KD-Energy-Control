"""Kleine aiohttp-client voor de HomeWizard v2 API.

De P1-meter gebruikt HTTPS met een certificaat op hostnaam
``appliance/p1dongle/<serial>``. aiohttp ondersteunt per request een afwijkende
``server_hostname``; daarmee blijft certificaatvalidatie mogelijk ondanks dat we
het apparaat via zijn IP aanspreken.
"""

from __future__ import annotations

import ssl
from pathlib import Path
from typing import Any

import aiohttp

CA_FILE = Path(__file__).with_name("homewizard-ca.pem")


class HomeWizardError(RuntimeError):
    pass


class HomeWizardAuthError(HomeWizardError):
    pass


# HomeWizard gebruikt in het certificaat andere productnamen dan de API:
# de P1 Meter heet daar altijd "p1dongle", ook als /api "HWE-P1" teruggeeft.
CERT_PRODUCT_TYPES = {
    "p1dongle": "p1dongle",
    "hwe-p1": "p1dongle",
    "p1": "p1dongle",
    "p1meter": "p1dongle",
}


def cert_product_type(product_type: str = "p1dongle") -> str:
    return CERT_PRODUCT_TYPES.get((product_type or "").strip().lower(), "p1dongle")


def tls_hostname(serial: str, product_type: str = "p1dongle") -> str:
    serial = serial.strip().lower()
    return f"appliance/{cert_product_type(product_type)}/{serial}" if serial else ""


def _ssl_context(verify: bool, cafile: Path | None = None) -> ssl.SSLContext:
    if not verify:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    ca_path = cafile or CA_FILE
    if not ca_path.exists():
        raise HomeWizardError(f"HomeWizard CA-certificaat ontbreekt: {ca_path}")
    context = ssl.create_default_context(cafile=str(ca_path))
    context.check_hostname = True
    return context


class HomeWizardClient:
    def __init__(
        self,
        host: str,
        port: int = 443,
        token: str = "",
        serial: str = "",
        product_type: str = "p1dongle",
        timeout_s: float = 2.5,
        verify_tls: bool = True,
        tls_hostname_override: str = "",
    ) -> None:
        self.host = host.strip()
        self.port = int(port or 443)
        self.token = token.strip()
        self.serial = serial.strip()
        self.product_type = product_type or "p1dongle"
        self.timeout_s = timeout_s
        self.verify_tls = verify_tls
        self._session: aiohttp.ClientSession | None = None
        self._context: ssl.SSLContext | None = None
        self._hostname = tls_hostname_override or tls_hostname(self.serial, self.product_type) or self.host

    async def start(self) -> None:
        if self._session is not None:
            return
        self._context = _ssl_context(self.verify_tls)
        connector = aiohttp.TCPConnector(ssl=self._context, keepalive_timeout=30.0)
        self._session = aiohttp.ClientSession(
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=self.timeout_s),
        )

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    @property
    def base_url(self) -> str:
        return f"https://{self.host}:{self.port}"

    def _headers(self, with_token: bool = True) -> dict[str, str]:
        headers = {"X-Api-Version": "2", "Accept": "application/json"}
        if with_token:
            if not self.token:
                raise HomeWizardAuthError("HomeWizard-token ontbreekt")
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        with_token: bool = True,
        json_body: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any] | list[Any] | None]:
        if self._session is None:
            await self.start()
        assert self._session is not None
        assert self._context is not None
        try:
            async with self._session.request(
                method,
                f"{self.base_url}{path}",
                headers=self._headers(with_token),
                json=json_body,
                ssl=self._context,
                server_hostname=self._hostname,
            ) as response:
                try:
                    payload = await response.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    payload = None
                if response.status == 401:
                    raise HomeWizardAuthError("HomeWizard wees het token af (401)")
                return response.status, payload
        except aiohttp.ClientError as exc:
            raise HomeWizardError(f"HomeWizard niet bereikbaar: {exc}") from exc
        except TimeoutError as exc:
            raise HomeWizardError("HomeWizard reageerde niet binnen de tijdslimiet") from exc

    async def measurement(self) -> dict[str, Any]:
        status, payload = await self._request("GET", "/api/measurement")
        if status != 200 or not isinstance(payload, dict):
            raise HomeWizardError(f"HomeWizard meting gaf HTTP {status}")
        return payload

    async def device_info(self) -> dict[str, Any]:
        status, payload = await self._request("GET", "/api")
        if status != 200 or not isinstance(payload, dict):
            raise HomeWizardError(f"HomeWizard device-info gaf HTTP {status}")
        return payload

    async def request_token(self, name: str = "local/kd-energy-control") -> tuple[int, dict[str, Any] | list[Any] | None]:
        """Vraag een token aan; 403 betekent dat de fysieke knop nog moet worden ingedrukt."""
        return await self._request("POST", "/api/user", with_token=False, json_body={"name": name})
