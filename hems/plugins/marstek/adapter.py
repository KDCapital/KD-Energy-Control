"""Adapter voor Marstek-accu's.

Eén adapter beheert één fysieke unit (één IP of één RS-485-adres). Meerdere
units worden als aparte adapters toegevoegd; de kern bundelt ze tot één
batterijgroep en de veiligheidslaag grijpt per unit en per fase in.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter, AdapterSnapshot
from ...config import AdapterConfig
from ...core.domain import (
    AssetConfig,
    AssetKind,
    AssetState,
    CommandAction,
    CommandResult,
    ControlCommand,
    ControlSource,
    DeviceHealth,
)
from ...core.timeutil import DEFAULT_TZ, UTC, ensure_utc
from .client import MarstekClient, MarstekError
from .control import MarstekController
from .modbus import ModbusMarstekClient
from .models import MarstekStatus
from .openapi import UdpMarstekClient

logger = logging.getLogger(__name__)


def _option_float(options: dict[str, Any], key: str, default: float) -> float:
    try:
        return float(options.get(key, default))
    except (TypeError, ValueError):
        return default


def _option_int(options: dict[str, Any], key: str, default: int) -> int:
    try:
        return int(options.get(key, default))
    except (TypeError, ValueError):
        return default


def _option_bool(options: dict[str, Any], key: str, default: bool = False) -> bool:
    value = options.get(key, default)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "ja", "on", "aan"}
    return bool(value)


def _text(options: dict[str, Any], key: str, default: str = "") -> str:
    value = options.get(key, default)
    return str(value).strip() if value is not None else default


def _transport(options: dict[str, Any]) -> str:
    name = _text(options, "transport").lower()
    if name in {"", "auto"}:
        return "modbus_tcp" if _text(options, "device") else "openapi"
    if name in {"udp", "open_api", "marstek_openapi"}:
        return "openapi"
    return name


def build_client(options: dict[str, Any]) -> MarstekClient:
    """Maak de juiste client voor de gekozen transporten."""
    transport = _transport(options)
    timeout = _option_float(options, "timeout_s", 4.0)
    if transport == "openapi":
        return UdpMarstekClient(
            _text(options, "host"),
            port=_option_int(options, "port", 30000),
            timeout_s=timeout,
            request_gap_s=_option_float(options, "request_gap_s", 2.5),
            local_port=_option_int(options, "local_port", 0),
            poll_extras_every=max(1, _option_int(options, "poll_extras_every", 5)),
        )
    if transport in {"modbus_rtu", "rtu", "serial"}:
        return ModbusMarstekClient(
            device=_text(options, "device"),
            unit_id=_option_int(options, "unit_id", 1),
            baudrate=_option_int(options, "baudrate", 115200),
            parity=_text(options, "parity", "N") or "N",
            stopbits=_option_int(options, "stopbits", 1),
            timeout_s=timeout,
            generation=_text(options, "generation", "auto") or "auto",
        )
    return ModbusMarstekClient(
        host=_text(options, "host"),
        port=_option_int(options, "port", 502),
        unit_id=_option_int(options, "unit_id", 1),
        timeout_s=timeout,
        generation=_text(options, "generation", "auto") or "auto",
    )


class MarstekAdapter(Adapter):
    """Leest en bestuurt één Marstek-unit."""

    type = "marstek"

    def __init__(
        self,
        adapter_config: AdapterConfig,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> None:
        super().__init__(adapter_config.id, adapter_config, assets, tz)
        self.options = dict(adapter_config.options or {})
        self.battery_assets = [asset for asset in assets if asset.kind is AssetKind.BATTERY]
        primary = self.battery_assets[0] if self.battery_assets else None
        phase_option = _option_int(self.options, "phase", 0) or None
        if phase_option not in (None, 1, 2, 3):
            phase_option = None
        self.phase = phase_option or (primary.phase if primary is not None else None)
        self.control_enabled = _option_bool(self.options, "control_enabled", True)
        self.grid_control = _text(self.options, "grid_control", "hems") or "hems"
        self.on_control_loss = _text(self.options, "on_control_loss", "idle") or "idle"
        self.poll_interval_s = max(5.0, _option_float(self.options, "poll_interval_s", 15.0))
        self.request_gap_s = max(0.0, _option_float(self.options, "request_gap_s", 2.5))
        limits = primary.limits if primary is not None else None
        self.capacity_kwh = max(
            0.0,
            _option_float(
                self.options,
                "battery_capacity_kwh",
                float(limits.capacity_kwh or 0.0) if limits is not None else 0.0,
            ),
        )
        self.max_charge_w = max(
            0.0,
            _option_float(
                self.options,
                "battery_max_charge_w",
                float(limits.max_charge_w or 0.0) if limits is not None else 0.0,
            ),
        )
        self.max_discharge_w = max(
            0.0,
            _option_float(
                self.options,
                "battery_max_discharge_w",
                float(limits.max_discharge_w or 0.0) if limits is not None else 0.0,
            ),
        )
        self.min_soc_pct = _option_float(
            self.options,
            "battery_min_soc_pct",
            float(limits.min_soc_pct) if limits is not None else 10.0,
        )
        self.max_soc_pct = _option_float(
            self.options,
            "battery_max_soc_pct",
            float(limits.max_soc_pct) if limits is not None else 100.0,
        )
        self.reserve_soc_pct = _option_float(
            self.options,
            "battery_reserve_soc_pct",
            self.min_soc_pct,
        )

        self._client: MarstekClient | None = None
        self._controller: MarstekController | None = None
        self._status: MarstekStatus | None = None
        self._last_error = ""
        self._last_ok: float | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._read_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Levenscyclus
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if self._client is not None:
            return
        try:
            self._client = build_client(self.options)
        except Exception as exc:  # ongeldige configuratie
            self._set_health(DeviceHealth.OFFLINE, f"Marstek-client maken mislukt: {exc}")
            return
        self._controller = MarstekController(
            self._client,
            control_enabled=self.control_enabled,
            grid_control=self.grid_control,
            on_control_loss=self.on_control_loss,
            max_charge_w=self.max_charge_w or 2500.0,
            max_discharge_w=self.max_discharge_w or 2500.0,
            min_soc_pct=self.min_soc_pct,
            max_soc_pct=self.max_soc_pct,
            reserve_soc_pct=self.reserve_soc_pct,
            min_interval_s=_option_float(self.options, "min_write_interval_s", 10.0),
        )
        await self._controller.start()
        with contextlib.suppress(Exception):
            await self._connect()
        self._stop.clear()
        self._poll_task = asyncio.create_task(
            self._poll_loop(), name=f"marstek-{self.adapter_id}"
        )

    async def _connect(self) -> None:
        if self._client is None:
            return
        try:
            await self._client.start()
        except MarstekError as exc:
            self._last_error = str(exc)
            self._set_health(DeviceHealth.OFFLINE, f"Marstek niet bereikbaar: {exc}")
            with contextlib.suppress(Exception):
                await self._client.close()
            return
        await self._poll_once()
        if self._health is DeviceHealth.ONLINE:
            status = self._status
            if (
                self._controller is not None
                and self.control_enabled
                and self.grid_control != "marstek_ct"
                and status is not None
                and (status.mode or "").strip().lower() == "passive"
            ):
                # Na een herstart kan een oud Passive-setpoint zijn blijven
                # staan; eerst de veilige stand kiezen.
                with contextlib.suppress(Exception):
                    await self._controller.release(
                        "start",
                        idle=self.on_control_loss != "auto_ct",
                    )
            self._set_health(DeviceHealth.ONLINE, "Marstek online")

    async def stop(self) -> None:
        self._stop.set()
        task = self._poll_task
        self._poll_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self._controller is not None:
            with contextlib.suppress(Exception):
                await self._controller.stop(release=True)
        client = self._client
        self._client = None
        if client is not None:
            with contextlib.suppress(Exception):
                await client.close()

    # ------------------------------------------------------------------
    # Lezen
    # ------------------------------------------------------------------
    async def _poll_loop(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                if self._client is None:
                    break
                await self._poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Marstek-poll mislukt voor %s", self.adapter_id)
                self._last_error = "onverwachte fout tijdens pollen"
                self._set_health(DeviceHealth.DEGRADED, self._last_error)
            elapsed = time.monotonic() - started
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stop.wait(), timeout=max(1.0, self.poll_interval_s - elapsed)
                )

    async def _poll_once(self) -> None:
        if self._client is None:
            return
        if self._controller is None:
            return
        if self._health is DeviceHealth.OFFLINE:
            # Na een leesfout is de verbinding gesloten; heropen haar.
            with contextlib.suppress(MarstekError):
                await self._client.start()
        async with self._read_lock:
            try:
                status = await self._client.read_status()
            except Exception as exc:
                self._last_error = str(exc)
                self._set_health(DeviceHealth.OFFLINE, f"Marstek leesfout: {exc}")
                # Probeer de volgende keer opnieuw te verbinden.
                with contextlib.suppress(Exception):
                    await self._client.close()
                return
        self._status = status
        self._last_ok = time.monotonic()
        self._last_error = ""
        # De app-selector (800/2500 W) en het model bepalen het echte
        # plafond; nooit boven de geconfigureerde waarde sturen.
        configured_charge = self.max_charge_w or 2500.0
        configured_discharge = self.max_discharge_w or 2500.0
        if status.max_charge_w and status.max_charge_w > 0:
            self._controller.max_charge_w = min(configured_charge, status.max_charge_w)
        if status.max_discharge_w and status.max_discharge_w > 0:
            self._controller.max_discharge_w = min(
                configured_discharge, status.max_discharge_w
            )
        self._controller.note_status(status)
        with contextlib.suppress(Exception):
            await self._controller.tick()
        if self._controller.state.value == "degraded":
            self._set_health(DeviceHealth.DEGRADED, self._controller.status()["last_error"])
        else:
            self._set_health(DeviceHealth.ONLINE, "Marstek online")

    def _stale_after_s(self) -> float:
        return max(30.0, 3.0 * self.poll_interval_s)

    def _is_stale(self) -> bool:
        if self._last_ok is None:
            return True
        return (time.monotonic() - self._last_ok) > self._stale_after_s()

    async def read(self) -> AdapterSnapshot:
        if not self.battery_assets:
            return self._snapshot([])
        now = datetime.now(UTC)
        if self._status is None or self._is_stale():
            offline_states = [self._offline_state(asset, now) for asset in self.battery_assets]
            return self._snapshot(offline_states)
        status = self._status
        states: list[AssetState] = []
        control = self._controller.status() if self._controller is not None else {}
        for asset in self.battery_assets:
            states.append(
                self._state(
                    asset,
                    power_w=status.power_w,
                    soc_pct=status.soc_pct,
                    energy_kwh=(
                        (status.soc_pct / 100.0) * (status.capacity_kwh or self.capacity_kwh)
                        if status.soc_pct is not None and (status.capacity_kwh or self.capacity_kwh)
                        else None
                    ),
                    temperature_c=status.temperature_c,
                    phases=1,
                    phase=self.phase,
                    online=True,
                    detail=f"{status.model_label or 'Marstek'} · {self.transport_name}",
                    extra={
                        **status.as_dict(),
                        "phase": self.phase,
                        "transport": self.transport_name,
                        "read_only": not self.control_enabled,
                        "capacity_kwh": status.capacity_kwh or self.capacity_kwh or None,
                        "control": control,
                        "raw": status.raw,
                        "firmware": status.firmware,
                    },
                )
            )
        warnings: list[str] = []
        if control.get("mode_drift"):
            warnings.append(
                f"Marstek {self.adapter_id}: modus is gewijzigd buiten de HEMS om; setpoint wordt hersteld."
            )
        return self._snapshot(states, warnings=warnings)

    def _offline_state(self, asset: AssetConfig, now: datetime) -> AssetState:
        reason = self._last_error or "nog geen meting"
        return AssetState(
            asset_id=asset.id,
            kind=asset.kind,
            ts=now,
            online=False,
            power_w=0.0,
            soc_pct=None,
            phases=1,
            phase=self.phase,
            health=DeviceHealth.OFFLINE,
            detail=f"Marstek offline: {reason}",
            extra={
                "phase": self.phase,
                "read_only": not self.control_enabled,
                "control": self._controller.status() if self._controller is not None else {},
                "error": reason,
            },
        )

    # ------------------------------------------------------------------
    # Schrijven
    # ------------------------------------------------------------------
    async def apply(self, command: ControlCommand) -> CommandResult:
        if self._controller is None:
            return self._failure(command, "Marstek-adapter is niet gestart")
        if command.action is not CommandAction.SET_POWER:
            return self._failure(
                command, f"Marstek ondersteunt {command.action.value!r} niet"
            )
        asset = self.asset(command.asset_id)
        if asset is None or asset.kind is not AssetKind.BATTERY:
            return self._failure(
                command,
                f"SET_POWER vereist een Marstek-batterij, kreeg {command.asset_id!r}",
            )
        if not self.control_enabled:
            return self._failure(
                command,
                "Marstek staat read-only; zet batterijbesturing aan om setpoints te sturen",
            )
        if self._status is None or self._is_stale():
            return self._failure(command, "Marstek is offline; geen setpoint verstuurd")
        value = command.value
        if value is None:
            value = command.payload.get("power_w")
        releasing = (
            command.mode == "self_consumption"
            or value is None
            or abs(float(value)) < 0.1
        )
        if self.grid_control == "marstek_ct" and not releasing:
            return self._failure(
                command,
                "Marstek-CT-regeling is actief; HEMS stuurt geen setpoints",
            )

        if releasing:
            idle = None
            if self.grid_control == "marstek_ct" or (
                self.grid_control == "hybrid" and command.mode == "self_consumption"
            ):
                idle = False
            outcome = await self._controller.release(
                command.reason or "release", idle=idle
            )
        else:
            outcome = await self._controller.set_power(
                float(value or 0.0),
                valid_until=command.valid_until,
                reason=command.reason,
                force=command.source is ControlSource.SAFETY,
            )
        return self._result(
            command,
            ok=outcome.ok,
            applied=outcome.applied,
            message=outcome.message,
        )

    async def read_register_block(self, address: int, count: int) -> list[int]:
        if self._client is None:
            raise MarstekError("Marstek-adapter is niet gestart")
        return await self._client.read_register_block(address, count)

    # ------------------------------------------------------------------
    # Diagnostiek
    # ------------------------------------------------------------------
    @property
    def transport_name(self) -> str:
        if self._client is not None:
            return self._client.transport_name
        transport = _transport(self.options)
        return transport

    @property
    def control_status(self) -> dict[str, Any] | None:
        return self._controller.status() if self._controller is not None else None

    def diagnostics(self) -> dict[str, Any]:
        data = super().diagnostics()
        status = self._status.as_dict() if self._status is not None else {}
        data.update(
            {
                "transport": self.transport_name,
                "host": _text(self.options, "host"),
                "port": _option_int(self.options, "port", 30000 if self.transport_name == "openapi" else 502),
                "device": _text(self.options, "device"),
                "phase": self.phase,
                "model": status.get("model_label", ""),
                "firmware": status.get("firmware", ""),
                "status": status,
                "control": self.control_status,
                "raw": status.get("raw", {}),
                "last_error": self._last_error,
                "last_read_age_s": (
                    round(time.monotonic() - self._last_ok, 1)
                    if self._last_ok is not None
                    else None
                ),
                "read_only": not self.control_enabled,
            }
        )
        return data


__all__ = ["MarstekAdapter", "build_client", "ensure_utc"]
