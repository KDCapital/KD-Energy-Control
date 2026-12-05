"""Lokale Marstek Open API (JSON over UDP).

De Open API is de primaire route: hij werkt op WiFi en LAN, is model-
onafhankelijk en heeft een apparaatzijdige lease via ``passive_cfg.cd_time``.
De client is bewust klein en dependency-vrij; hij lijkt op de officiële
``aiomarstek``-client maar bevat alleen wat de HEMS nodig heeft.

Belangrijke eigenschappen van de firmware:

* één request tegelijk; na een antwoord moet de unit even stilte hebben
  (circa 2,5 s op WiFi, minder op LAN);
* antwoorden worden op request-id gematcht;
* ``bat_power`` is positief bij laden en negatief bij ontladen.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
import time
from typing import Any

from .client import DiscoveredMarstek, MarstekError
from .models import (
    MarstekStatus,
    apply_bat_status,
    apply_device_info,
    apply_es_status,
    apply_mode,
    apply_sys_info,
    detect_model,
)

logger = logging.getLogger(__name__)

DEFAULT_PORT = 30000
DISCOVERY_METHOD = "Marstek.GetDevice"
TRUTHY = {True, "true", "True", "ture", "Ture"}


class MarstekUDPClient:
    """Eén UDP-verbinding met één Marstek-unit."""

    def __init__(
        self,
        host: str,
        *,
        port: int = DEFAULT_PORT,
        timeout_s: float = 4.0,
        request_gap_s: float = 2.5,
        local_port: int = 0,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.timeout_s = max(0.5, float(timeout_s))
        self.request_gap_s = max(0.0, float(request_gap_s))
        self.local_port = int(local_port)
        self._sock: socket.socket | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = asyncio.Lock()
        self._request_id = 0
        self._last_response = 0.0

    async def start(self) -> None:
        if self._sock is not None:
            return
        if not self.host:
            raise MarstekError("Open API: host ontbreekt")
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        if self.local_port:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", self.local_port))
        except OSError as exc:
            sock.close()
            raise MarstekError(f"Open API: lokale UDP-poort binden mislukt: {exc}") from exc
        self._sock = sock
        self._loop = loop

    async def close(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is not None:
            with contextlib.suppress(Exception):
                sock.close()

    async def _wait_gap(self) -> None:
        if not self.request_gap_s or not self._last_response:
            return
        remaining = self.request_gap_s - (time.monotonic() - self._last_response)
        if remaining > 0:
            await asyncio.sleep(remaining)

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """Stuur één request en wacht op het bijbehorende antwoord."""
        if self._sock is None or self._loop is None:
            raise MarstekError("Open API-client is niet gestart")
        timeout = self.timeout_s if timeout_s is None else max(0.2, timeout_s)
        async with self._lock:
            await self._wait_gap()
            self._request_id = (self._request_id + 1) & 0x7FFFFFFF
            request_id = self._request_id
            payload = json.dumps(
                {
                    "id": request_id,
                    "method": method,
                    "params": dict(params or {}),
                }
            ).encode("utf-8")
            try:
                await asyncio.wait_for(
                    self._loop.sock_sendto(self._sock, payload, (self.host, self.port)),
                    timeout=timeout,
                )
            except TimeoutError as exc:
                raise MarstekError(f"{method}: verzenden time-out") from exc
            except OSError as exc:
                raise MarstekError(f"{method}: verzenden mislukt: {exc}") from exc

            deadline = self._loop.time() + timeout
            while True:
                remaining = deadline - self._loop.time()
                if remaining <= 0:
                    raise MarstekError(f"{method}: geen antwoord binnen {timeout:.1f} s")
                try:
                    data, address = await asyncio.wait_for(
                        self._loop.sock_recvfrom(self._sock, 8192),
                        timeout=remaining,
                    )
                except TimeoutError as exc:
                    raise MarstekError(f"{method}: geen antwoord binnen {timeout:.1f} s") from exc
                except OSError as exc:
                    raise MarstekError(f"{method}: ontvangen mislukt: {exc}") from exc
                if address[0] != self.host:
                    # Een antwoord van een andere unit hoort niet bij deze
                    # verbinding; negeren in plaats van verkeerd toewijzen.
                    continue
                try:
                    message = json.loads(data.decode("utf-8", errors="replace"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if not isinstance(message, dict):
                    continue
                if message.get("id") != request_id:
                    continue
                self._last_response = time.monotonic()
                error = message.get("error")
                if error:
                    raise MarstekError(f"{method}: apparaatfout {error}")
                result = message.get("result")
                if isinstance(result, dict):
                    return result
                if isinstance(result, list):
                    return {"values": result}
                if result is None:
                    return {}
                return {"value": result}

    async def get_device(self) -> dict[str, Any]:
        return await self.request(DISCOVERY_METHOD, {"ble_mac": "0"})

    async def get_es_status(self) -> dict[str, Any]:
        return await self.request("ES.GetStatus", {"id": 0})

    async def get_bat_status(self) -> dict[str, Any]:
        return await self.request("Bat.GetStatus", {"id": 0})

    async def get_es_mode(self) -> dict[str, Any]:
        return await self.request("ES.GetMode", {"id": 0})

    async def get_sys_info(self) -> dict[str, Any]:
        return await self.request("Sys.GetInfo", {"id": 0})

    async def set_mode(
        self,
        mode: str,
        *,
        power_w: float | None = None,
        cd_time_min: int | None = None,
    ) -> None:
        config: dict[str, Any] = {"mode": mode}
        if mode == "Passive":
            config["passive_cfg"] = {
                "power": round(power_w or 0.0),
                "cd_time": cd_time_min or 1,
            }
        elif mode == "Auto":
            config["auto_cfg"] = {"enable": 1}
        elif mode == "AI":
            config["ai_cfg"] = {"enable": 1}
        elif mode == "UPS":
            config["ups_cfg"] = {"enable": 1}
        # Kleine settle-tijd: sommige firmware dropt een write die direct na
        # een poll aankomt.
        await asyncio.sleep(0.3)
        result = await self.request("ES.SetMode", {"id": 0, "config": config})
        if result.get("set_result") not in TRUTHY:
            raise MarstekError(f"ES.SetMode {mode}: apparaat weigerde de opdracht")


class UdpMarstekClient:
    """Open API-implementatie van de client-interface."""

    def __init__(
        self,
        host: str,
        *,
        port: int = DEFAULT_PORT,
        timeout_s: float = 4.0,
        request_gap_s: float = 2.5,
        local_port: int = 0,
        poll_extras_every: int = 5,
    ) -> None:
        self.host = host
        self.port = int(port)
        self._udp = MarstekUDPClient(
            host,
            port=port,
            timeout_s=timeout_s,
            request_gap_s=request_gap_s,
            local_port=local_port,
        )
        self._status = MarstekStatus()
        self._poll_count = 0
        self._extras_every = max(1, int(poll_extras_every))

    @property
    def transport_name(self) -> str:
        return "openapi"

    async def start(self) -> None:
        await self._udp.start()
        device = await self._udp.get_device()
        apply_device_info(self._status, device)
        await self._read_es()
        await self._read_mode()

    async def close(self) -> None:
        await self._udp.close()

    async def read_register_block(self, address: int, count: int) -> list[int]:
        raise MarstekError("Open API heeft geen registerdiagnostiek; gebruik Modbus")

    async def _read_es(self) -> None:
        apply_es_status(self._status, await self._udp.get_es_status())

    async def _read_mode(self) -> None:
        apply_mode(self._status, await self._udp.get_es_mode())

    async def _read_extras(self) -> None:
        with contextlib.suppress(MarstekError):
            apply_bat_status(self._status, await self._udp.get_bat_status())
        with contextlib.suppress(MarstekError):
            apply_sys_info(self._status, await self._udp.get_sys_info())

    async def read_status(self) -> MarstekStatus:
        self._poll_count += 1
        await self._read_es()
        with contextlib.suppress(MarstekError):
            # ES.GetMode is nuttig voor mode-drift, maar niet elke firmware
            # ondersteunt het; een ontbrekende mode mag de meting niet blokkeren.
            await self._read_mode()
        if self._poll_count % self._extras_every == 1:
            await self._read_extras()
        status = self._status
        if not status.model_label:
            model = detect_model(status.model, (status.capacity_kwh or 0.0) * 1000.0 or None)
            status.model_label = model.label
        return status

    async def set_power(self, power_w: float, duration_s: float) -> None:
        minutes = max(1, min(1440, round(duration_s / 60.0 + 0.49)))
        await self._udp.set_mode("Passive", power_w=power_w, cd_time_min=minutes)

    async def release(self, *, idle: bool) -> None:
        if idle:
            # 0 W passive met een ruime lease: de unit blijft stil tot de
            # HEMS weer stuurt of de lease verloopt.
            await self._udp.set_mode("Passive", power_w=0.0, cd_time_min=60)
        else:
            await self._udp.set_mode("Auto")


async def discover_devices(
    *,
    hosts: list[str] | None = None,
    port: int = DEFAULT_PORT,
    timeout_s: float = 3.0,
) -> list[DiscoveredMarstek]:
    """Zoek Marstek-units via UDP-broadcast of een expliciete hostlijst."""
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.setblocking(False)
    found: dict[str, DiscoveredMarstek] = {}
    try:
        sock.bind(("0.0.0.0", 0))
        payload = json.dumps(
            {"id": 1, "method": DISCOVERY_METHOD, "params": {"ble_mac": "0"}}
        ).encode("utf-8")
        targets = [host for host in (hosts or []) if host] or ["255.255.255.255"]
        for target in targets:
            with contextlib.suppress(OSError):
                await loop.sock_sendto(sock, payload, (target, int(port)))
        deadline = loop.time() + max(0.5, float(timeout_s))
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                data, address = await asyncio.wait_for(
                    loop.sock_recvfrom(sock, 8192), timeout=remaining
                )
            except TimeoutError:
                break
            except OSError:
                break
            try:
                message = json.loads(data.decode("utf-8", errors="replace"))
            except (ValueError, UnicodeDecodeError):
                continue
            result = message.get("result") if isinstance(message, dict) else None
            if not isinstance(result, dict):
                continue
            device_type = str(result.get("device_type") or result.get("device") or "")
            version = str(result.get("version") or result.get("ver") or "")
            mac = str(result.get("mac") or result.get("ble_mac") or "")
            ip = address[0]
            key = mac or ip
            model = detect_model(device_type)
            found[key] = DiscoveredMarstek(
                host=ip,
                port=int(port),
                device_type=device_type,
                version=version,
                mac=mac,
                ip=str(result.get("ip") or ip),
                name=model.label,
                metadata={
                    "device_type": device_type,
                    "version": version,
                    "mac": mac,
                    "ip": ip,
                },
            )
    finally:
        sock.close()
    return list(found.values())
