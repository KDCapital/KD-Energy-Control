"""Kleine aiohttp-client voor de HomeWizard v2 API.

De P1-meter gebruikt HTTPS met een certificaat op hostnaam
``appliance/p1dongle/<serial>``. aiohttp ondersteunt per request een afwijkende
``server_hostname``; daarmee blijft certificaatvalidatie mogelijk ondanks dat we
het apparaat via zijn IP aanspreken.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import ssl
import tempfile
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


def certificate_names(der: bytes) -> list[str]:
    """Lees CN en DNS-SAN's uit een DER-certificaat."""
    pem = ssl.DER_cert_to_PEM_cert(der)
    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as handle:
        handle.write(pem)
        path = handle.name
    try:
        decoded = ssl._ssl._test_decode_cert(path)  # type: ignore[attr-defined]
    finally:
        with contextlib.suppress(OSError):
            os.unlink(path)
    names: list[str] = []
    for kind, value in decoded.get("subjectAltName", ()):
        if kind == "DNS":
            names.append(str(value))
    for rdn in decoded.get("subject", ()):
        for key, value in rdn:
            if key == "commonName":
                names.append(str(value))
    result: list[str] = []
    for name in names:
        if name and name not in result:
            result.append(name)
    return result


def known_hostnames(serial: str) -> list[str]:
    serial = serial.strip().lower()
    if not serial:
        return []
    return [
        f"appliance/p1dongle/{serial}",
        f"appliance/HWE-P1/{serial}",
        f"appliance/p1meter/{serial}",
        f"appliance/{serial}",
    ]


async def probe_verified_hostname(
    host: str,
    port: int,
    hostname: str,
    timeout_s: float = 3.0,
) -> bool:
    """Test of *hostname* met de HomeWizard-CA geldig is."""
    context = _ssl_context(True)
    writer: asyncio.StreamWriter | None = None
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=context, server_hostname=hostname),
            timeout=timeout_s,
        )
        return True
    except (OSError, TimeoutError, ssl.SSLError):
        return False
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


async def discover_tls_hostname(
    host: str,
    port: int,
    timeout_s: float = 3.0,
    expected_serial: str = "",
) -> tuple[str, list[str]]:
    """Haal het certificaat op en kies de exacte HomeWizard-hostnaam.

    De eerste verbinding is bewust zonder certificaatvalidatie: we leren alleen
    welke naam in het certificaat staat. De daaropvolgende API-request wordt met
    de HomeWizard-CA én die exacte naam gevalideerd. Zo werkt het ook als
    HomeWizard de productnaam in het certificaat wijzigt.
    """
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    serial_key = expected_serial.strip().lower()
    sni_options = [host, *known_hostnames(expected_serial)]
    all_names: list[str] = []
    candidates: list[str] = []
    for sni in sni_options:
        writer: asyncio.StreamWriter | None = None
        try:
            _reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port, ssl=context, server_hostname=sni),
                timeout=timeout_s,
            )
            assert writer is not None
            ssl_object = writer.get_extra_info("ssl_object")
            der = ssl_object.getpeercert(binary_form=True) if ssl_object else None
        except (OSError, TimeoutError, ssl.SSLError):
            continue
        finally:
            if writer is not None:
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()
        if not der:
            continue
        names = certificate_names(der)
        for name in names:
            if name not in all_names:
                all_names.append(name)
            if name.lower().startswith("appliance/") and name not in candidates:
                candidates.append(name)
        if serial_key:
            matches = [name for name in candidates if name.lower().endswith(f"/{serial_key}")]
            if matches:
                return matches[0], all_names
        elif candidates:
            return candidates[0], all_names
    if serial_key and candidates:
        raise HomeWizardError(
            f"Certificaat bevat geen hostnaam voor serienummer {expected_serial}: {', '.join(candidates)}"
        )
    return (candidates[0] if candidates else ""), all_names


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
        api_version: str = "2",
    ) -> None:
        self.host = host.strip()
        self.port = int(port or 443)
        self.token = token.strip()
        self.serial = serial.strip()
        self.product_type = product_type or "p1dongle"
        self.timeout_s = timeout_s
        self.verify_tls = verify_tls
        self.api_version = str(api_version).strip() or "2"
        self._session: aiohttp.ClientSession | None = None
        self._context: ssl.SSLContext | None = None
        self._hostname = tls_hostname_override or tls_hostname(self.serial, self.product_type) or self.host

    async def start(self) -> None:
        if self._session is not None:
            return
        if self.api_version == "1":
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout_s),
            )
            return
        await self._resolve_tls_hostname()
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

    async def _resolve_tls_hostname(self) -> None:
        try:
            discovered, _names = await discover_tls_hostname(
                self.host,
                self.port,
                self.timeout_s,
                self.serial,
            )
        except HomeWizardError:
            raise
        if discovered:
            self._hostname = discovered
            if not self.serial:
                self.serial = discovered.rsplit("/", 1)[-1]
            return
        if self.serial:
            # Geen certificaatnaam kunnen lezen (bijvoorbeeld door SNI-filtering):
            # probeer de bekende HomeWizard-namen met volledige CA-validatie.
            for candidate in known_hostnames(self.serial):
                if await probe_verified_hostname(self.host, self.port, candidate, self.timeout_s):
                    self._hostname = candidate
                    return
            # Laat de bekende naam proberen en rapporteer de mismatch via TLS.
            self._hostname = tls_hostname(self.serial, self.product_type)

    @property
    def hostname(self) -> str:
        return self._hostname

    @property
    def base_url(self) -> str:
        scheme = "http" if self.api_version == "1" else "https"
        return f"{scheme}://{self.host}:{self.port}"

    def _headers(self, with_token: bool = True) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.api_version == "1":
            return headers
        headers["X-Api-Version"] = "2"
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
        request_kwargs: dict[str, Any] = {}
        if self.api_version != "1":
            assert self._context is not None
            request_kwargs["ssl"] = self._context
            request_kwargs["server_hostname"] = self._hostname
        try:
            async with self._session.request(
                method,
                f"{self.base_url}{path}",
                headers=self._headers(with_token),
                json=json_body,
                **request_kwargs,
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
        path = "/api/v1/data" if self.api_version == "1" else "/api/measurement"
        status, payload = await self._request("GET", path)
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
