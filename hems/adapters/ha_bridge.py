"""Home Assistant REST-bridge (alleen HTTP, geen WebSocket).

De bridge leest sensoren via ``GET /api/states/{entity_id}`` en stuurt
commando's via ``POST /api/services/{domain}/{service}``. Alles met een Bearer
token. Er is geen Home Assistant-integratie of WebSocket nodig: een gewone
long-lived access token volstaat.

Entiteiten (``options.entities``)::

    grid_power          sensor.p1_meter_power        W, positief = inkoop
    grid_import_energy  sensor.p1_import_kwh
    grid_export_energy  sensor.p1_export_kwh
    pv_power            sensor.solar_power           W
    battery_power       sensor.battery_power         W, positief = laden
    battery_soc         sensor.battery_soc           %
    ev_power            sensor.ev_power              W
    ev_connected        binary_sensor.ev_connected
    ev_soc              sensor.ev_soc                %
    hp_power            sensor.heat_pump_power       W
    hp_on               switch.heat_pump             (of binary_sensor)
    temperature         sensor.indoor_temperature    °C

Services (``options.services``) bepalen hoe er geschreven wordt. Een service is
een dict met ``domain``, ``service`` en optioneel ``entity_id``; ``data`` wordt
meegegeven::

    services:
      battery_set_power:
        domain: number
        service: set_value
        entity_id: number.battery_power
      ev_set_current:
        domain: number
        service: set_value
        entity_id: number.ev_current
      ev_turn_on:
        domain: switch
        service: turn_on
        entity_id: switch.ev_charger
      ev_turn_off: {domain: switch, service: turn_off, entity_id: switch.ev_charger}
      pv_curtail:
        domain: number
        service: set_value
        entity_id: number.pv_limit
      hp_turn_on: {domain: switch, service: turn_on, entity_id: switch.heat_pump}
      hp_turn_off: {domain: switch, service: turn_off, entity_id: switch.heat_pump}

Ontbreekt een service, dan probeert de adapter een redelijke standaard af te
leiden uit de entiteit (``number.*``/``input_number.*`` → ``set_value``,
``switch.*`` → ``turn_on``/``turn_off``). Lukt dat niet, dan komt er een nette
``CommandResult(ok=False)`` en een warning — geen exception.

Pollen gebeurt met een cache: ``read()`` ververst hoogstens één keer per
``min_interval_s`` (default 2 s). Met ``poll_interval_s > 0`` komt er daarnaast
een achtergrondpoll; default staat die uit, zodat de runtime-cyclus de cadans
bepaalt.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import time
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
    MeterReading,
)
from hems.core.timeutil import DEFAULT_TZ, UTC, parse_datetime

from .base import Adapter, AdapterSnapshot

_ENTITY_ALIASES: dict[str, tuple[str, ...]] = {
    "hp_switch": ("hp_on",),
    "ev_switch": ("ev_connected",),
}


_HP_STATE_LABELS: dict[str, str] = {
    "heating": "verwarmen",
    "dhw": "tapwater",
    "hot_water": "tapwater",
    "standby": "standby",
    "cooling": "koelen",
    "defrosting": "ontdooien",
    "legionella_prevention": "legionella",
    "water_check": "watercontrole",
    "self_test": "zelftest",
    "manual_control": "handmatig",
    "updating": "bijwerken",
    "offline": "offline",
}

_HP_ACTIVE_STATES = {
    "heating",
    "dhw",
    "hot_water",
    "cooling",
    "defrosting",
    "legionella_prevention",
}


def _heat_pump_label(state: str | None) -> str | None:
    if not state:
        return None
    return _HP_STATE_LABELS.get(state.strip().lower(), state.replace("_", " "))


def _heat_pump_active(state: str | None) -> bool:
    if not state:
        return False
    return state.strip().lower() in _HP_ACTIVE_STATES


class HABridgeError(RuntimeError):
    """Home Assistant gaf een fout of is niet bereikbaar."""


class HABridgeAdapter(Adapter):
    """REST-bridge naar Home Assistant-sensoren en -diensten."""

    type = "ha_bridge"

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
        self.entities: dict[str, str] = {
            str(key): str(value)
            for key, value in dict(opts.get("entities") or {}).items()
            if str(value).strip()
        }
        self.services: dict[str, Any] = dict(opts.get("services") or {})
        self.min_interval_s = max(0.0, self._option_float(opts, "min_interval_s", 2.0))
        self.timeout_s = max(0.5, self._option_float(opts, "timeout_s", 5.0))
        self.stale_after_s = max(
            5.0, self._option_float(opts, "stale_after_s", max(30.0, self.min_interval_s * 5))
        )
        self.poll_interval_s = max(0.0, self._option_float(opts, "poll_interval_s", 0.0))
        self.verify_ssl = self._option_bool(opts, "verify_ssl", True)

        self._client: Any = None
        self._owns_client = False
        self._cache: dict[str, dict[str, Any]] = {}
        self._cache_ts = 0.0
        self._last_ok: datetime | None = None
        self._last_error = ""
        self._poll_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._missing_entities: list[str] = []

    # ------------------------------------------------------------------
    # Levenscyclus
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if self._poll_task is not None and not self._poll_task.done():
            return
        self._started = True
        self._stop_event = asyncio.Event()
        if not self.url:
            self._set_health(DeviceHealth.UNKNOWN, "Home Assistant-URL niet geconfigureerd")
            self._warning("HA-bridge: url ontbreekt; adapter leest en schrijft niet")
            return
        if not self.token:
            self._set_health(DeviceHealth.UNKNOWN, "Home Assistant-token niet geconfigureerd")
            self._warning("HA-bridge: token ontbreekt; adapter leest en schrijft niet")
            return
        if self.poll_interval_s > 0:
            self._poll_task = asyncio.create_task(self._poll_loop(), name=f"ha-poll-{self.adapter_id}")
        self._set_health(DeviceHealth.OFFLINE, "Home Assistant: wacht op eerste poll")

    async def stop(self) -> None:
        self._stop_event.set()
        task = self._poll_task
        self._poll_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5.0)
        client = self._client
        self._client = None
        if client is not None and self._owns_client:
            with contextlib.suppress(Exception):
                await client.aclose()
        self._started = False
        self._set_health(DeviceHealth.OFFLINE, "Home Assistant-bridge gestopt")

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self._refresh(force=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - _refresh vangt al af
                self._warning(f"HA-bridge poll faalde: {exc}")
            await self._sleep(self.poll_interval_s)

    async def _sleep(self, seconds: float) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stop_event.wait(), timeout=max(0.1, seconds))

    def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.url or not self.token:
            raise HABridgeError("Home Assistant-url of token ontbreekt")
        import httpx

        self._client = httpx.AsyncClient(
            base_url=self.url,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
            timeout=self.timeout_s,
            verify=self.verify_ssl,
        )
        self._owns_client = True
        return self._client

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------
    async def _get_state(self, entity_id: str) -> dict[str, Any]:
        client = self._ensure_client()
        response = await client.get(f"/api/states/{entity_id}")
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            raise HABridgeError(f"GET {entity_id} gaf HTTP {status}")
        payload = response.json()
        if inspect.isawaitable(payload):
            payload = await payload
        if not isinstance(payload, dict):
            raise HABridgeError(f"GET {entity_id} gaf geen JSON-object")
        return payload

    async def _get_states(self) -> dict[str, dict[str, Any]]:
        """Alle staten in één call; gebruikt bij veel entiteiten (warmtepomp)."""
        client = self._ensure_client()
        response = await client.get("/api/states")
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            raise HABridgeError(f"GET /api/states gaf HTTP {status}")
        payload = response.json()
        if inspect.isawaitable(payload):
            payload = await payload
        if not isinstance(payload, list):
            raise HABridgeError("GET /api/states gaf geen lijst")
        return {
            str(row["entity_id"]): row
            for row in payload
            if isinstance(row, dict) and row.get("entity_id")
        }

    async def _post_service(
        self,
        domain: str,
        service: str,
        entity_id: str | list[str] | None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        client = self._ensure_client()
        body: dict[str, Any] = dict(data or {})
        if entity_id:
            body["entity_id"] = entity_id
        response = await client.post(f"/api/services/{domain}/{service}", json=body)
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            raise HABridgeError(f"POST {domain}.{service} gaf HTTP {status}")
        try:
            payload = response.json()
            if inspect.isawaitable(payload):
                payload = await payload
        except Exception:
            return {}
        return payload if isinstance(payload, dict) else {}

    # ------------------------------------------------------------------
    # Pollen en cachen
    # ------------------------------------------------------------------
    async def _refresh(self, *, force: bool = False) -> list[str]:
        if not self.url or not self.token:
            self._set_health(DeviceHealth.UNKNOWN, "Home Assistant niet geconfigureerd")
            return ["Home Assistant is niet geconfigureerd"]
        now_monotonic = time.monotonic()
        if not force and now_monotonic - self._cache_ts < self.min_interval_s:
            return []
        self._cache_ts = now_monotonic
        unique = sorted(set(self.entities.values()))
        if not unique:
            self._set_health(DeviceHealth.UNKNOWN, "geen Home Assistant-entiteiten geconfigureerd")
            return ["geen Home Assistant-entiteiten geconfigureerd"]
        warnings: list[str] = []
        successes = 0
        if len(unique) > 4:
            # Bij een warmtepomp met tientallen entiteiten is één /api/states
            # veel vriendelijker voor Home Assistant dan losse calls.
            try:
                batch = await self._get_states()
            except HABridgeError as exc:
                return [f"/api/states: {exc}"]
            for entity_id in unique:
                payload = batch.get(entity_id)
                if payload is None:
                    warnings.append(f"{entity_id}: onbekend in /api/states")
                    continue
                self._cache[entity_id] = payload
                successes += 1
        else:
            results = await asyncio.gather(
                *(self._get_state(entity_id) for entity_id in unique), return_exceptions=True
            )
            for entity_id, result in zip(unique, results, strict=True):
                if isinstance(result, BaseException):
                    warnings.append(f"{entity_id}: {result}")
                    continue
                self._cache[entity_id] = result
                successes += 1
        if successes:
            self._last_ok = datetime.now(UTC)
            self._last_error = ""
            if warnings:
                self._set_health(DeviceHealth.DEGRADED, f"{len(warnings)} entiteit(en) faalden")
            else:
                self._set_health(DeviceHealth.ONLINE, "Home Assistant online")
        else:
            self._last_error = warnings[0] if warnings else "geen gegevens"
            self._set_health(DeviceHealth.OFFLINE, f"Home Assistant onbereikbaar: {self._last_error}")
        for warning in warnings:
            self._warning(f"HA-bridge: {warning}")
        return warnings

    def _raw(self, key: str) -> dict[str, Any] | None:
        entity_id = self.entities.get(key)
        if not entity_id:
            return None
        return self._cache.get(entity_id)

    def _value(self, key: str) -> float | None:
        payload = self._raw(key)
        if payload is None:
            return None
        state = str(payload.get("state", "")).strip().lower()
        if state in {"", "unknown", "unavailable", "none", "null"}:
            return None
        try:
            return float(state)
        except ValueError:
            return None

    def _bool(self, key: str) -> bool | None:
        payload = self._raw(key)
        if payload is None:
            return None
        state = str(payload.get("state", "")).strip().lower()
        if state in {"on", "true", "1", "yes", "open", "home", "charging"}:
            return True
        if state in {"off", "false", "0", "no", "closed", "not_home", "idle"}:
            return False
        return None

    def _text(self, key: str) -> str | None:
        payload = self._raw(key)
        if payload is None:
            return None
        state = str(payload.get("state", "")).strip()
        if state.lower() in {"", "unknown", "unavailable", "none", "null"}:
            return None
        return state

    def _entity_ts(self, key: str, fallback: datetime) -> datetime:
        payload = self._raw(key)
        if payload is None:
            return fallback
        raw = payload.get("last_updated") or payload.get("last_changed")
        if raw is None:
            return fallback
        try:
            return parse_datetime(str(raw))
        except (TypeError, ValueError):
            return fallback

    # ------------------------------------------------------------------
    # Lezen
    # ------------------------------------------------------------------
    async def read(self) -> AdapterSnapshot:
        try:
            now = datetime.now(UTC)
            if not self.url or not self.token:
                warning = "Home Assistant is niet geconfigureerd"
                return self._snapshot(
                    [
                        self._state(asset, online=False, detail=warning, health=DeviceHealth.OFFLINE)
                        for asset in self.assets
                    ],
                    None,
                    [warning],
                )
            warnings = await self._refresh()
            if self._last_ok is None:
                detail = self._last_error or "nog geen succesvolle poll"
                return self._snapshot(
                    [
                        self._state(asset, online=False, detail=detail, health=DeviceHealth.OFFLINE)
                        for asset in self.assets
                    ],
                    None,
                    [*warnings, f"HA-bridge: {detail}"],
                )
            age = (now - self._last_ok).total_seconds()
            if age > self.stale_after_s:
                self._set_health(DeviceHealth.OFFLINE, f"Home Assistant: laatste poll {age:.0f} s oud")
                warnings.append(f"laatste succesvolle poll is {age:.0f} s oud")
            states = [self._asset_state(asset, now) for asset in self.assets]
            meter = self._meter_reading(now)
            return self._snapshot(states, meter, warnings)
        except Exception as exc:  # pragma: no cover - defensieve grens
            self._set_health(DeviceHealth.OFFLINE, f"HA-leesfout: {exc}")
            return self._snapshot([], None, [f"HA-bridge {self.adapter_id}: leesfout {exc}"])

    def _asset_state(self, asset: AssetConfig, now: datetime) -> AssetState:
        online = self._health is not DeviceHealth.OFFLINE
        if asset.kind is AssetKind.GRID_METER:
            grid_power = self._value("grid_power") or 0.0
            return self._state(
                asset,
                power_w=grid_power,
                energy_kwh=self._grid_energy(),
                phases=asset.limits.phases or 3,
                online=online,
                detail="Home Assistant P1",
                extra={"grid_power_w": grid_power},
                ts=self._entity_ts("grid_power", now),
            )
        if asset.kind is AssetKind.PV_INVERTER:
            pv_power = self._value("pv_power")
            return self._state(
                asset,
                power_w=max(0.0, pv_power or 0.0),
                phases=asset.limits.phases,
                online=online and pv_power is not None,
                detail="Home Assistant PV",
                extra={"pv_power_w": pv_power},
                ts=self._entity_ts("pv_power", now),
            )
        if asset.kind is AssetKind.BATTERY:
            battery_power = self._value("battery_power")
            soc = self._value("battery_soc")
            return self._state(
                asset,
                power_w=battery_power or 0.0,
                soc_pct=soc,
                energy_kwh=asset.limits.capacity_kwh,
                online=online and (battery_power is not None or soc is not None),
                detail="Home Assistant batterij",
                extra={"battery_power_w": battery_power, "battery_soc_pct": soc},
                ts=self._entity_ts("battery_power", now),
            )
        if asset.kind is AssetKind.EV_CHARGER:
            ev_power = self._value("ev_power")
            soc = self._value("ev_soc")
            connected = self._bool("ev_connected")
            charging = bool(ev_power and ev_power > 0)
            return self._state(
                asset,
                power_w=ev_power or 0.0,
                soc_pct=soc,
                online=online and (ev_power is not None or connected is not None),
                detail="Home Assistant EV",
                extra={
                    "connected": bool(connected),
                    "charging": charging,
                    "ev_power_w": ev_power,
                    "soc_pct": soc,
                },
                ts=self._entity_ts("ev_power", now),
            )
        if asset.kind is AssetKind.HEAT_PUMP:
            power_in = self._value("hp_power_in")
            if power_in is None:
                power_in = self._value("hp_power")
            power_out = self._value("hp_power_out")
            cop = self._value("hp_cop")
            if cop is None and power_in and power_out is not None:
                cop = power_out / power_in if power_in else None
            state_text = self._text("hp_state")
            label = _heat_pump_label(state_text)
            energy_electric = self._value("hp_energy_electric")
            energy_heat = self._value("hp_energy_heat")
            seasonal = (
                energy_heat / energy_electric
                if energy_heat is not None and energy_electric not in (None, 0)
                else None
            )
            extra = {
                "state": label,
                "on": bool(self._bool("hp_on")) or _heat_pump_active(state_text) or (power_in or 0) > 20,
                "cop": round(cop, 2) if cop is not None else None,
                "cop_seasonal": round(seasonal, 2) if seasonal is not None else None,
                "power_out_w": power_out,
                "indoor_temp_c": self._value("hp_room"),
                "outdoor_temp_c": self._value("hp_air_in"),
                "buffer_temp_c": self._value("hp_water_out"),
                "dhw_temp_c": self._value("hp_dhw_top"),
                "setpoint_c": self._value("hp_room_target"),
                "buffer_setpoint_c": self._value("hp_thermostat_setpoint"),
                "dhw_setpoint_c": self._value("hp_dhw_target"),
                "water_in_c": self._value("hp_water_in"),
                "water_out_c": self._value("hp_water_out"),
                "water_house_in_c": self._value("hp_water_house_in"),
                "air_in_c": self._value("hp_air_in"),
                "air_out_c": self._value("hp_air_out"),
                "dhw_top_c": self._value("hp_dhw_top"),
                "dhw_bottom_c": self._value("hp_dhw_bottom"),
                "rpm": self._value("hp_rpm"),
                "compressor_pct": self._value("hp_compressor"),
                "ch_flow_m3h": self._value("hp_ch_flow"),
                "dhw_flow_m3h": self._value("hp_dhw_flow"),
                "energy_electric_kwh": energy_electric,
                "energy_heat_kwh": energy_heat,
            }
            extra = {key: value for key, value in extra.items() if value is not None}
            extra.setdefault("on", False)
            detail = f"Home Assistant warmtepomp · {label}" if label else "Home Assistant warmtepomp"
            if cop is not None:
                detail += f" · COP {cop:.1f}"
            return self._state(
                asset,
                power_w=power_in or 0.0,
                temperature_c=(
                    self._value("hp_water_out")
                    if self.entities.get("hp_water_out")
                    else self._value("temperature")
                ),
                energy_kwh=energy_electric,
                online=online and (power_in is not None or state_text is not None or power_out is not None),
                detail=detail,
                extra=extra,
                ts=self._entity_ts("hp_power_in", now) if self.entities.get("hp_power_in") else self._entity_ts("hp_power", now),
            )
        return self._state(asset, online=online, detail="Home Assistant", ts=now)

    def _grid_energy(self) -> float | None:
        imported = self._value("grid_import_energy")
        exported = self._value("grid_export_energy")
        if imported is None and exported is None:
            return None
        return (imported or 0.0) + (exported or 0.0)

    def _meter_reading(self, now: datetime) -> MeterReading | None:
        grid = self.first_asset_of_kind(AssetKind.GRID_METER)
        if grid is None:
            return None
        power = self._value("grid_power")
        if power is None:
            return None
        phases = grid.limits.phases or 3
        voltage = grid.limits.voltage_v or 230.0
        per_phase = abs(power) / (max(1, phases) * voltage)
        return MeterReading(
            ts=self._entity_ts("grid_power", now),
            power_import_w=max(0.0, power),
            power_export_w=max(0.0, -power),
            current_l1_a=per_phase,
            current_l2_a=per_phase if phases >= 2 else 0.0,
            current_l3_a=per_phase if phases >= 3 else 0.0,
            voltage_l1_v=voltage,
            voltage_l2_v=voltage,
            voltage_l3_v=voltage,
            import_energy_kwh=self._value("grid_import_energy"),
            export_energy_kwh=self._value("grid_export_energy"),
            phases=phases,
            source="ha_bridge",
            extra={"grid_power_w": power},
        )

    # ------------------------------------------------------------------
    # Schrijven
    # ------------------------------------------------------------------
    async def apply(self, command: ControlCommand) -> CommandResult:
        try:
            return await self._apply(command)
        except Exception as exc:  # pragma: no cover - defensieve grens
            return self._failure(command, f"HA-bridge kon commando niet uitvoeren: {exc}")

    async def _apply(self, command: ControlCommand) -> CommandResult:
        if not self.url or not self.token:
            return self._result(
                command,
                ok=False,
                applied=False,
                message="Home Assistant is niet geconfigureerd (url/token)",
            )
        asset = self.asset(command.asset_id)
        if asset is None:
            return self._failure(command, f"onbekend asset {command.asset_id!r}")
        action = command.action

        if action is CommandAction.SET_POWER and asset.kind is AssetKind.BATTERY:
            raw_power = command.value if command.value is not None else command.payload.get("power_w")
            if raw_power is None:
                return self._failure(command, "SET_POWER zonder waarde")
            service = self._service_for(
                "battery_set_power", "battery_power", default_domain_for=self.entities.get("battery_power")
            )
            if service is None:
                return self._failure(command, "geen service/entiteit voor batterijvermogen geconfigureerd")
            return await self._run_service(command, service, {"value": float(raw_power)})

        if action in (CommandAction.SET_CURRENT, CommandAction.SET_CHARGING_PROFILE) and asset.kind is AssetKind.EV_CHARGER:
            value = command.value
            if value is None:
                value = command.payload.get("limit_a", command.payload.get("current_a"))
            if value is None:
                return self._failure(command, "SET_CURRENT zonder waarde")
            service = self._service_for(
                "ev_set_current",
                "ev_current",
                default_domain_for=self.entities.get("ev_current"),
            )
            if service is None:
                return self._failure(command, "geen service/entiteit voor EV-stroom geconfigureerd")
            return await self._run_service(command, service, {"value": float(value)})

        if action is CommandAction.SET_ON_OFF:
            if command.value is None and command.payload.get("on") is None:
                return self._failure(command, "SET_ON_OFF zonder waarde")
            on = bool(command.value if command.value is not None else command.payload.get("on"))
            if asset.kind is AssetKind.EV_CHARGER:
                key = "ev_turn_on" if on else "ev_turn_off"
                service = self._service_for(
                    key,
                    "ev_switch",
                    default_domain_for=self._fallback_entity("ev_switch"),
                    off=not on,
                )
            elif asset.kind is AssetKind.HEAT_PUMP:
                key = "hp_turn_on" if on else "hp_turn_off"
                service = self._service_for(
                    key,
                    "hp_switch",
                    default_domain_for=self._fallback_entity("hp_switch"),
                    off=not on,
                )
            elif asset.kind is AssetKind.PV_INVERTER:
                service = self._service_for(
                    "pv_curtail", "pv_limit", default_domain_for=self.entities.get("pv_limit")
                )
                if service is None:
                    return self._failure(command, "geen service voor PV aan/uit geconfigureerd")
                return await self._run_service(command, service, {"value": 0.0 if not on else 1_000_000.0})
            else:
                return self._failure(command, f"SET_ON_OFF niet ondersteund voor {asset.kind.value}")
            if service is None:
                return self._failure(command, "geen schakelaar-service geconfigureerd")
            return await self._run_service(command, service, {})

        if action is CommandAction.CURTAIL and asset.kind is AssetKind.PV_INVERTER:
            value = command.value if command.value is not None else command.payload.get("limit_w")
            if value is None:
                return self._failure(command, "CURTAIL zonder limiet")
            service = self._service_for("pv_curtail", "pv_limit")
            if service is None:
                return self._failure(command, "geen service/entiteit voor PV-curtailment geconfigureerd")
            return await self._run_service(command, service, {"value": max(0.0, float(value))})

        if action is CommandAction.SET_SOC_TARGET:
            return self._result(
                command,
                ok=True,
                applied=False,
                message="SoC-doel wordt in Home Assistant zelf ingesteld; geen service aangeroepen",
            )

        return self._failure(command, f"HA-bridge ondersteunt actie {action.value!r} niet voor dit asset")

    # ------------------------------------------------------------------
    # Services
    # ------------------------------------------------------------------
    def _service_for(
        self,
        key: str,
        fallback_key: str,
        *,
        default_domain_for: str | None = None,
        off: bool = False,
    ) -> dict[str, Any] | None:
        """Zoek een serviceconfiguratie en leid zo nodig een standaard af."""
        raw = self.services.get(key)
        if raw is None:
            raw = self.services.get(fallback_key)
        if raw is None and "_" in key:
            raw = self.services.get(key.split("_", 1)[0])
        entity_id = self._fallback_entity(fallback_key)
        if isinstance(raw, str) and "." in raw:
            domain, service = raw.split(".", 1)
            return {"domain": domain, "service": service, "entity_id": entity_id}
        if isinstance(raw, dict):
            domain = str(raw.get("domain", "")).strip()
            service = str(raw.get("service", "")).strip()
            if domain and service:
                return {
                    "domain": domain,
                    "service": service,
                    "entity_id": raw.get("entity_id") or entity_id,
                    "data": dict(raw.get("data") or {}),
                }
        if not entity_id:
            return None
        default_domain, default_service = self._default_service(entity_id, default_domain_for, off=off)
        if default_domain is None or default_service is None:
            return None
        return {"domain": default_domain, "service": default_service, "entity_id": entity_id, "data": {}}

    def _fallback_entity(self, key: str) -> str | None:
        """Entiteit voor *key*, met aliassen voor schakelaars (hp_on/ev_connected)."""
        entity_id = self.entities.get(key)
        if entity_id:
            return entity_id
        for alias in _ENTITY_ALIASES.get(key, ()):
            value = self.entities.get(alias)
            if value:
                return value
        return None

    def _default_service(
        self, entity_id: str, default_domain_for: str | None = None, *, off: bool = False
    ) -> tuple[str | None, str | None]:
        domain = entity_id.split(".", 1)[0] if "." in entity_id else (default_domain_for or "")
        if domain in {"number", "input_number"}:
            return domain, "set_value"
        if domain in {"switch", "light", "fan"}:
            return domain, "turn_off" if off else "turn_on"
        if domain in {"input_boolean"}:
            return domain, "turn_off" if off else "turn_on"
        return None, None

    async def _run_service(
        self,
        command: ControlCommand,
        service: dict[str, Any],
        data: dict[str, Any],
    ) -> CommandResult:
        body = dict(service.get("data") or {})
        body.update(data)
        try:
            await self._post_service(
                str(service["domain"]),
                str(service["service"]),
                service.get("entity_id"),
                body,
            )
        except HABridgeError as exc:
            self._set_health(DeviceHealth.DEGRADED, f"Home Assistant-service faalde: {exc}")
            return self._result(command, ok=False, applied=False, message=str(exc))
        self._last_ok = datetime.now(UTC)
        self._set_health(DeviceHealth.ONLINE, "Home Assistant online")
        return self._result(
            command,
            ok=True,
            applied=True,
            message=f"{service['domain']}.{service['service']} aangeroepen",
        )

    # ------------------------------------------------------------------
    # Overig
    # ------------------------------------------------------------------
    def _missing(self) -> list[str]:
        return list(self._missing_entities)


#: Alternatieve klassenaam voor embedders.
HomeAssistantAdapter = HABridgeAdapter
