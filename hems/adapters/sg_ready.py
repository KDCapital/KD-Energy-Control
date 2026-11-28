"""Optionele SG-Ready-adapter (zwakke koppeling, niet kritiek).

SG-Ready is de vierstanden-ingang van veel warmtepompen. Vaak wordt die aangestuurd
met twee potential-vrije relais. Deze adapter zet die twee relais via Home
Assistant (twee ``switch``-entiteiten) of via twee generieke callables. Er is
geen terugkoppeling van de warmtepomp zelf; de adapter is daarom bewust een
"zwakke" adapter: bij een fout gaat de health naar ``DEGRADED``/``OFFLINE`` en
de rest van het HEMS blijft gewoon draaien.

Standaard waarheidstabel (configureerbaar met ``options.mode_relays``)::

    stand 1 (blokkeren)  relais 1 = uit, relais 2 = uit
    stand 2 (normaal)    relais 1 = uit, relais 2 = aan
    stand 3 (boost)      relais 1 = aan, relais 2 = uit
    stand 4 (nood)       relais 1 = aan, relais 2 = aan

Opties::

    url: "http://homeassistant.local:8123"
    token: "..."
    entities:
      relay_1: switch.sg_ready_1
      relay_2: switch.sg_ready_2
    services:                  # optioneel; default switch.turn_on/turn_off
      relay_1_on: {domain: switch, service: turn_on}
      relay_1_off: {domain: switch, service: turn_off}
    mode_relays:
      "1": [false, false]
      "2": [false, true]
      "3": [true, false]
      "4": [true, true]

Zonder url/token én zonder callables is de adapter disabled: ``health()`` geeft
``UNKNOWN`` en ``apply`` geeft een nette afwijzing. Via
:meth:`SgReadyAdapter.set_relay_callables` kunnen embedders de relais ook
zonder Home Assistant aansturen (bijvoorbeeld een GPIO-bibliotheek).
"""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from hems.config import AdapterConfig
from hems.core.domain import (
    AssetConfig,
    AssetKind,
    AssetState,
    CommandAction,
    CommandResult,
    ControlCommand,
    DeviceHealth,
)
from hems.core.timeutil import DEFAULT_TZ, UTC

from .base import Adapter, AdapterSnapshot

DEFAULT_MODE_RELAYS: dict[int, tuple[bool, bool]] = {
    1: (False, False),
    2: (False, True),
    3: (True, False),
    4: (True, True),
}


class SgReadyAdapter(Adapter):
    """SG-Ready 1..4 via twee Home Assistant-relais of generieke callables."""

    type = "sg_ready"

    def __init__(
        self,
        adapter_id: str,
        config: AdapterConfig,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> None:
        super().__init__(adapter_id, config, assets, tz)
        opts = self.options
        self.url = str(opts.get("url", "")).strip().rstrip("/")
        self.token = str(opts.get("token", "")).strip()
        self.timeout_s = max(0.5, self._option_float(opts, "timeout_s", 5.0))
        self.verify_ssl = self._option_bool(opts, "verify_ssl", True)
        entities = dict(opts.get("entities") or {})
        self.relay_entities: dict[int, str] = {}
        for index in (1, 2):
            entity = entities.get(f"relay_{index}") or entities.get(f"sg_ready_relay_{index}")
            if entity:
                self.relay_entities[index] = str(entity)
        self.services: dict[str, Any] = dict(opts.get("services") or {})
        self.mode_relays = self._parse_mode_relays(opts.get("mode_relays"))
        self._relay_callables: dict[int, tuple[Callable[[], Any] | None, Callable[[], Any] | None]] = {}
        self._client: Any = None
        self._owns_client = False
        self._mode = 2
        self._relay_state: dict[int, bool] = {1: False, 2: True}
        self._configured = bool(self.relay_entities) or bool(self._relay_callables)
        if not self.url and not self._configured:
            self._set_health(DeviceHealth.UNKNOWN, "SG-Ready niet geconfigureerd")
        else:
            self._set_health(DeviceHealth.UNKNOWN, "SG-Ready klaar; wacht op commando")

    # ------------------------------------------------------------------
    # Configuratie
    # ------------------------------------------------------------------
    def set_relay_callables(
        self,
        *,
        relay_1_on: Callable[[], Any] | None = None,
        relay_1_off: Callable[[], Any] | None = None,
        relay_2_on: Callable[[], Any] | None = None,
        relay_2_off: Callable[[], Any] | None = None,
    ) -> None:
        """Koppel generieke aan/uit-callables (mag sync of async zijn)."""
        self._relay_callables = {
            1: (relay_1_on, relay_1_off),
            2: (relay_2_on, relay_2_off),
        }
        self._configured = True
        self._set_health(DeviceHealth.UNKNOWN, "SG-Ready met callables geconfigureerd")

    def _parse_mode_relays(self, raw: Any) -> dict[int, tuple[bool, bool]]:
        modes = dict(DEFAULT_MODE_RELAYS)
        if not isinstance(raw, dict):
            return modes
        for key, value in raw.items():
            try:
                state = int(key)
            except (TypeError, ValueError):
                continue
            if state not in modes:
                continue
            try:
                first, second = value
            except (TypeError, ValueError):
                continue
            modes[state] = (bool(first), bool(second))
        return modes

    # ------------------------------------------------------------------
    # Levenscyclus
    # ------------------------------------------------------------------
    async def start(self) -> None:
        self._started = True
        if not self.url and not self._configured:
            self._set_health(DeviceHealth.UNKNOWN, "SG-Ready niet geconfigureerd")
            self._warning("SG-Ready: geen HA-url/token of callables; adapter is uitgeschakeld")
            return
        if self.url and not self.token:
            self._set_health(DeviceHealth.UNKNOWN, "SG-Ready: token ontbreekt")
            self._warning("SG-Ready: token ontbreekt; schrijven is uitgeschakeld")
            return
        self._set_health(DeviceHealth.UNKNOWN, "SG-Ready klaar; wacht op commando")

    async def stop(self) -> None:
        client = self._client
        self._client = None
        if client is not None and self._owns_client:
            with contextlib.suppress(Exception):
                await client.aclose()
        self._started = False
        self._set_health(DeviceHealth.OFFLINE, "SG-Ready gestopt")

    def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.url or not self.token:
            raise RuntimeError("Home Assistant-url of token ontbreekt")
        import httpx

        self._client = httpx.AsyncClient(
            base_url=self.url,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            timeout=self.timeout_s,
            verify=self.verify_ssl,
        )
        self._owns_client = True
        return self._client

    # ------------------------------------------------------------------
    # Lezen
    # ------------------------------------------------------------------
    async def read(self) -> AdapterSnapshot:
        try:
            states: list[AssetState] = []
            for asset in self.assets:
                if asset.kind is not AssetKind.HEAT_PUMP:
                    continue
                states.append(
                    self._state(
                        asset,
                        online=self._health is DeviceHealth.ONLINE,
                        detail=f"SG-Ready stand {self._mode}",
                        extra={
                            "sg_ready_state": self._mode,
                            "relay_1": self._relay_state.get(1, False),
                            "relay_2": self._relay_state.get(2, False),
                            "configured": self._configured,
                        },
                        ts=datetime.now(UTC),
                    )
                )
            warnings: list[str] = []
            if not self._configured and not self.url:
                warnings.append("SG-Ready is niet geconfigureerd")
            return self._snapshot(states, None, warnings)
        except Exception as exc:  # pragma: no cover - defensieve grens
            self._set_health(DeviceHealth.OFFLINE, f"SG-Ready-leesfout: {exc}")
            return self._snapshot([], None, [f"SG-Ready {self.adapter_id}: leesfout {exc}"])

    # ------------------------------------------------------------------
    # Schrijven
    # ------------------------------------------------------------------
    async def apply(self, command: ControlCommand) -> CommandResult:
        try:
            return await self._apply(command)
        except Exception as exc:  # pragma: no cover - defensieve grens
            return self._failure(command, f"SG-Ready kon commando niet uitvoeren: {exc}")

    async def _apply(self, command: ControlCommand) -> CommandResult:
        if command.action is not CommandAction.SG_READY:
            return self._failure(command, f"SG-Ready ondersteunt alleen SG_READY, niet {command.action.value!r}")
        if command.value is None:
            return self._failure(command, "SG_READY zonder stand")
        try:
            state = round(float(command.value))
        except (TypeError, ValueError):
            return self._failure(command, f"ongeldige SG-Ready-stand {command.value!r}")
        if state not in self.mode_relays:
            return self._failure(command, "SG-Ready stand moet 1..4 zijn")
        if not self._configured and not self.url:
            return self._result(
                command,
                ok=False,
                applied=False,
                message="SG-Ready is niet geconfigureerd (geen relais/callables)",
            )
        desired = self.mode_relays[state]
        try:
            await self._set_relay(1, desired[0])
            await self._set_relay(2, desired[1])
        except Exception as exc:
            self._set_health(DeviceHealth.DEGRADED, f"SG-Ready-relais faalde: {exc}")
            return self._result(command, ok=False, applied=False, message=f"relais zetten faalde: {exc}")
        self._mode = state
        self._set_health(DeviceHealth.ONLINE, f"SG-Ready stand {state}")
        self._emit(
            "state",
            command.asset_id,
            {"sg_ready_state": state, "relay_1": desired[0], "relay_2": desired[1]},
        )
        return self._result(
            command,
            ok=True,
            applied=True,
            message=f"SG-Ready stand {state} (relais {int(desired[0])}/{int(desired[1])})",
        )

    async def _set_relay(self, index: int, on: bool) -> None:
        callables = self._relay_callables.get(index)
        if callables is not None:
            callback = callables[0] if on else callables[1]
            if callback is None:
                raise RuntimeError(f"geen callable voor relais {index} {'aan' if on else 'uit'}")
            result = callback()
            if inspect.isawaitable(result):
                await result
            self._relay_state[index] = on
            return
        entity_id = self.relay_entities.get(index)
        if not entity_id:
            if self.url:
                raise RuntimeError(f"geen entiteit voor SG-Ready-relais {index}")
            raise RuntimeError(f"geen relais {index} geconfigureerd")
        key = f"relay_{index}_{'on' if on else 'off'}"
        service = self.services.get(key)
        if isinstance(service, dict) and service.get("domain") and service.get("service"):
            domain = str(service["domain"])
            name = str(service["service"])
        else:
            domain = "switch"
            name = "turn_on" if on else "turn_off"
        client = self._ensure_client()
        response = await client.post(
            f"/api/services/{domain}/{name}",
            json={"entity_id": entity_id},
        )
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            raise RuntimeError(f"POST {domain}.{name} gaf HTTP {status}")
        self._relay_state[index] = on


#: Alternatieve spelling met hoofdletters.
SGReadyAdapter = SgReadyAdapter
