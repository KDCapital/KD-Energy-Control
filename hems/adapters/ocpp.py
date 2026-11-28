"""OCPP 1.6J Central System voor EV-laadpalen.

De adapter is de *Central System*: de laadpaal (Charge Point) maakt een
WebSocket-verbinding naar ``ws://<host>:<port>/ocpp/<charge_point_id>`` met
subprotocol ``ocpp1.6``. Alle protocollogica zit in :class:`OCPPHandler`; die
klasse is volledig los te testen door JSON-frames aan
:meth:`OCPPHandler.process_frame` te geven, zonder socket.

Wat de adapter doet:

* inkomende Calls beantwoorden: BootNotification, Heartbeat,
  StatusNotification, Authorize, StartTransaction, MeterValues,
  StopTransaction, GetConfiguration, ChangeConfiguration, TriggerMessage en
  Reset;
* bij BootNotification direct een veilige ``TxDefaultProfile``
  (``default_profile_a``) klaarzetten en na het antwoord versturen;
* ``apply()`` vertaalt SET_CURRENT/SET_POWER/SET_CHARGING_PROFILE naar
  ``SetChargingProfile`` (TxDefaultProfile én, bij een actieve transactie,
  TxProfile) met ``chargingRateUnit`` ``A`` en ``numberPhases``;
* SET_ON_OFF naar ``RemoteStartTransaction``/``RemoteStopTransaction``;
* events ``ev_session_started``, ``ev_session_stopped`` en ``ev_meter``
  genereren voor het grootboek.

Is er geen laadpaal verbonden, dan wordt het gewenste setpoint lokaal bewaard en
komt er ``CommandResult(ok=False, applied=False)`` terug — nooit een exception.
De verbinding wordt bij elke nieuwe WebSocket opnieuw opgezet; de laadpaal is
verantwoordelijk voor reconnects. De server zelf blijft draaien en health is
``ONLINE`` zolang de listener actief is.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import unquote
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
from hems.core.timeutil import DEFAULT_TZ, UTC, iso_z, parse_datetime

from .base import Adapter, AdapterSnapshot

EventCallback = Callable[[str, str, dict[str, Any], datetime], None]
logger = logging.getLogger(__name__)

SUBPROTOCOL = "ocpp1.6"


class OcppError(RuntimeError):
    """Generieke OCPP-fout."""


class OcppCallError(OcppError):
    """De laadpaal antwoordde met een CallError."""


class OcppTimeout(OcppError):
    """De laadpaal antwoordde niet binnen de timeout."""


# ---------------------------------------------------------------------------
# Toestand per laadpaal
# ---------------------------------------------------------------------------
@dataclass
class ChargePointState:
    """Alles wat de Central System van één laadpaal bijhoudt."""

    charge_point_id: str
    connection: Any = None
    connected: bool = False
    status: str = "Available"
    connector_status: dict[int, str] = field(default_factory=dict)
    vendor: str = ""
    model: str = ""
    serial: str = ""
    firmware: str = ""
    transaction_id: int | None = None
    session_id: str | None = None
    id_tag: str = ""
    vehicle: str = ""
    meter_start_wh: float = 0.0
    meter_stop_wh: float | None = None
    last_meter_wh: float | None = None
    last_power_w: float = 0.0
    last_soc_pct: float | None = None
    last_current_a: float | None = None
    last_meter_ts: datetime | None = None
    last_seen: datetime | None = None
    heartbeat_interval: int = 60
    default_profile_a: float = 6.0
    configuration: dict[str, str] = field(default_factory=dict)
    pending: dict[str, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)
    queued: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Protocollogica
# ---------------------------------------------------------------------------
class OCPPHandler:
    """Testbare OCPP 1.6J-verwerking zonder WebSocket-afhankelijkheid."""

    def __init__(
        self,
        *,
        heartbeat_interval: int = 60,
        default_profile_a: float = 6.0,
        max_current_a: float = 16.0,
        phases: int = 3,
        connector_id: int = 1,
        emit: EventCallback | None = None,
    ) -> None:
        self.heartbeat_interval = max(1, int(heartbeat_interval))
        self.default_profile_a = max(0.0, float(default_profile_a))
        self.max_current_a = max(0.0, float(max_current_a))
        self.phases = max(1, min(3, int(phases)))
        self.connector_id = int(connector_id)
        self.emit = emit
        self.states: dict[str, ChargePointState] = {}
        self.asset_ids: dict[str, str] = {}
        self.default_asset_id = "ev_charger"
        self._message_seq = 0
        self._transaction_seq = 0
        self._profile_seq = 0

    # ------------------------------------------------------------------
    # Verbindingen
    # ------------------------------------------------------------------
    def state(self, charge_point_id: str, *, create: bool = True) -> ChargePointState | None:
        state = self.states.get(charge_point_id)
        if state is None and create:
            state = ChargePointState(
                charge_point_id=charge_point_id,
                heartbeat_interval=self.heartbeat_interval,
                default_profile_a=self.default_profile_a,
                configuration=self._default_configuration(),
            )
            self.states[charge_point_id] = state
        return state

    def attach(self, charge_point_id: str, connection: Any) -> ChargePointState:
        state = self.state(charge_point_id)
        assert state is not None
        state.connection = connection
        state.connected = True
        state.last_seen = datetime.now(UTC)
        return state

    def detach(self, charge_point_id: str, connection: Any = None) -> None:
        state = self.states.get(charge_point_id)
        if state is None:
            return
        if connection is not None and state.connection is not connection:
            return
        state.connection = None
        state.connected = False
        for future in state.pending.values():
            if not future.done():
                future.set_exception(OcppError("laadpaal losgekoppeld"))
        state.pending.clear()

    def asset_for(self, charge_point_id: str) -> str:
        return self.asset_ids.get(charge_point_id, self.default_asset_id)

    def _emit(self, kind: str, charge_point_id: str, data: dict[str, Any], ts: datetime | None = None) -> None:
        if self.emit is None:
            return
        try:
            self.emit(kind, self.asset_for(charge_point_id), data, ts or datetime.now(UTC))
        except Exception:  # pragma: no cover - callback mag nooit de handler raken
            logger.exception("OCPP-eventcallback faalde")

    # ------------------------------------------------------------------
    # Frameverwerking
    # ------------------------------------------------------------------
    async def process_frame(self, charge_point_id: str, raw: str | bytes) -> str | None:
        """Verwerk één JSON-frame en geef het antwoordframe (of ``None``) terug."""
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        try:
            message = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return self._encode(self._call_error("0", "FormationViolation", "ongeldige JSON"))
        if not isinstance(message, list) or not message:
            return self._encode(self._call_error("0", "FormationViolation", "frame is geen array"))
        message_type = message[0]
        state = self.state(charge_point_id)
        assert state is not None
        state.last_seen = datetime.now(UTC)
        if message_type == 2:
            return await self._handle_call(state, message)
        if message_type == 3:
            self._handle_call_result(state, message)
            return None
        if message_type == 4:
            self._handle_call_error(state, message)
            return None
        return self._encode(self._call_error("0", "FormationViolation", "onbekend berichttype"))

    async def _handle_call(self, state: ChargePointState, message: list[Any]) -> str:
        if len(message) < 4 or not isinstance(message[2], str) or not isinstance(message[3], dict):
            return self._encode(self._call_error(message[1] if len(message) > 1 else "0", "FormationViolation", "ongeldige Call"))
        message_id, action, payload = message[1], message[2], message[3]
        handler = self._actions().get(action)
        if handler is None:
            return self._encode(
                self._call_error(message_id, "NotImplemented", f"actie {action!r} niet ondersteund")
            )
        try:
            result = await handler(state, payload)
        except Exception as exc:  # pragma: no cover - defensieve grens
            logger.exception("OCPP-actie %s faalde", action)
            return self._encode(self._call_error(message_id, "InternalError", f"{action}: {exc}"))
        return self._encode([3, message_id, result])

    def _handle_call_result(self, state: ChargePointState, message: list[Any]) -> None:
        if len(message) < 3:
            return
        future = state.pending.pop(str(message[1]), None)
        if future is not None and not future.done():
            future.set_result(message[2] if isinstance(message[2], dict) else {})

    def _handle_call_error(self, state: ChargePointState, message: list[Any]) -> None:
        if len(message) < 4:
            return
        future = state.pending.pop(str(message[1]), None)
        if future is not None and not future.done():
            future.set_exception(OcppCallError(f"{message[2]}: {message[3]}"))

    @staticmethod
    def _encode(message: list[Any]) -> str:
        return json.dumps(message, separators=(",", ":"), ensure_ascii=False)

    @staticmethod
    def _call_error(
        message_id: Any,
        code: str,
        description: str,
        details: dict[str, Any] | None = None,
    ) -> list[Any]:
        return [4, message_id, code, description, details or {}]

    def _actions(self) -> dict[str, Callable[[ChargePointState, dict[str, Any]], Awaitable[dict[str, Any]]]]:
        return {
            "BootNotification": self._on_boot_notification,
            "Heartbeat": self._on_heartbeat,
            "StatusNotification": self._on_status_notification,
            "Authorize": self._on_authorize,
            "StartTransaction": self._on_start_transaction,
            "MeterValues": self._on_meter_values,
            "StopTransaction": self._on_stop_transaction,
            "RemoteStartTransaction": self._on_remote_start,
            "RemoteStopTransaction": self._on_remote_stop,
            "SetChargingProfile": self._on_set_charging_profile,
            "ClearChargingProfile": self._on_clear_charging_profile,
            "GetConfiguration": self._on_get_configuration,
            "ChangeConfiguration": self._on_change_configuration,
            "TriggerMessage": self._on_trigger_message,
            "Reset": self._on_reset,
        }

    # ------------------------------------------------------------------
    # Inkomende acties
    # ------------------------------------------------------------------
    async def _on_boot_notification(
        self, state: ChargePointState, payload: dict[str, Any]
    ) -> dict[str, Any]:
        state.vendor = str(payload.get("chargePointVendor", ""))
        state.model = str(payload.get("chargePointModel", ""))
        state.serial = str(payload.get("chargePointSerialNumber", ""))
        state.firmware = str(payload.get("firmwareVersion", ""))
        interval = payload.get("interval")
        if isinstance(interval, (int, float)) and interval > 0:
            state.heartbeat_interval = int(interval)
        else:
            state.heartbeat_interval = self.heartbeat_interval
        state.configuration["HeartbeatInterval"] = str(state.heartbeat_interval)
        state.configuration["ChargePointVendor"] = state.vendor
        state.configuration["ChargePointModel"] = state.model
        state.connected = True
        if state.default_profile_a > 0:
            profile = self.build_charging_profile_payload(
                state, limit_a=state.default_profile_a, purpose="TxDefaultProfile"
            )
            state.queued.append(("SetChargingProfile", profile))
        return {
            "status": "Accepted",
            "currentTime": iso_z(datetime.now(UTC)),
            "interval": state.heartbeat_interval,
        }

    async def _on_heartbeat(self, state: ChargePointState, payload: dict[str, Any]) -> dict[str, Any]:
        state.last_seen = datetime.now(UTC)
        state.connected = True
        return {"currentTime": iso_z(datetime.now(UTC))}

    async def _on_status_notification(
        self, state: ChargePointState, payload: dict[str, Any]
    ) -> dict[str, Any]:
        status = str(payload.get("status", "Available"))
        connector = int(payload.get("connectorId", self.connector_id) or 0)
        state.status = status
        state.connector_status[connector] = status
        state.last_seen = datetime.now(UTC)
        self._emit(
            "state",
            state.charge_point_id,
            {"status": status, "connector_id": connector, "error_code": payload.get("errorCode", "")},
        )
        return {}

    async def _on_authorize(self, state: ChargePointState, payload: dict[str, Any]) -> dict[str, Any]:
        state.id_tag = str(payload.get("idTag", ""))
        return {"idTagInfo": {"status": "Accepted"}}

    async def _on_start_transaction(
        self, state: ChargePointState, payload: dict[str, Any]
    ) -> dict[str, Any]:
        self._transaction_seq += 1
        transaction_id = self._transaction_seq
        state.transaction_id = transaction_id
        state.session_id = f"{state.charge_point_id}-{transaction_id}"
        state.id_tag = str(payload.get("idTag", state.id_tag))
        state.vehicle = str(payload.get("vehicle", state.vehicle))
        state.meter_start_wh = self._to_float(payload.get("meterStart"), 0.0) or 0.0
        state.meter_stop_wh = None
        state.last_meter_wh = state.meter_start_wh
        state.last_meter_ts = self._timestamp(payload.get("timestamp"))
        energy = 0.0
        self._emit(
            "ev_session_started",
            state.charge_point_id,
            {
                "transaction_id": transaction_id,
                "session_id": state.session_id,
                "asset_id": self.asset_ids.get(state.charge_point_id, self.default_asset_id),
                "tag": state.id_tag,
                "vehicle": state.vehicle,
                "meter_start_kwh": round(state.meter_start_wh / 1000.0, 6),
                "energy_kwh": energy,
            },
            state.last_meter_ts,
        )
        return {"transactionId": transaction_id, "idTagInfo": {"status": "Accepted"}}

    async def _on_meter_values(
        self, state: ChargePointState, payload: dict[str, Any]
    ) -> dict[str, Any]:
        values = self.parse_meter_values(payload)
        if values["transaction_id"] is not None and state.transaction_id is None:
            state.transaction_id = int(values["transaction_id"])
            state.session_id = f"{state.charge_point_id}-{state.transaction_id}"
        if values["energy_wh"] is not None:
            state.last_meter_wh = values["energy_wh"]
        if values["power_w"] is not None:
            state.last_power_w = values["power_w"]
        if values["soc_pct"] is not None:
            state.last_soc_pct = values["soc_pct"]
        if values["current_a"] is not None:
            state.last_current_a = values["current_a"]
        state.last_meter_ts = values["ts"] or datetime.now(UTC)
        state.last_seen = datetime.now(UTC)
        energy_kwh = 0.0
        if state.last_meter_wh is not None:
            energy_kwh = max(0.0, state.last_meter_wh - state.meter_start_wh) / 1000.0
        self._emit(
            "ev_meter",
            state.charge_point_id,
            {
                "transaction_id": state.transaction_id,
                "session_id": state.session_id,
                "asset_id": self.asset_ids.get(state.charge_point_id, self.default_asset_id),
                "meter_wh": state.last_meter_wh,
                "energy_kwh": round(energy_kwh, 6),
                "power_w": state.last_power_w,
                "soc_pct": state.last_soc_pct,
                "current_a": state.last_current_a,
                "meter_start_kwh": round(state.meter_start_wh / 1000.0, 6),
                "tag": state.id_tag,
                "vehicle": state.vehicle,
            },
            state.last_meter_ts,
        )
        return {}

    async def _on_stop_transaction(
        self, state: ChargePointState, payload: dict[str, Any]
    ) -> dict[str, Any]:
        transaction_id = payload.get("transactionId", state.transaction_id)
        meter_stop = self._to_float(payload.get("meterStop"), None)
        if meter_stop is None:
            meter_stop = state.last_meter_wh if state.last_meter_wh is not None else state.meter_start_wh
        state.meter_stop_wh = float(meter_stop)
        state.last_meter_wh = float(meter_stop)
        state.last_meter_ts = self._timestamp(payload.get("timestamp")) or datetime.now(UTC)
        energy_kwh = max(0.0, float(meter_stop) - state.meter_start_wh) / 1000.0
        data = {
            "transaction_id": transaction_id,
            "session_id": state.session_id,
            "asset_id": self.asset_ids.get(state.charge_point_id, self.default_asset_id),
            "meter_start_kwh": round(state.meter_start_wh / 1000.0, 6),
            "meter_stop_kwh": round(float(meter_stop) / 1000.0, 6),
            "energy_kwh": round(energy_kwh, 6),
            "reason": payload.get("reason", ""),
            "tag": state.id_tag,
            "vehicle": state.vehicle,
        }
        self._emit("ev_session_stopped", state.charge_point_id, data, state.last_meter_ts)
        state.transaction_id = None
        state.session_id = None
        state.last_power_w = 0.0
        state.last_current_a = 0.0
        return {"idTagInfo": {"status": "Accepted"}}

    async def _on_remote_start(
        self, state: ChargePointState, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return {"status": "Accepted"}

    async def _on_remote_stop(
        self, state: ChargePointState, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return {"status": "Accepted"}

    async def _on_set_charging_profile(
        self, state: ChargePointState, payload: dict[str, Any]
    ) -> dict[str, Any]:
        profile = payload.get("csChargingProfiles") or {}
        purpose = str(profile.get("chargingProfilePurpose", ""))
        limit = self._profile_limit(profile)
        if limit is not None and purpose == "TxDefaultProfile":
            state.default_profile_a = limit
        return {"status": "Accepted"}

    async def _on_clear_charging_profile(
        self, state: ChargePointState, payload: dict[str, Any]
    ) -> dict[str, Any]:
        state.default_profile_a = self.default_profile_a
        return {"status": "Accepted"}

    async def _on_get_configuration(
        self, state: ChargePointState, payload: dict[str, Any]
    ) -> dict[str, Any]:
        requested = payload.get("key")
        configuration = dict(state.configuration)
        keys = [str(key) for key in requested] if isinstance(requested, list) else list(configuration)
        values = [
            {"key": key, "readonly": key in self._readonly_keys(), "value": configuration.get(key, "")}
            for key in keys
            if key in configuration
        ]
        unknown = [key for key in keys if key not in configuration]
        return {"configurationKey": values, "unknownKey": unknown}

    async def _on_change_configuration(
        self, state: ChargePointState, payload: dict[str, Any]
    ) -> dict[str, Any]:
        key = str(payload.get("key", ""))
        value = str(payload.get("value", ""))
        if not key:
            return {"status": "Rejected"}
        if key in self._readonly_keys():
            return {"status": "Rejected"}
        state.configuration[key] = value
        if key == "HeartbeatInterval":
            with contextlib.suppress(ValueError):
                state.heartbeat_interval = max(1, int(value))
        return {"status": "Accepted"}

    async def _on_trigger_message(
        self, state: ChargePointState, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return {"status": "Accepted"}

    async def _on_reset(self, state: ChargePointState, payload: dict[str, Any]) -> dict[str, Any]:
        state.status = "Unavailable"
        return {"status": "Accepted"}

    # ------------------------------------------------------------------
    # Uitgaande Calls
    # ------------------------------------------------------------------
    def queue_call(self, charge_point_id: str, action: str, payload: dict[str, Any]) -> None:
        """Zet een Call klaar; de verbindingslus verstuurt hem na het antwoord."""
        state = self.state(charge_point_id)
        assert state is not None
        state.queued.append((action, payload))

    def drain_queued(self, charge_point_id: str) -> list[tuple[str, dict[str, Any]]]:
        state = self.states.get(charge_point_id)
        if state is None:
            return []
        queued, state.queued = state.queued, []
        return queued

    async def flush_queued(self, charge_point_id: str) -> None:
        state = self.states.get(charge_point_id)
        if state is None or state.connection is None:
            return
        for action, payload in self.drain_queued(charge_point_id):
            try:
                await self.begin_call(charge_point_id, action, payload)
            except OcppError as exc:
                logger.warning("OCPP: kon %s niet versturen: %s", action, exc)

    async def begin_call(
        self, charge_point_id: str, action: str, payload: dict[str, Any]
    ) -> asyncio.Future[dict[str, Any]]:
        """Verstuur een Call en geef de future voor het antwoord terug."""
        state = self.states.get(charge_point_id)
        if state is None or state.connection is None:
            raise OcppError(f"geen verbinding met laadpaal {charge_point_id!r}")
        self._message_seq += 1
        message_id = self._message_seq
        frame = [2, str(message_id), action, payload]
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        future.add_done_callback(self._consume_future_exception)
        state.pending[str(message_id)] = future
        try:
            await state.connection.send(json.dumps(frame, separators=(",", ":")))
        except Exception as exc:
            state.pending.pop(str(message_id), None)
            raise OcppError(f"versturen van {action} faalde: {exc}") from exc
        return future

    async def send_call(
        self,
        charge_point_id: str,
        action: str,
        payload: dict[str, Any],
        *,
        timeout_s: float = 10.0,
    ) -> dict[str, Any]:
        """Verstuur een Call en wacht op het CallResult."""
        future = await self.begin_call(charge_point_id, action, payload)
        try:
            return await asyncio.wait_for(future, timeout=timeout_s)
        except TimeoutError as exc:
            self.states[charge_point_id].pending = {
                key: value for key, value in self.states[charge_point_id].pending.items() if value is not future
            }
            raise OcppTimeout(f"geen antwoord op {action} binnen {timeout_s:.0f} s") from exc

    # ------------------------------------------------------------------
    # Smart Charging
    # ------------------------------------------------------------------
    def build_charging_profile_payload(
        self,
        state: ChargePointState,
        *,
        limit_a: float | None = None,
        purpose: str = "TxDefaultProfile",
        connector_id: int | None = None,
        stack_level: int = 0,
        transaction_id: int | None = None,
    ) -> dict[str, Any]:
        """Bouw een OCPP 1.6 ``SetChargingProfile``-payload (A, numberPhases)."""
        limit = self.default_profile_a if limit_a is None else float(limit_a)
        limit = max(0.0, min(limit, self.max_current_a))
        self._profile_seq += 1
        profile: dict[str, Any] = {
            "chargingProfileId": self._profile_seq,
            "stackLevel": int(stack_level),
            "chargingProfilePurpose": purpose,
            "chargingProfileKind": "Relative",
            "chargingSchedule": {
                "chargingRateUnit": "A",
                "chargingSchedulePeriod": [
                    {
                        "startPeriod": 0,
                        "limit": round(limit, 2),
                        "numberPhases": self.phases,
                    }
                ],
            },
        }
        if purpose == "TxProfile":
            tx_id = transaction_id if transaction_id is not None else state.transaction_id
            if tx_id is not None:
                profile["transactionId"] = int(tx_id)
        return {
            "connectorId": int(connector_id if connector_id is not None else self.connector_id),
            "csChargingProfiles": profile,
        }

    def build_remote_start_payload(self, state: ChargePointState, id_tag: str = "HEMS") -> dict[str, Any]:
        return {"idTag": id_tag or "HEMS", "connectorId": self.connector_id}

    def build_remote_stop_payload(self, state: ChargePointState) -> dict[str, Any]:
        return {"transactionId": int(state.transaction_id or 0)}

    # ------------------------------------------------------------------
    # Compatibiliteitsaliassen
    # ------------------------------------------------------------------
    async def handle_message(self, charge_point_id: str, raw: str | bytes) -> str | None:
        """Alias voor :meth:`process_frame` (testbaar buiten een socket)."""
        return await self.process_frame(charge_point_id, raw)

    async def handle_frame(self, charge_point_id: str, raw: str | bytes) -> str | None:
        """Alias voor :meth:`process_frame`."""
        return await self.process_frame(charge_point_id, raw)

    def build_set_charging_profile_payload(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Alias voor :meth:`build_charging_profile_payload`."""
        return self.build_charging_profile_payload(*args, **kwargs)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def parse_meter_values(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Haal energie (Wh), vermogen (W), SoC en stroom uit een MeterValues-call."""
        result: dict[str, Any] = {
            "energy_wh": None,
            "power_w": None,
            "soc_pct": None,
            "current_a": None,
            "ts": None,
            "transaction_id": payload.get("transactionId"),
        }
        groups = payload.get("meterValue") or []
        if not isinstance(groups, list):
            return result
        for group in groups:
            if not isinstance(group, dict):
                continue
            timestamp = self._timestamp(group.get("timestamp"))
            if timestamp is not None:
                result["ts"] = timestamp
            samples = group.get("sampledValue") or []
            if not isinstance(samples, list):
                continue
            for sample in samples:
                if not isinstance(sample, dict):
                    continue
                measurand = str(sample.get("measurand", "Energy.Active.Import.Register"))
                unit = str(sample.get("unit", "")).lower()
                value = self._to_float(sample.get("value"), None)
                if value is None:
                    continue
                if measurand.startswith("Energy.Active.Import"):
                    result["energy_wh"] = value * 1000.0 if unit == "kwh" else value
                elif measurand.startswith("Power"):
                    result["power_w"] = value * 1000.0 if unit == "kw" else value
                elif measurand == "SoC":
                    result["soc_pct"] = value
                elif measurand.startswith("Current"):
                    result["current_a"] = value
        return result

    def _profile_limit(self, profile: dict[str, Any]) -> float | None:
        schedule = profile.get("chargingSchedule") or {}
        periods = schedule.get("chargingSchedulePeriod") or []
        if isinstance(periods, list) and periods and isinstance(periods[0], dict):
            return self._to_float(periods[0].get("limit"), None)
        return None

    def _default_configuration(self) -> dict[str, str]:
        return {
            "HeartbeatInterval": str(self.heartbeat_interval),
            "ConnectionTimeOut": "60",
            "MeterValueSampleInterval": "10",
            "NumberOfConnectors": "1",
            "SupportedFeatureProfiles": "Core,RemoteTrigger,SmartCharging",
        }

    @staticmethod
    def _readonly_keys() -> set[str]:
        return {"ChargePointVendor", "ChargePointModel", "ChargePointSerialNumber"}

    @staticmethod
    def _consume_future_exception(future: asyncio.Future[Any]) -> None:
        if not future.cancelled():
            future.exception()

    @staticmethod
    def _to_float(value: Any, default: float | None) -> float | None:
        if value is None:
            return default
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _timestamp(value: Any) -> datetime | None:
        if value is None:
            return None
        try:
            return parse_datetime(str(value))
        except (TypeError, ValueError):
            return None


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------
class OcppAdapter(Adapter):
    """OCPP 1.6J Central System dat één of meer laadpalen bedient."""

    type = "ocpp"

    def __init__(
        self,
        adapter_id: str,
        config: AdapterConfig,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> None:
        super().__init__(adapter_id, config, assets, tz)
        opts = self.options
        self.host = str(opts.get("host", "0.0.0.0"))
        self.port = self._option_int(opts, "port", 9000)
        self.configured_cp = str(opts.get("charge_point_id", "")).strip()
        self.default_profile_a = self._option_float(opts, "default_profile_a", 6.0)
        self.max_current_a = self._option_float(opts, "max_current_a", 16.0)
        self.min_current_a = self._option_float(opts, "min_current_a", 0.0)
        self.phases = self._option_int(opts, "phases", 3)
        self.voltage_v = self._option_float(opts, "voltage_v", 230.0)
        self.connector_id = self._option_int(opts, "connector_id", 1)
        self.call_timeout_s = max(1.0, self._option_float(opts, "call_timeout_s", 10.0))

        ev_assets = self.assets_of_kind(AssetKind.EV_CHARGER)
        self.handler = OCPPHandler(
            heartbeat_interval=self._option_int(opts, "heartbeat_interval", 60),
            default_profile_a=self.default_profile_a,
            max_current_a=self.max_current_a,
            phases=self.phases,
            connector_id=self.connector_id,
            emit=self._on_protocol_event,
        )
        self.handler.default_asset_id = ev_assets[0].id if ev_assets else "ev_charger"
        for asset in ev_assets:
            cp_id = str(asset.options.get("charge_point_id", "")).strip()
            if cp_id:
                self.handler.asset_ids[cp_id] = asset.id
        self._server: Any = None
        self._desired_current_a: dict[str, float] = {}
        self._desired_on: dict[str, bool] = {}

    @property
    def charge_points(self) -> dict[str, ChargePointState]:
        """Toestand per charge point (alias voor ``handler.states``)."""
        return self.handler.states

    # ------------------------------------------------------------------
    # Levenscyclus
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if self._server is not None:
            return
        try:
            from websockets.asyncio.server import serve
        except ImportError as exc:  # pragma: no cover - dependency is aanwezig
            self._set_health(DeviceHealth.OFFLINE, f"websockets ontbreekt: {exc}")
            self._warning("OCPP: websockets is niet geïnstalleerd")
            return
        try:
            self._server = await serve(
                self._client_handler,
                self.host,
                self.port,
                subprotocols=[SUBPROTOCOL],  # type: ignore[list-item]
            )
        except Exception as exc:
            self._set_health(DeviceHealth.OFFLINE, f"OCPP-listener faalde: {exc}")
            self._warning(f"OCPP: kon niet luisteren op {self.host}:{self.port}: {exc}")
            self._server = None
            return
        self._started = True
        self._set_health(DeviceHealth.ONLINE, f"OCPP luistert op {self.host}:{self.port}")
        self.log.info("OCPP Central System op %s:%s", self.host, self.port)

    async def stop(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            with contextlib.suppress(Exception):
                await server.close(close_connections=True)
            wait_closed = getattr(server, "wait_closed", None)
            if wait_closed is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(wait_closed(), timeout=5.0)
        for cp_id in list(self.handler.states):
            self.handler.detach(cp_id)
        self._started = False
        self._set_health(DeviceHealth.OFFLINE, "OCPP gestopt")

    async def _client_handler(self, websocket: Any) -> None:
        request = getattr(websocket, "request", None)
        path = getattr(request, "path", "") if request is not None else getattr(websocket, "path", "")
        charge_point_id = self._parse_path(path)
        if not charge_point_id:
            with contextlib.suppress(Exception):
                await websocket.close(code=1008, reason="ongeldig OCPP-pad")
            return
        if getattr(websocket, "subprotocol", None) not in (None, SUBPROTOCOL):
            with contextlib.suppress(Exception):
                await websocket.close(code=1002, reason="subprotocol moet ocpp1.6 zijn")
            return
        self.handler.attach(charge_point_id, websocket)
        self._set_health(DeviceHealth.ONLINE, f"OCPP: {charge_point_id} verbonden")
        try:
            async for raw in websocket:
                response = await self.handler.process_frame(charge_point_id, raw)
                if response is not None:
                    await websocket.send(response)
                await self.handler.flush_queued(charge_point_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.log.info("OCPP-verbinding %s eindigde: %s", charge_point_id, exc)
        finally:
            self.handler.detach(charge_point_id, websocket)
            if self._server is not None and not any(
                state.connected for state in self.handler.states.values()
            ):
                self._set_health(DeviceHealth.ONLINE, "OCPP luistert; geen laadpaal verbonden")

    @staticmethod
    def _parse_path(path: str) -> str:
        cleaned = str(path).split("?", 1)[0]
        parts = [part for part in cleaned.strip("/").split("/") if part]
        if len(parts) >= 2 and parts[0] == "ocpp":
            return unquote(parts[1])
        return ""

    def _on_protocol_event(
        self, kind: str, asset_id: str, data: dict[str, Any], ts: datetime
    ) -> None:
        self._emit(kind, asset_id, data, ts)

    # ------------------------------------------------------------------
    # Lezen
    # ------------------------------------------------------------------
    async def read(self) -> AdapterSnapshot:
        try:
            states: list[AssetState] = []
            ev_assets = self.assets_of_kind(AssetKind.EV_CHARGER)
            for asset in ev_assets:
                cp_id = self._charge_point_for_asset(asset.id, create=False)
                state = self.handler.states.get(cp_id) if cp_id else None
                states.append(self._asset_state(asset, state))
            if self._server is not None and any(
                state.connected for state in self.handler.states.values()
            ):
                self._set_health(DeviceHealth.ONLINE, "OCPP: laadpaal verbonden")
            elif self._server is not None:
                self._set_health(DeviceHealth.ONLINE, "OCPP luistert; geen laadpaal verbonden")
            warnings: list[str] = []
            if self._server is None and not self.started:
                warnings.append("OCPP: server is niet gestart")
            return self._snapshot(states, None, warnings)
        except Exception as exc:  # pragma: no cover - defensieve grens
            self._set_health(DeviceHealth.OFFLINE, f"OCPP-leesfout: {exc}")
            return self._snapshot([], None, [f"OCPP {self.adapter_id}: leesfout {exc}"])

    def _asset_state(self, asset: AssetConfig, state: ChargePointState | None) -> AssetState:
        if state is None or not state.connected:
            return self._state(
                asset,
                power_w=0.0,
                online=False,
                detail="laadpaal niet verbonden",
                extra={
                    "connected": False,
                    "charging": False,
                    "transaction_id": None,
                    "session_id": None,
                    "meter_start_kwh": None,
                    "meter_stop_kwh": None,
                    "energy_kwh": 0.0,
                    "tag": "",
                    "vehicle": "",
                    "last_meter_ts": None,
                    "cp_connected": False,
                },
                health=DeviceHealth.OFFLINE,
            )
        energy_kwh = 0.0
        if state.last_meter_wh is not None:
            energy_kwh = max(0.0, state.last_meter_wh - state.meter_start_wh) / 1000.0
        ev_connected = state.transaction_id is not None or state.status in {
            "Preparing",
            "Charging",
            "SuspendedEV",
            "SuspendedEVSE",
            "Finishing",
        }
        charging = state.status == "Charging" or (
            state.transaction_id is not None and state.last_power_w > 0
        )
        return self._state(
            asset,
            power_w=state.last_power_w,
            soc_pct=state.last_soc_pct,
            energy_kwh=energy_kwh,
            current_a=state.last_current_a,
            phases=self.phases,
            online=state.connected,
            detail=f"OCPP {state.charge_point_id}: {state.status}",
            extra={
                "connected": ev_connected,
                "cp_connected": state.connected,
                "charging": charging,
                "transaction_id": state.transaction_id,
                "session_id": state.session_id,
                "meter_start_kwh": round(state.meter_start_wh / 1000.0, 6),
                "meter_stop_kwh": None
                if state.meter_stop_wh is None
                else round(state.meter_stop_wh / 1000.0, 6),
                "energy_kwh": round(energy_kwh, 6),
                "tag": state.id_tag,
                "vehicle": state.vehicle,
                "last_meter_ts": state.last_meter_ts.isoformat() if state.last_meter_ts else None,
                "status": state.status,
                "charge_point_id": state.charge_point_id,
            },
            health=DeviceHealth.ONLINE,
        )

    # ------------------------------------------------------------------
    # Commando's
    # ------------------------------------------------------------------
    async def apply(self, command: ControlCommand) -> CommandResult:
        try:
            return await self._apply(command)
        except Exception as exc:  # pragma: no cover - defensieve grens
            return self._failure(command, f"OCPP kon commando niet uitvoeren: {exc}")

    async def _apply(self, command: ControlCommand) -> CommandResult:
        asset = self.asset(command.asset_id)
        if asset is None:
            return self._failure(command, f"onbekend asset {command.asset_id!r}")
        if asset.kind is not AssetKind.EV_CHARGER:
            return self._failure(command, f"OCPP stuurt alleen EV-laders aan, niet {asset.kind.value}")
        cp_id = self._charge_point_for_asset(asset.id)
        state = self.handler.states.get(cp_id) if cp_id else None
        action = command.action

        if action in (CommandAction.SET_CURRENT, CommandAction.SET_POWER, CommandAction.SET_CHARGING_PROFILE):
            current = self._current_from_command(command)
            if current is None:
                return self._failure(command, "geen stroom- of vermogenswaarde meegegeven")
            self._desired_current_a[asset.id] = current
            if state is None or not state.connected:
                return self._result(
                    command,
                    ok=False,
                    applied=False,
                    message=f"laadpaal niet verbonden; {current:.1f} A lokaal opgeslagen als default",
                )
            return await self._send_profiles(command, cp_id, state, current)

        if action is CommandAction.SET_ON_OFF:
            value = command.value if command.value is not None else command.payload.get("on")
            if value is None:
                return self._failure(command, "SET_ON_OFF zonder waarde")
            on = bool(value)
            self._desired_on[asset.id] = on
            if state is None or not state.connected:
                return self._result(
                    command,
                    ok=False,
                    applied=False,
                    message=f"laadpaal niet verbonden; {'aan' if on else 'uit'} lokaal opgeslagen",
                )
            if on:
                payload = self.handler.build_remote_start_payload(state, str(command.payload.get("id_tag", "HEMS")))
                return await self._send_simple(command, cp_id, "RemoteStartTransaction", payload)
            if state.transaction_id is None:
                return self._result(
                    command, ok=True, applied=False, message="geen actieve transactie om te stoppen"
                )
            payload = self.handler.build_remote_stop_payload(state)
            return await self._send_simple(command, cp_id, "RemoteStopTransaction", payload)

        if action is CommandAction.CURTAIL:
            fraction = command.payload.get("fraction")
            if fraction is None and command.value is not None:
                fraction = 0.0 if command.value <= 0 else None
            if fraction is None:
                return self._result(command, ok=False, applied=False, message="CURTAIL zonder fraction")
            current = self.max_current_a * max(0.0, min(1.0, float(fraction)))
            self._desired_current_a[asset.id] = current
            if state is None or not state.connected:
                return self._result(command, ok=False, applied=False, message="laadpaal niet verbonden")
            return await self._send_profiles(command, cp_id, state, current)

        if action is CommandAction.SET_SOC_TARGET:
            return self._result(
                command,
                ok=True,
                applied=False,
                message="SoC-doel hoort bij de auto; OCPP 1.6 kent geen SoC-setpoint",
            )

        return self._failure(command, f"OCPP ondersteunt actie {action.value!r} niet")

    async def _send_profiles(
        self,
        command: ControlCommand,
        cp_id: str,
        state: ChargePointState,
        current: float,
    ) -> CommandResult:
        default_payload = self.handler.build_charging_profile_payload(
            state, limit_a=current, purpose="TxDefaultProfile"
        )
        results: list[str] = []
        applied = True
        message_parts: list[str] = []
        try:
            result = await self.handler.send_call(
                cp_id, "SetChargingProfile", default_payload, timeout_s=self.call_timeout_s
            )
            status = str(result.get("status", "Accepted"))
            results.append(f"TxDefaultProfile {status}")
            applied = applied and status == "Accepted"
            message_parts.append(f"TxDefaultProfile {status}")
        except OcppError as exc:
            applied = False
            message_parts.append(f"TxDefaultProfile mislukt: {exc}")
        if state.transaction_id is not None:
            tx_payload = self.handler.build_charging_profile_payload(
                state,
                limit_a=current,
                purpose="TxProfile",
                transaction_id=state.transaction_id,
            )
            try:
                result = await self.handler.send_call(
                    cp_id, "SetChargingProfile", tx_payload, timeout_s=self.call_timeout_s
                )
                status = str(result.get("status", "Accepted"))
                results.append(f"TxProfile {status}")
                applied = applied and status == "Accepted"
                message_parts.append(f"TxProfile {status}")
            except OcppError as exc:
                applied = False
                message_parts.append(f"TxProfile mislukt: {exc}")
        return self._result(
            command,
            ok=bool(results),
            applied=applied,
            message="; ".join(message_parts) or "geen profiel verstuurd",
        )

    async def _send_simple(
        self,
        command: ControlCommand,
        cp_id: str,
        action: str,
        payload: dict[str, Any],
    ) -> CommandResult:
        try:
            result = await self.handler.send_call(cp_id, action, payload, timeout_s=self.call_timeout_s)
        except OcppError as exc:
            return self._result(command, ok=False, applied=False, message=f"{action} mislukt: {exc}")
        status = str(result.get("status", "Accepted"))
        return self._result(
            command,
            ok=status == "Accepted",
            applied=status == "Accepted",
            message=f"{action} {status}",
        )

    def _current_from_command(self, command: ControlCommand) -> float | None:
        payload = command.payload or {}
        value = command.value
        if command.action is CommandAction.SET_POWER:
            if value is None:
                value = payload.get("power_w")
            if value is None:
                return None
            return self._current_for_power(float(value))
        raw = value
        profile = payload.get("charging_profile") or payload.get("profile") or {}
        if raw is None:
            raw = payload.get(
                "limit_a",
                payload.get("current_a", payload.get("amps", profile.get("limit_a"))),
            )
        if raw is None:
            return None
        return self._clamp_current(float(raw))

    def _current_for_power(self, power_w: float) -> float:
        if power_w <= 0:
            return 0.0
        raw = power_w / (max(1, self.phases) * self.voltage_v)
        return self._clamp_current(raw)

    def _clamp_current(self, current: float) -> float:
        if current <= 0:
            return 0.0
        maximum = max(0.0, self.max_current_a)
        minimum = min(max(0.0, self.min_current_a), maximum)
        return max(min(current, maximum), minimum)

    def _charge_point_for_asset(self, asset_id: str, *, create: bool = True) -> str:
        asset = self.asset(asset_id)
        if asset is not None:
            configured = str(asset.options.get("charge_point_id", "")).strip()
            if configured:
                if create:
                    self.handler.state(configured)
                return configured
        if self.configured_cp:
            if create:
                self.handler.state(self.configured_cp)
            return self.configured_cp
        connected = [cp_id for cp_id, state in self.handler.states.items() if state.connected]
        if connected:
            return connected[0]
        if self.handler.states:
            return next(iter(self.handler.states))
        if create:
            cp_id = asset_id if asset_id else "unknown"
            self.handler.state(cp_id)
            return cp_id
        return ""


#: Alternatieve, voor de hand liggende klassenaam.
OCPPAdapter = OcppAdapter


#: Alternatieve klassenaam voor de testbare protocolhandler.
OCPPSession = OCPPHandler
