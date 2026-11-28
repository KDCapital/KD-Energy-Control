"""mDNS- en subnetdetectie voor HomeWizard P1-meters (API v2)."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import ssl
import tempfile
import time
from typing import Any

import aiohttp

from ..contract import DiscoveredDevice, PairingResult, PluginContext
from .client import HomeWizardAuthError, HomeWizardClient, HomeWizardError
from .models import parse_device_info

logger = logging.getLogger(__name__)

SERVICE_TYPE = "_homewizard._tcp.local."
PRODUCT_HINTS = ("p1", "p1dongle", "hwe-p1")


def _prop(props: dict[bytes, bytes], key: str) -> str:
    raw = props.get(key.encode())
    if raw is None:
        return ""
    try:
        return raw.decode("utf-8", errors="replace")
    except AttributeError:
        return str(raw)


def _device_from_props(info: Any) -> DiscoveredDevice | None:
    props: dict[bytes, bytes] = dict(info.properties or {})
    product_type = _prop(props, "product_type").lower()
    product_name = _prop(props, "product_name")
    identifier = _prop(props, "id")
    serial = _prop(props, "serial")
    text = " ".join((product_type, product_name.lower(), identifier.lower()))
    if not any(hint in text for hint in PRODUCT_HINTS):
        return None
    if not serial and identifier.startswith("appliance/"):
        serial = identifier.rsplit("/", 1)[-1]
    addresses = [address for address in (info.parsed_addresses() or []) if ":" not in address]
    if not addresses:
        return None
    return DiscoveredDevice(
        plugin_id="homewizard_p1",
        device_id=serial or identifier or addresses[0],
        host=addresses[0],
        port=int(info.port or 443),
        name=product_name or "HomeWizard P1",
        product="P1 Meter",
        serial=serial,
        api_version=_prop(props, "api_version") or "2",
        auth_required=True,
        verified=True,
        metadata={
            "product_type": product_type or "p1dongle",
            "mdns_id": identifier,
            "tls_hostname": identifier or f"appliance/{product_type or 'p1dongle'}/{serial}",
            "source": "mdns",
        },
    )


def _mdns_scan(timeout_s: float) -> list[DiscoveredDevice]:
    try:
        from zeroconf import ServiceBrowser, ServiceStateChange, Zeroconf
    except ImportError:
        return []

    found: dict[str, DiscoveredDevice] = {}

    def on_change(zeroconf: Zeroconf, service_type: str, name: str, state_change: ServiceStateChange) -> None:
        if state_change is not ServiceStateChange.Added:
            return
        try:
            info = zeroconf.get_service_info(service_type, name, timeout=1000)
        except Exception:
            return
        if info is None:
            return
        device = _device_from_props(info)
        if device is not None:
            found[device.device_id] = device

    zeroconf = Zeroconf()
    browser = ServiceBrowser(zeroconf, SERVICE_TYPE, handlers=[on_change])
    try:
        time.sleep(min(max(timeout_s, 1.0), 8.0))
    finally:
        browser.cancel()
        zeroconf.close()
    return list(found.values())


def _certificate_hostname(der: bytes) -> str:
    pem = ssl.DER_cert_to_PEM_cert(der)
    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as handle:
        handle.write(pem)
        path = handle.name
    try:
        decoded = ssl._ssl._test_decode_cert(path)  # type: ignore[attr-defined]
    finally:
        import os

        with contextlib.suppress(OSError):
            os.unlink(path)
    for rdn in decoded.get("subject", ()):
        for key, value in rdn:
            if key == "commonName":
                return str(value)
    return ""


async def _probe_host(host: str, timeout_s: float = 0.45) -> DiscoveredDevice | None:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    writer = None
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, 443, ssl=context, server_hostname=host),
            timeout=timeout_s,
        )
        ssl_object = writer.get_extra_info("ssl_object")
        if ssl_object is None:
            return None
        der = ssl_object.getpeercert(binary_form=True)
        if not der:
            return None
        hostname = _certificate_hostname(der)
        if "appliance/p1dongle/" not in hostname.lower():
            return None
        serial = hostname.rsplit("/", 1)[-1]
        return DiscoveredDevice(
            plugin_id="homewizard_p1",
            device_id=serial or host,
            host=host,
            port=443,
            name="HomeWizard P1",
            product="P1 Meter",
            serial=serial,
            api_version="2",
            auth_required=True,
            verified=False,
            metadata={"source": "subnet-scan", "hostname": hostname, "tls_hostname": hostname},
            warnings=["Gevonden via subnet-scan; certificaatketen wordt bij koppeling gevalideerd."],
        )
    except (OSError, TimeoutError, ssl.SSLError, ValueError):
        return None
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


async def _subnet_scan(subnet: str, timeout_s: float) -> list[DiscoveredDevice]:
    network = ipaddress.ip_network(subnet, strict=False)
    if network.version != 4:
        raise ValueError("subnet moet IPv4 zijn")
    if network.num_addresses > 256:
        raise ValueError("subnet mag maximaal een /24 zijn")
    hosts = list(network.hosts())
    semaphore = asyncio.Semaphore(32)

    async def probe(host: Any) -> DiscoveredDevice | None:
        async with semaphore:
            return await _probe_host(str(host), timeout_s=min(0.6, max(0.2, timeout_s / 4)))

    results = await asyncio.gather(*(probe(host) for host in hosts), return_exceptions=True)
    return [result for result in results if isinstance(result, DiscoveredDevice)]


class HomeWizardDiscovery:
    async def discover(self, context: PluginContext) -> list[DiscoveredDevice]:
        devices: dict[str, DiscoveredDevice] = {}
        try:
            for device in await asyncio.to_thread(_mdns_scan, context.timeout_s):
                devices[device.device_id] = device
        except Exception as exc:
            logger.warning("HomeWizard mDNS-scan mislukt: %s", exc)
        if context.subnet:
            try:
                for device in await _subnet_scan(context.subnet, context.timeout_s):
                    devices.setdefault(device.device_id, device)
            except (ValueError, TypeError) as exc:
                logger.warning("HomeWizard subnet-scan mislukt: %s", exc)
        return list(devices.values())

    async def pair(
        self,
        host: str,
        port: int = 443,
        serial: str = "",
        product: str = "",
        tls_hostname: str = "",
    ) -> PairingResult:
        if not host:
            return PairingResult(status="error", message="Geen IP-adres opgegeven")
        # Zonder mDNS-serial is de certificaathostnaam nog niet bekend. Voor de
        # eenmalige koppeling accepteren we het self-signed certificaat; daarna
        # wordt de echte serial vastgelegd en is validatie wel mogelijk.
        client = HomeWizardClient(
            host,
            port,
            serial=serial,
            product_type="p1dongle",
            timeout_s=6.0,
            verify_tls=bool(serial),
            tls_hostname_override=tls_hostname,
        )
        try:
            status, payload = await client.request_token()
            if status == 403:
                return PairingResult(
                    status="button_required",
                    message="Druk één keer op de knop van de P1-meter en probeer het daarna opnieuw.",
                )
            if status != 200 or not isinstance(payload, dict) or not payload.get("token"):
                return PairingResult(status="error", message=f"HomeWizard gaf HTTP {status} bij het koppelen")
            token = str(payload["token"])
            client.token = token
            serial_value = serial
            product_name = product or "HomeWizard P1"
            api_version = "2"
            hostname = ""
            try:
                info_payload = await client.device_info()
                info = parse_device_info(info_payload)
                serial_value = info.serial or serial_value
                product_name = info.product_name or product_name
                api_version = info.api_version or api_version
                hostname = f"appliance/{info.product_type or 'p1dongle'}/{serial_value}"
            except HomeWizardError:
                hostname = f"appliance/p1dongle/{serial_value}" if serial_value else ""
            device = DiscoveredDevice(
                plugin_id="homewizard_p1",
                device_id=serial_value or host,
                host=host,
                port=port,
                name=product_name,
                product="P1 Meter",
                serial=serial_value,
                api_version=api_version,
                auth_required=True,
                verified=bool(serial),
                metadata={"source": "pairing", "product_type": "p1dongle", "tls_hostname": hostname},
            )
            return PairingResult(status="paired", message="P1-meter gekoppeld", token=token, device=device, hostname=hostname)
        except HomeWizardAuthError as exc:
            return PairingResult(status="error", message=str(exc))
        except (HomeWizardError, aiohttp.ClientError, TimeoutError) as exc:
            return PairingResult(status="error", message=f"Koppelen mislukt: {exc}")
        finally:
            await client.close()
