"""Discovery van Home Assistant-integraties en hun entiteiten.

De REST-API van Home Assistant kent geen entiteitenregister; de registry is
alleen via de WebSocket-API beschikbaar. Deze module combineert:

* ``config/entity_registry/list`` en ``config/device_registry/list`` via de
  WebSocket (platform/device per entiteit);
* ``GET /api/states`` via REST (huidige waarde, naam, eenheid, device_class).

Zo kan de wizard integraties als "Weheat" tonen en daarna de entiteiten van die
integratie automatisch mappen, zonder dat de gebruiker tientallen entity-ID's
hoeft in te vullen.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

import httpx

#: Entiteiten met deze categorieën zijn diagnostiek/configuratie; die nemen we
#: wel mee in de lijst maar niet in de automatische mapping.
SKIP_CATEGORIES = {"diagnostic", "config"}


def candidate_urls(value: str) -> list[str]:
    """Kandidaat-URL's voor Home Assistant, in probeervolgorde.

    * ``10.0.10.10`` (geen schema) → eerst ``:8123``, dan poort 80;
    * ``http://10.0.10.10`` (expliciet http, geen poort) → eerst poort 80,
      dan ``:8123``;
    * ``https://…`` of een expliciete poort → alleen die URL.
    """
    text = str(value or "").strip().rstrip("/")
    if not text:
        return []
    if "://" not in text:
        try:
            bare_port = urlsplit(f"//{text}").port
        except ValueError:
            return [f"http://{text}"]
        if bare_port is not None:
            return [f"http://{text}"]
        return [f"http://{text}:8123", f"http://{text}"]
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return [text]
    if parts.scheme != "http":
        return [text]
    if port is None and parts.path in ("", "/"):
        return [f"http://{parts.netloc}", f"http://{parts.netloc}:8123"]
    if port == 8123:
        return [text, f"http://{parts.hostname}"]
    if port == 80:
        return [text, f"http://{parts.hostname}:8123"]
    return [text]


def normalize_url(value: str) -> str:
    """Eerste kandidaat: bruikbare URL zonder de gebruiker te laten raden."""
    candidates = candidate_urls(value)
    return candidates[0] if candidates else ""


class HADiscoveryError(RuntimeError):
    """Home Assistant is niet bereikbaar of weigerde de registry."""


async def fetch_states(
    url: str,
    token: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout_s: float = 10.0,
    verify: bool = True,
) -> dict[str, dict[str, Any]]:
    """Alle staten in één REST-call, als ``entity_id -> state``."""
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    url = normalize_url(url)
    try:
        async with httpx.AsyncClient(
            base_url=url, headers=headers, transport=transport, timeout=timeout_s, verify=verify
        ) as client:
            response = await client.get("/api/states")
    except httpx.HTTPError as exc:
        raise HADiscoveryError(f"Home Assistant niet bereikbaar: {exc}") from exc
    if response.status_code in (401, 403):
        raise HADiscoveryError("Home Assistant weigert het token")
    if response.status_code >= 400:
        raise HADiscoveryError(f"Home Assistant gaf HTTP {response.status_code}")
    try:
        rows = response.json()
    except ValueError as exc:
        raise HADiscoveryError("Home Assistant gaf geen JSON terug") from exc
    if not isinstance(rows, list):
        raise HADiscoveryError("Onverwacht antwoord van /api/states")
    return {
        str(row["entity_id"]): row
        for row in rows
        if isinstance(row, dict) and row.get("entity_id")
    }


async def _registry(url: str, token: str, timeout_s: float = 10.0) -> tuple[list[dict], list[dict]]:
    """Haal de entity- en device-registry op via de WebSocket-API."""
    try:
        import websockets
    except ImportError as exc:  # pragma: no cover - websockets is een dependency
        raise HADiscoveryError("websockets ontbreekt; registry uitlezen niet mogelijk") from exc

    ws_url = normalize_url(url)
    if ws_url.startswith("https://"):
        ws_url = "wss://" + ws_url[len("https://") :]
    elif ws_url.startswith("http://"):
        ws_url = "ws://" + ws_url[len("http://") :]
    else:
        ws_url = "ws://" + ws_url
    ws_url += "/api/websocket"

    try:
        async with websockets.connect(ws_url, open_timeout=timeout_s, close_timeout=2, max_size=8_000_000) as ws:
            hello = json.loads(await ws.recv())
            if hello.get("type") != "auth_required":
                raise HADiscoveryError("Onverwacht welkomstbericht van Home Assistant")
            await ws.send(json.dumps({"type": "auth", "access_token": token}))
            auth = json.loads(await ws.recv())
            if auth.get("type") != "auth_ok":
                raise HADiscoveryError("Home Assistant weigert het token")
            results: dict[int, list[dict]] = {}
            for message_id, command in (
                (1, {"type": "config/entity_registry/list"}),
                (2, {"type": "config/device_registry/list"}),
            ):
                await ws.send(json.dumps({"id": message_id, **command}))
                while True:
                    message = json.loads(await ws.recv())
                    if message.get("id") != message_id:
                        continue
                    if not message.get("success"):
                        error = message.get("error") or {}
                        raise HADiscoveryError(f"Home Assistant: {error.get('message') or 'registry geweigerd'}")
                    results[message_id] = list(message.get("result") or [])
                    break
    except HADiscoveryError:
        raise
    except Exception as exc:  # websockets raises its own exception types
        raise HADiscoveryError(f"WebSocket naar Home Assistant mislukt: {exc}") from exc
    return results[1], results[2]


def _device_label(device: dict, platform: str) -> str:
    name = str(device.get("name_by_user") or device.get("name") or "").strip()
    return name or platform.capitalize()


async def list_devices(
    url: str,
    token: str,
    *,
    platform: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout_s: float = 10.0,
    verify: bool = True,
) -> list[dict[str, Any]]:
    """Lijst van (integratie, apparaat)-groepen met entiteiten.

    ``transport`` en ``verify`` blijven in de signatuur voor symmetrie met
    :func:`discover_device`; de registry gaat via de WebSocket.
    """
    entities, devices = await _registry(url, token, timeout_s)
    devices_by_id = {str(device.get("id")): device for device in devices if device.get("id")}
    groups: dict[str, dict[str, Any]] = {}
    for entity in entities:
        entity_id = str(entity.get("entity_id") or "")
        entity_platform = str(entity.get("platform") or "")
        if not entity_id or not entity_platform:
            continue
        if platform and entity_platform != platform:
            continue
        device_id = str(entity.get("device_id") or "")
        key = f"{entity_platform}:{device_id}" if device_id else f"{entity_platform}:"
        group = groups.setdefault(
            key,
            {
                "id": key,
                "platform": entity_platform,
                "device_id": device_id,
                "name": "",
                "manufacturer": "",
                "model": "",
                "entity_count": 0,
            },
        )
        group["entity_count"] += 1
        device = devices_by_id.get(device_id, {})
        if device and not group["name"]:
            group["name"] = _device_label(device, entity_platform)
            group["manufacturer"] = str(device.get("manufacturer") or "")
            group["model"] = str(device.get("model") or "")
        elif not group["name"]:
            group["name"] = entity_platform.capitalize()
    # Een beetje duidelijke volgorde: bekende merken bovenaan, dan naam.
    return sorted(groups.values(), key=lambda item: (item["platform"], item["name"]))


async def discover_device(
    url: str,
    token: str,
    selection: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout_s: float = 10.0,
    verify: bool = True,
) -> dict[str, Any]:
    """Entiteiten van één (integratie, apparaat)-selectie met hun staat."""
    platform, _, device_id = selection.partition(":")
    entities, devices = await _registry(url, token, timeout_s)
    states = await fetch_states(url, token, transport=transport, timeout_s=timeout_s, verify=verify)
    devices_by_id = {str(device.get("id")): device for device in devices if device.get("id")}
    selected: list[dict[str, Any]] = []
    for entity in entities:
        entity_id = str(entity.get("entity_id") or "")
        if not entity_id or str(entity.get("platform") or "") != platform:
            continue
        if device_id and str(entity.get("device_id") or "") != device_id:
            continue
        state = states.get(entity_id, {})
        attributes = dict(state.get("attributes") or {}) if isinstance(state, dict) else {}
        if str(attributes.get("entity_category") or "") in SKIP_CATEGORIES:
            continue
        selected.append(
            {
                "entity_id": entity_id,
                "name": str(
                    attributes.get("friendly_name")
                    or entity.get("name")
                    or entity.get("original_name")
                    or entity_id
                ),
                "translation_key": str(entity.get("translation_key") or ""),
                "unique_id": str(entity.get("unique_id") or ""),
                "device_class": str(attributes.get("device_class") or ""),
                "unit": str(attributes.get("unit_of_measurement") or ""),
                "state": str(state.get("state", "")) if isinstance(state, dict) else "",
                "entity_category": str(attributes.get("entity_category") or ""),
            }
        )
    device = devices_by_id.get(device_id, {})
    return {
        "selection": selection,
        "platform": platform,
        "device_id": device_id,
        "name": str(device.get("name_by_user") or device.get("name") or platform.capitalize()),
        "manufacturer": str(device.get("manufacturer") or ""),
        "model": str(device.get("model") or ""),
        "entities": selected,
    }


__all__ = [
    "HADiscoveryError",
    "candidate_urls",
    "discover_device",
    "fetch_states",
    "list_devices",
    "normalize_url",
]
