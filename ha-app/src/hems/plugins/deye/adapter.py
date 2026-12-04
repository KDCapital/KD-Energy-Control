"""Deye hybride omvormeradapter.

De adapter leest identiteit en telemetrie, kiest een familieprofiel en
delegeert schrijfacties naar :class:`DeyeRemoteController`. Zonder
``control_enabled`` is de adapter volledig read-only.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter, AdapterSnapshot
from ...core.domain import (
    AssetKind,
    AssetState,
    Capability,
    CommandAction,
    CommandResult,
    ControlCommand,
    DeviceHealth,
    MeterReading,
)
from ...core.timeutil import DEFAULT_TZ, UTC
from .control import ControlState, DeyeRemoteController
from .identity import DeyeIdentity, read_identity_auto
from .profiles import (
    FamilyProfile,
    ReadBlock,
    build_read_blocks,
    decode_points,
    filtered_points,
    high_addresses,
    profile_for_device_type,
    profile_for_id,
)
from .transports import (
    ByteSwapTransport,
    DeyeTransport,
    DeyeTransportError,
    ModbusTcpTransport,
    SolarmanV5Transport,
)

IDENTITY_REFRESH_S = 60.0


class DeyeAdapter(Adapter):
    type = "deye"
    meter_priority = 100

    def __init__(
        self,
        adapter_config: Any,
        assets: list[Any],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> None:
        super().__init__(adapter_config.id, adapter_config, assets, tz)
        opts = self.options
        self.host = str(opts.get("host", "")).strip()
        self.transport_name = str(opts.get("transport", "modbus_tcp")).strip()
        default_port = 8899 if self.transport_name == "solarman_v5" else 502
        self.port = self._option_int(opts, "port", default_port) or default_port
        self.unit_id = self._option_int(opts, "unit_id", 1)
        self.logger_serial = self._option_int(opts, "logger_serial", 0)
        self.profile_id = str(opts.get("profile", "auto") or "auto")
        self.ct_as_grid_meter = self._option_bool(opts, "ct_as_grid_meter", False)
        self.control_enabled = self._option_bool(opts, "control_enabled", False)
        self.interval_s = max(2.0, self._option_float(opts, "interval_s", 5.0))
        self.timeout_s = max(2.0, self._option_float(opts, "timeout_s", 5.0))
        self.stale_after_s = max(
            self.interval_s * 3,
            self._option_float(opts, "stale_after_s", 30.0),
        )

        self.pv_assets = [asset for asset in assets if asset.kind is AssetKind.PV_INVERTER]
        self.battery_assets = [asset for asset in assets if asset.kind is AssetKind.BATTERY]
        self.grid_assets = [asset for asset in assets if asset.kind is AssetKind.GRID_METER]

        self._transport: DeyeTransport = self._build_transport()
        self._transport_started = False
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._io_lock = asyncio.Lock()
        self._values: dict[str, float] = {}
        self._raw: dict[int, int] = {}
        self._last_ok: datetime | None = None
        self._identity: DeyeIdentity | None = None
        self._profile: FamilyProfile | None = None
        self._points: list[Any] = []
        self._blocks: list[ReadBlock] = []
        self._controller: DeyeRemoteController | None = None
        self._last_identity_at: datetime | None = None
        self._last_warnings: list[str] = []
        self._stale_remote_checked = False
        self._startup_notice = ""
        self._work_mode_raw: dict[int, int] = {}
        self._byte_swap = False
        self._test_lock = asyncio.Lock()

    def _build_transport(self) -> DeyeTransport:
        if self.transport_name in {"solarman_v5", "solarman"}:
            return SolarmanV5Transport(
                self.host,
                self.logger_serial,
                port=self.port,
                unit_id=self.unit_id,
                timeout_s=self.timeout_s,
            )
        return ModbusTcpTransport(
            self.host,
            port=self.port,
            unit_id=self.unit_id,
            timeout_s=self.timeout_s,
        )

    # ------------------------------------------------------------------
    # Levenscyclus
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if not self.host:
            self._set_health(DeviceHealth.OFFLINE, "Deye-host ontbreekt")
            self._warning("Deye: host ontbreekt")
            return
        if self.transport_name in {"solarman_v5", "solarman"} and not self.logger_serial:
            self._set_health(DeviceHealth.OFFLINE, "Solarman-serienummer ontbreekt")
            self._warning("Deye: Solarman V5 vereist het serienummer van de logger")
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._poll_loop(), name=f"deye-{self.adapter_id}")
        self._set_health(DeviceHealth.UNKNOWN, "wacht op eerste meting")

    async def stop(self) -> None:
        self._stop.set()
        controller = self._controller
        if controller is not None:
            with contextlib.suppress(Exception):
                await controller.stop(release=True)
            self._controller = None
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5.0)
        with contextlib.suppress(Exception):
            await self._transport.close()
        self._transport_started = False
        self._set_health(DeviceHealth.OFFLINE, "gestopt")

    # ------------------------------------------------------------------
    # Pollen
    # ------------------------------------------------------------------
    async def _ensure_transport(self) -> None:
        if self._transport_started:
            return
        await self._transport.start()
        self._transport_started = True

    async def _poll_loop(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                await self._ensure_transport()
                await self._refresh_identity()
                if not self._points:
                    raise DeyeTransportError("geen bruikbare Deye-punten voor dit profiel")

                raw: dict[int, int] = {}
                async with self._io_lock:
                    for block in self._blocks:
                        values = await self._transport.read_holding(block.start, block.count)
                        if len(values) != block.count:
                            raise DeyeTransportError(
                                f"blok {block.start}+{block.count} gaf {len(values)} registers"
                            )
                        for offset, value in enumerate(values):
                            raw[block.start + offset] = int(value)
                    if self._profile is not None and not self._profile.high_words_required:
                        for high_address in high_addresses(self._points):
                            with contextlib.suppress(Exception):
                                high = await self._transport.read_holding(high_address, 1)
                                raw[high_address] = int(high[0])

                    # 228/552 zijn optioneel en mogen een poll niet laten falen.
                    for optional_address in (228, 552):
                        with contextlib.suppress(Exception):
                            optional = await self._transport.read_holding(optional_address, 1)
                            raw[optional_address] = int(optional[0])

                    # 141-146: werkmodus, zero-export/CT-rol, solar sell en TOU.
                    # Alleen lezen; de plugin schrijft deze registers nooit.
                    with contextlib.suppress(Exception):
                        mode_values = await self._transport.read_holding(141, 6)
                        for offset, value in enumerate(mode_values):
                            self._work_mode_raw[141 + offset] = int(value)

                    if self.control_enabled and self._controller is not None:
                        control = self._controller.control
                        if control is not None:
                            with contextlib.suppress(Exception):
                                values = await self._transport.read_holding(
                                    control.enabled_register, 11
                                )
                                for offset, value in enumerate(values):
                                    raw[control.enabled_register + offset] = int(value)

                decoded = decode_points(self._points, raw)
                if 228 in raw:
                    decoded["allow_remote"] = float(raw[228])
                if 552 in raw:
                    decoded["grid_relay"] = float(raw[552])
                if 1100 in raw:
                    decoded["remote_mode_raw"] = float(raw[1100])
                if 1101 in raw:
                    decoded["watchdog_raw"] = float(raw[1101])
                if 1109 in raw:
                    decoded["remote_power_raw"] = float(raw[1109])
                self._raw = raw
                self._values = decoded
                self._last_ok = datetime.now(UTC)
                self._last_warnings = []
                self._set_health(
                    DeviceHealth.ONLINE,
                    f"{self._identity.model_label if self._identity else 'Deye'} online",
                )
                if self._controller is not None:
                    with contextlib.suppress(Exception):
                        await self._controller.observe(decoded)
                backoff = 1.0
                await self._sleep(self.interval_s)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_warnings = [f"Deye: {exc}"]
                self._set_health(DeviceHealth.OFFLINE, str(exc))
                self._warning(f"Deye {self.adapter_id}: {exc}")
                controller = self._controller
                if controller is not None:
                    with contextlib.suppress(Exception):
                        await controller.stop(release=True)
                    self._controller = None
                with contextlib.suppress(Exception):
                    await self._transport.close()
                self._transport_started = False
                self._stale_remote_checked = False
                self._last_identity_at = None
                await self._sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)

    async def _sleep(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)

    async def _refresh_identity(self) -> None:
        now = datetime.now(UTC)
        controller_missing = self.control_enabled and (
            self._controller is None or not self._controller.available
        )
        if (
            self._identity is not None
            and self._last_identity_at is not None
            and (now - self._last_identity_at).total_seconds() < IDENTITY_REFRESH_S
            and not controller_missing
        ):
            return
        async with self._io_lock:
            identity = await read_identity_auto(self._transport)
            if identity.byte_swap and not isinstance(self._transport, ByteSwapTransport):
                self._transport = ByteSwapTransport(self._transport)
                self._byte_swap = True
            if self.safe_mode:
                # Veilige modus: nooit Remote Mode aanraken, ook niet opschonen.
                self._stale_remote_checked = True
            elif not self._stale_remote_checked:
                with contextlib.suppress(Exception):
                    current = await self._transport.read_holding(1100, 1)
                    if int(current[0]) != 0:
                        await self._transport.write_register(1109, 1)
                        await self._transport.write_register(1109, 0)
                        await self._transport.write_register(1100, 0)
                        self._startup_notice = (
                            "Remote Mode stond bij de start nog aan en is automatisch "
                            "uitgeschakeld; de omvormer volgt weer zijn lokale regeling."
                        )
                        self.log.warning(
                            "Deye: achtergebleven Remote Mode bij start uitgeschakeld"
                        )
                    self._stale_remote_checked = True
        profile: FamilyProfile | None = None
        if self.profile_id and self.profile_id != "auto":
            candidate = profile_for_id(self.profile_id)
            if candidate is not None and identity.device_type in candidate.device_types:
                profile = candidate
            elif candidate is not None:
                self._warning(
                    f"Deye-profiel {candidate.id} past niet bij device type "
                    f"0x{identity.device_type:04X}; automatische detectie gebruikt"
                )
        if profile is None:
            profile = profile_for_device_type(identity.device_type)
        if profile is None:
            self._identity = identity
            self._profile = None
            self._points = []
            self._blocks = []
            self._set_health(
                DeviceHealth.DEGRADED,
                f"geen Deye-profiel voor device type 0x{identity.device_type:04X}",
            )
            self._warning(
                f"Deye: device type 0x{identity.device_type:04X} wordt nog niet ondersteund"
            )
            if self._controller is not None:
                with contextlib.suppress(Exception):
                    await self._controller.stop(release=True)
                self._controller = None
            self._last_identity_at = now
            return

        points = filtered_points(profile, identity)
        blocks = build_read_blocks(points, include_high=profile.high_words_required)
        self._identity = identity
        self._profile = profile
        self._points = points
        self._blocks = blocks
        self._last_identity_at = now

        if self._controller is not None:
            if (
                not identity.control_ready
                or profile.control is None
                or not self._controller.available
            ):
                with contextlib.suppress(Exception):
                    await self._controller.stop(release=True)
                self._controller = None
            else:
                self._controller.update(identity, profile)
        if (
            self.control_enabled
            and not self.safe_mode
            and self._controller is None
            and identity.control_ready
            and profile.control is not None
        ):
            controller = DeyeRemoteController(
                transport=self._transport,
                lock=self._io_lock,
                identity=identity,
                profile=profile,
                options=self.options,
                values=lambda: self._values,
                control_enabled=True,
            )
            await controller.start()
            self._controller = controller

    # ------------------------------------------------------------------
    # Lezen
    # ------------------------------------------------------------------
    async def read(self) -> AdapterSnapshot:
        now = datetime.now(UTC)
        online = (
            self._last_ok is not None
            and (now - self._last_ok).total_seconds() <= self.stale_after_s
        )
        warnings: list[str] = list(self._last_warnings)
        if self._last_ok is None:
            warnings.append("nog geen Deye-meting")
        elif not online:
            warnings.append("Deye-meting is verouderd")
        if self._identity is None:
            offline_states = [
                AssetState(
                    asset_id=asset.id,
                    kind=asset.kind,
                    ts=now,
                    online=False,
                    health=DeviceHealth.OFFLINE,
                    detail="Deye-identiteit nog niet gelezen",
                )
                for asset in self.assets
            ]
            return self._snapshot(offline_states, None, warnings)
        if not online:
            offline_states = [
                AssetState(
                    asset_id=asset.id,
                    kind=asset.kind,
                    ts=now,
                    online=False,
                    health=DeviceHealth.OFFLINE,
                    detail=f"Deye {self._profile.id if self._profile else 'onbekend'}",
                    extra={"profile": self._profile.id if self._profile else ""},
                )
                for asset in self.assets
            ]
            return self._snapshot(offline_states, None, warnings)

        values = self._values
        states: list[AssetState] = []
        pv_total = sum(values.get(key, 0.0) for key in ("pv1_power", "pv2_power", "pv3_power", "pv4_power"))
        for index, asset in enumerate(self.pv_assets):
            states.append(
                self._state(
                    asset,
                    power_w=pv_total if index == 0 else 0.0,
                    phases=self._identity.phases,
                    detail=f"Deye {self._profile.id if self._profile else ''}",
                    extra={
                        "values": values,
                        "profile": self._profile.id if self._profile else "",
                        "read_only": not self.control_enabled,
                    },
                )
            )

        battery_power = values.get("battery_power")
        battery2_power = values.get("battery2_power")
        battery2_soc = values.get("battery2_soc")
        battery2_voltage = values.get("battery2_voltage")
        # Register 24 kan "2 inputs" melden terwijl er maar één accu hangt.
        # battery2_soc/voltage zijn dan 0; niet middelen, anders wordt de
        # dashboard-SOC kunstmatig gehalveerd.
        has_battery2 = bool((battery2_voltage or 0.0) > 1.0 or (battery2_soc or 0.0) > 0.0)
        total_battery_power = (battery_power or 0.0) + (
            (battery2_power or 0.0) if has_battery2 else 0.0
        )
        socs = [value for value in (values.get("battery_soc"), battery2_soc if has_battery2 else None) if value is not None]
        soc = sum(socs) / len(socs) if socs else None
        battery_temperature = values.get("battery_temperature")
        battery_extra = {
            "values": values,
            "profile": self._profile.id if self._profile else "",
            "read_only": not self.control_enabled,
            "battery_voltage_v": values.get("battery_voltage"),
            "battery_current_a": values.get("battery_current"),
            "control_state": self._controller.state.value if self._controller else ControlState.DISABLED.value,
        }
        for index, asset in enumerate(self.battery_assets):
            states.append(
                self._state(
                    asset,
                    power_w=total_battery_power if index == 0 else 0.0,
                    soc_pct=soc,
                    temperature_c=battery_temperature,
                    current_a=values.get("battery_current"),
                    phases=1,
                    detail=f"Deye {self._profile.id if self._profile else ''}",
                    extra=battery_extra,
                )
            )

        meter = self._grid_meter(now) if self.ct_as_grid_meter else None
        if meter is not None:
            for asset in self.grid_assets:
                states.append(
                    AssetState(
                        asset_id=asset.id,
                        kind=AssetKind.GRID_METER,
                        ts=now,
                        online=True,
                        power_w=meter.net_power_w,
                        current_a=meter.max_current_a,
                        phases=meter.phases,
                        health=DeviceHealth.ONLINE,
                        detail=f"Deye CT {self._profile.id if self._profile else ''}",
                        extra={"values": values, "profile": self._profile.id if self._profile else ""},
                    )
                )
        return self._snapshot(states, meter, warnings)

    def _grid_meter(self, now: datetime) -> MeterReading | None:
        total = self._values.get("grid_power")
        phase_powers = [self._values.get(f"grid_l{index}_power") for index in (1, 2, 3)]
        if total is None and any(value is not None for value in phase_powers):
            total = sum(value or 0.0 for value in phase_powers)
        if total is None:
            return None
        voltages = [
            self._values.get(f"grid_l{index}_voltage") or 230.0 for index in (1, 2, 3)
        ]
        currents = []
        for power, voltage in zip(phase_powers, voltages, strict=True):
            if power is not None:
                currents.append(abs(power) / max(voltage, 1.0))
            else:
                currents.append(abs(total) / 3.0 / max(voltage, 1.0))
        return MeterReading(
            ts=now,
            power_import_w=max(0.0, total),
            power_export_w=max(0.0, -total),
            current_l1_a=currents[0],
            current_l2_a=currents[1],
            current_l3_a=currents[2],
            voltage_l1_v=voltages[0],
            voltage_l2_v=voltages[1],
            voltage_l3_v=voltages[2],
            phases=3,
            source="deye_ct",
            extra={
                "profile": self._profile.id if self._profile else "",
                "values": dict(self._values),
            },
        )

    # ------------------------------------------------------------------
    # Schrijven
    # ------------------------------------------------------------------
    async def apply(self, command: ControlCommand) -> CommandResult:
        try:
            if not self.control_enabled:
                return self._result(
                    command,
                    ok=False,
                    applied=False,
                    message="Deye staat read-only; zet control_enabled aan voor batterijsturing",
                )
            if command.action is not CommandAction.SET_POWER:
                return self._failure(command, f"Deye ondersteunt {command.action.value!r} niet")
            asset = self.asset(command.asset_id)
            if asset is None or asset.kind is not AssetKind.BATTERY:
                return self._failure(command, f"SET_POWER vereist een Deye-batterij, kreeg {command.asset_id!r}")
            if self._controller is None or not self._controller.available:
                reason = (
                    self._controller.status().get("last_error", "")
                    if self._controller is not None
                    else "controller is niet gereed"
                )
                return self._failure(command, f"Deye-besturing niet gereed: {reason}")
            if self._last_ok is None:
                return self._failure(command, "Deye heeft nog geen telemetrie gelezen")
            if command.mode == "self_consumption":
                outcome = await self._controller.release()
                return self._result(
                    command,
                    ok=outcome.ok,
                    applied=outcome.applied,
                    message=outcome.message or "Remote Mode uit; lokale regeling hervat",
                )
            value = command.value
            if value is None:
                value = command.payload.get("power_w")
            if value is None:
                return self._failure(command, "SET_POWER zonder vermogen")
            outcome = await self._controller.set_power(
                float(value),
                valid_until=command.valid_until,
                source=command.source,
                reason=command.reason,
                allow_grid_charge=bool(command.payload.get("allow_grid_charge", False)),
            )
            return self._result(
                command,
                ok=outcome.ok,
                applied=outcome.applied,
                message=outcome.message,
            )
        except Exception as exc:  # pragma: no cover - defensieve grens
            return self._failure(command, f"Deye kon commando niet uitvoeren: {exc}")

    def control_status(self) -> dict[str, Any]:
        if self._controller is not None:
            status = self._controller.status()
            status["control_enabled"] = self.control_enabled
            return status
        return {
            "enabled": self.control_enabled,
            "ready": False,
            "state": "disabled" if not self.control_enabled else "not_started",
            "reason": self._control_reason(),
            "remote_active": False,
        }

    def capabilities(self, asset_id: str) -> set[Capability]:
        caps = super().capabilities(asset_id)
        asset = self.asset(asset_id)
        if asset is not None and asset.kind is AssetKind.BATTERY:
            if self._controller is not None and self._controller.available:
                caps.add(Capability.SET_POWER)
            else:
                caps.discard(Capability.SET_POWER)
        return caps

    async def set_allow_remote(self) -> dict[str, Any]:
        """Zet Allow_Remote (228, bits 14-15) op 11 en lees terug."""
        if self.safe_mode:
            raise ValueError("Veilige modus: schrijfacties zijn geblokkeerd")
        if self._identity is None:
            raise ValueError("Deye-identiteit is nog niet gelezen")
        async with self._io_lock:
            try:
                current = await self._transport.read_holding(228, 1)
            except Exception as exc:
                return {
                    "ok": False,
                    "message": f"Allow_Remote (228) is niet leesbaar: {exc}",
                }
            old = int(current[0])
            enabled = ((old >> 14) & 0x3) == 0x3
            new = old if enabled else (old & 0x3FFF) | 0xC000
            try:
                if not enabled:
                    await self._transport.write_register(228, new)
                readback = int((await self._transport.read_holding(228, 1))[0])
            except Exception as exc:
                return {
                    "ok": False,
                    "old": old,
                    "new": new,
                    "message": f"Allow_Remote schrijven/readback mislukt: {exc}",
                }
        if ((readback >> 14) & 0x3) != 0x3:
            return {
                "ok": False,
                "old": old,
                "new": new,
                "readback": readback,
                "message": "Allow_Remote readback is niet 11",
            }
        self._identity = replace(self._identity, allow_remote=True)
        self._last_identity_at = None
        return {
            "ok": True,
            "register": 228,
            "old": old,
            "new": new,
            "readback": readback,
            "message": "Allow_Remote staat aan" if not enabled else "Allow_Remote stond al aan",
        }

    @staticmethod
    def _average(samples: list[dict[str, float]], key: str) -> float | None:
        values = [float(sample[key]) for sample in samples if sample.get(key) is not None]
        return sum(values) / len(values) if values else None

    async def _measure_window(
        self,
        duration_s: float,
        interval_s: float = 2.0,
    ) -> list[dict[str, float]]:
        """Meet een venster en geef alle samples terug voor middeling."""
        samples: list[dict[str, float]] = []
        end = time.monotonic() + duration_s
        while True:
            values = await self._read_values_once()
            if values:
                self._values = values
                samples.append(values)
            remaining = end - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(min(interval_s, remaining))
        return samples

    async def run_control_test(
        self,
        power_w: float = 300.0,
        duration_s: float = 8.0,
        settle_s: float = 2.0,
    ) -> dict[str, Any]:
        """Korte hold/laad/ontlaadtest met automatische release.

        De test gebruikt een tijdelijke controller en is alleen bedoeld voor
        inbedrijfstelling. Productiebesturing moet uit staan.
        """
        if self.control_enabled:
            raise ValueError("Zet batterijbesturing uit voordat je de Deye-test start")
        if self._identity is None or self._profile is None:
            raise ValueError("Deye-identiteit of profiel is nog niet geladen")
        if self._profile.control is None:
            raise ValueError("Dit Deye-profiel ondersteunt geen Remote Mode")
        if self._last_ok is None:
            raise ValueError("Deye heeft nog geen telemetrie gelezen")
        async with self._test_lock:
            identity = self._identity
            if identity.control_ready is not True:
                raise ValueError(
                    "Remote Mode niet gereed: netrelais open/onbekend of Allow_Remote ontbreekt"
                )
            fresh = await self._read_values_once()
            if fresh:
                self._values = fresh
            soc = self._values.get("battery_soc")
            if soc is None or not 10.0 <= float(soc) <= 95.0:
                raise ValueError(f"Batterij-SOC {soc} buiten 10-95%; test geweigerd")
            power = max(50.0, min(float(power_w), 3000.0))
            duration = max(2.0, min(float(duration_s), 60.0))
            settle = max(0.0, min(float(settle_s), 30.0))
            controller = DeyeRemoteController(
                transport=self._transport,
                lock=self._io_lock,
                identity=identity,
                profile=self._profile,
                options=self.options,
                values=lambda: self._values,
                control_enabled=True,
            )
            await controller.start()
            result: dict[str, Any] = {
                "ok": False,
                "power_w": power,
                "duration_s": duration,
                "soc_pct": float(soc),
                "charge": None,
                "discharge": None,
                "message": "",
            }
            try:
                await controller.set_power(0, reason="Deye-test hold")
                await asyncio.sleep(settle)
                charge = await controller.set_power(
                    power, reason="Deye-test laden", respect_charge_limiter=False
                )
                await asyncio.sleep(settle)
                charge_samples = await self._measure_window(duration)
                charge_measured = self._average(charge_samples, "battery_power") or 0.0
                charge_min = min(
                    (float(s["battery_power"]) for s in charge_samples if s.get("battery_power") is not None),
                    default=charge_measured,
                )
                charge_max = max(
                    (float(s["battery_power"]) for s in charge_samples if s.get("battery_power") is not None),
                    default=charge_measured,
                )
                await controller.set_power(0, reason="Deye-test hold")
                await asyncio.sleep(settle)
                discharge = await controller.set_power(-power, reason="Deye-test ontladen")
                await asyncio.sleep(settle)
                discharge_samples = await self._measure_window(duration)
                discharge_measured = self._average(discharge_samples, "battery_power") or 0.0
                discharge_min = min(
                    (float(s["battery_power"]) for s in discharge_samples if s.get("battery_power") is not None),
                    default=discharge_measured,
                )
                discharge_max = max(
                    (float(s["battery_power"]) for s in discharge_samples if s.get("battery_power") is not None),
                    default=discharge_measured,
                )
                await controller.set_power(0, reason="Deye-test hold")
                charge_ok = bool(charge.ok and charge_measured > 50.0)
                discharge_ok = bool(discharge.ok and discharge_measured < -50.0)
                pv_power = sum(
                    self._average(charge_samples, key) or 0.0
                    for key in ("pv1_power", "pv2_power", "pv3_power", "pv4_power")
                )
                grid_charge = self._values.get("grid_charge_enable")
                grid_charge_current = self._values.get("grid_charge_current")
                if charge_ok and discharge_ok:
                    message = "Remote Mode werkt: laden en ontladen gevolgd"
                elif (
                    not charge_ok
                    and pv_power < power
                    and (grid_charge or 0) == 0
                ):
                    message = (
                        "Remote Mode werkt voor ontladen; laadtest niet uitvoerbaar: "
                        "geen PV-overschot en netladen staat uit (130=0)."
                    )
                elif (
                    not charge_ok
                    and pv_power < power
                    and (grid_charge_current or 0) == 0
                ):
                    message = (
                        "Laadtest niet uitvoerbaar: geen PV-overschot en "
                        "netlaadstroom (128) is 0."
                    )
                else:
                    message = "Remote Mode volgde het setpoint niet volledig"
                result.update(
                    {
                        "ok": charge_ok and discharge_ok,
                        "charge": {
                            "ok": charge_ok,
                            "applied_w": charge.applied_w,
                            "measured_w": charge_measured,
                            "measured_min_w": charge_min,
                            "measured_max_w": charge_max,
                            "sample_count": len(charge_samples),
                        },
                        "discharge": {
                            "ok": discharge_ok,
                            "applied_w": discharge.applied_w,
                            "measured_w": discharge_measured,
                            "measured_min_w": discharge_min,
                            "measured_max_w": discharge_max,
                            "sample_count": len(discharge_samples),
                        },
                        "grid_power_w": self._values.get("grid_power"),
                        "pv_power_w": pv_power,
                        "grid_charge_enable": grid_charge,
                        "grid_charge_current": grid_charge_current,
                        "max_charge_current": self._values.get("max_charge_current"),
                        "charge_current_limit": self._values.get("charge_current_limit"),
                        "message": message,
                    }
                )
                return result
            finally:
                with contextlib.suppress(Exception):
                    await controller.release()
                with contextlib.suppress(Exception):
                    await controller.stop(release=False)

    async def _read_values_once(self) -> dict[str, float]:
        """Lees de profielpunten direct, zonder op de poll-lus te wachten."""
        if not self._points or not self._blocks:
            return {}
        raw: dict[int, int] = {}
        async with self._io_lock:
            for block in self._blocks:
                values = await self._transport.read_holding(block.start, block.count)
                for offset, value in enumerate(values):
                    raw[block.start + offset] = int(value)
            if self._profile is not None and not self._profile.high_words_required:
                for high_address in high_addresses(self._points):
                    with contextlib.suppress(Exception):
                        high = await self._transport.read_holding(high_address, 1)
                        raw[high_address] = int(high[0])
            for address in (228, 552):
                with contextlib.suppress(Exception):
                    register_values = await self._transport.read_holding(address, 1)
                    raw[address] = int(register_values[0])
        decoded = decode_points(self._points, raw)
        if 228 in raw:
            decoded["allow_remote"] = float(raw[228])
        if 552 in raw:
            decoded["grid_relay"] = float(raw[552])
        return decoded

    async def run_high_charge_test(
        self,
        power_w: float = 12000.0,
        duration_s: float = 30.0,
        settle_s: float = 2.0,
    ) -> dict[str, Any]:
        """Laat de omvormer kort met hoog vermogen laden, ook in Remote Mode."""
        if self._identity is None or self._profile is None:
            raise ValueError("Deye-identiteit of profiel is nog niet geladen")
        if self._profile.control is None:
            raise ValueError("Dit Deye-profiel ondersteunt geen Remote Mode")
        if self._last_ok is None:
            raise ValueError("Deye heeft nog geen telemetrie gelezen")
        async with self._test_lock:
            identity = self._identity
            if identity.control_ready is not True:
                raise ValueError("Remote Mode niet gereed: netrelais open/onbekend")
            fresh = await self._read_values_once()
            if fresh:
                self._values = fresh
            soc = self._values.get("battery_soc")
            if soc is None or not 10.0 <= float(soc) <= 95.0:
                raise ValueError(f"Batterij-SOC {soc} buiten 10-95%; test geweigerd")
            power = max(50.0, min(float(power_w), 12000.0))
            duration = max(2.0, min(float(duration_s), 300.0))
            settle = max(0.0, min(float(settle_s), 10.0))
            controller = self._controller
            temporary = controller is None or not controller.available
            if temporary and self.control_enabled:
                raise ValueError("Remote Mode is ingeschakeld maar de controller is niet beschikbaar")
            if temporary:
                controller = DeyeRemoteController(
                    transport=self._transport,
                    lock=self._io_lock,
                    identity=identity,
                    profile=self._profile,
                    options=self.options,
                    values=lambda: self._values,
                    control_enabled=True,
                )
                await controller.start()
            if controller is None:
                raise ValueError("Deye-controller kon niet worden gestart")
            result: dict[str, Any] = {
                "ok": False,
                "requested_w": power,
                "duration_s": duration,
                "soc_pct": float(soc),
                "applied_w": 0.0,
                "message": "",
            }
            try:
                await controller.set_power(0, reason="Deye 12 kW-test hold")
                await asyncio.sleep(settle)
                outcome = await controller.set_power(
                    power,
                    reason="Deye 12 kW-test laden",
                    respect_charge_limiter=False,
                )
                result["applied_w"] = round(float(outcome.applied_w or 0.0), 1)
                result["message"] = outcome.message
                await asyncio.sleep(duration)
                fresh = await self._read_values_once()
                if fresh:
                    self._values = fresh
                result["measured_w"] = round(float(self._values.get("battery_power", 0.0) or 0.0), 1)
                result["ok"] = bool(outcome.ok)
            finally:
                with contextlib.suppress(Exception):
                    await controller.set_power(0, reason="Deye 12 kW-test stop")
                if temporary and controller is not None:
                    with contextlib.suppress(Exception):
                        await controller.stop(release=True)
            return result

    async def run_control_step(
        self,
        action: str,
        power_w: float = 300.0,
        duration_s: float = 8.0,
        settle_s: float = 2.0,
    ) -> dict[str, Any]:
        """Losse hold-, laad- of ontlaadtest met automatische release."""
        if action not in {"hold", "charge", "discharge"}:
            raise ValueError(f"Onbekende Deye-testactie {action!r}")
        if self.control_enabled:
            raise ValueError("Zet batterijbesturing uit voordat je de Deye-test start")
        if self._identity is None or self._profile is None:
            raise ValueError("Deye-identiteit of profiel is nog niet geladen")
        if self._profile.control is None:
            raise ValueError("Dit Deye-profiel ondersteunt geen Remote Mode")
        if self._last_ok is None:
            raise ValueError("Deye heeft nog geen telemetrie gelezen")
        async with self._test_lock:
            identity = self._identity
            if identity.control_ready is not True:
                raise ValueError("Remote Mode niet gereed: netrelais open/onbekend")
            fresh = await self._read_values_once()
            if fresh:
                self._values = fresh
            soc = self._values.get("battery_soc")
            if soc is None or not 10.0 <= float(soc) <= 95.0:
                raise ValueError(f"Batterij-SOC {soc} buiten 10-95%; test geweigerd")
            power = max(50.0, min(float(power_w), 3000.0))
            duration = max(2.0, min(float(duration_s), 60.0))
            settle = max(0.0, min(float(settle_s), 30.0))
            target = power if action == "charge" else -power if action == "discharge" else 0.0
            controller = DeyeRemoteController(
                transport=self._transport,
                lock=self._io_lock,
                identity=identity,
                profile=self._profile,
                options=self.options,
                values=lambda: self._values,
                control_enabled=True,
            )
            await controller.start()
            try:
                await controller.set_power(0, reason=f"Deye-test {action} hold")
                await asyncio.sleep(settle)
                outcome = await controller.set_power(
                    target,
                    reason=f"Deye-test {action}",
                    respect_charge_limiter=False,
                )
                await asyncio.sleep(settle)
                samples = await self._measure_window(duration)
                measured = self._average(samples, "battery_power") or 0.0
                measured_min = min(
                    (float(s["battery_power"]) for s in samples if s.get("battery_power") is not None),
                    default=measured,
                )
                measured_max = max(
                    (float(s["battery_power"]) for s in samples if s.get("battery_power") is not None),
                    default=measured,
                )
                grid_avg = self._average(samples, "grid_power")
                pv_power = sum(
                    self._average(samples, key) or 0.0
                    for key in ("pv1_power", "pv2_power", "pv3_power", "pv4_power")
                )
                await controller.set_power(0, reason=f"Deye-test {action} hold")
                grid_charge = self._values.get("grid_charge_enable")
                grid_charge_current = self._values.get("grid_charge_current")
                if action == "charge":
                    ok = bool(outcome.ok and measured > 50.0)
                    message = "Laadtest geslaagd" if ok else "Batterij laadde niet met het setpoint"
                    if not ok and pv_power < power and (grid_charge or 0) == 0:
                        message = (
                            "Laadtest niet uitvoerbaar: geen PV-overschot en "
                            "netladen staat uit (130=0)."
                        )
                    elif not ok and pv_power < power and (grid_charge_current or 0) == 0:
                        message = (
                            "Laadtest niet uitvoerbaar: geen PV-overschot en "
                            "netlaadstroom (128) is 0."
                        )
                elif action == "discharge":
                    ok = bool(outcome.ok and measured < -50.0)
                    message = "Ontlaadtest geslaagd" if ok else "Batterij ontlaadde niet met het setpoint"
                else:
                    ok = abs(measured) < 150.0
                    message = "Hold-test geslaagd" if ok else "Batterij bleef niet op 0 W"
                return {
                    "ok": ok,
                    "action": action,
                    "power_w": power,
                    "settle_s": settle,
                    "duration_s": duration,
                    "sample_count": len(samples),
                    "applied_w": outcome.applied_w,
                    "measured_w": measured,
                    "measured_min_w": measured_min,
                    "measured_max_w": measured_max,
                    "soc_pct": self._average(samples, "battery_soc") or float(soc),
                    "grid_power_w": grid_avg,
                    "pv_power_w": pv_power,
                    "grid_charge_enable": grid_charge,
                    "grid_charge_current": grid_charge_current,
                    "max_charge_current": self._values.get("max_charge_current"),
                    "charge_current_limit": self._values.get("charge_current_limit"),
                    "message": message,
                }
            finally:
                with contextlib.suppress(Exception):
                    await controller.release()
                with contextlib.suppress(Exception):
                    await controller.stop(release=False)

    async def run_watchdog_test(
        self,
        watchdog_s: float = 15.0,
        wait_s: float = 10.0,
    ) -> dict[str, Any]:
        """Activeer Remote Mode, stop de heartbeat en controleer 1100=0."""
        if self.control_enabled:
            raise ValueError("Zet batterijbesturing uit voordat je de watchdogtest start")
        if self._identity is None or self._profile is None or self._profile.control is None:
            raise ValueError("Deye-profiel/Remote Mode is niet geladen")
        if self._identity.grid_relay_closed is not True:
            raise ValueError("Netrelais open/onbekend; watchdogtest geweigerd")
        watchdog = int(max(10.0, min(float(watchdog_s), 60.0)))
        wait = max(5.0, min(float(wait_s), 30.0))
        async with self._test_lock:
            controller = DeyeRemoteController(
                transport=self._transport,
                lock=self._io_lock,
                identity=self._identity,
                profile=self._profile,
                options=self.options,
                values=lambda: self._values,
                control_enabled=True,
            )
            controller.watchdog_s = watchdog
            controller.heartbeat_s = max(5, watchdog // 3)
            await controller.start()
            try:
                await controller.set_power(0, reason="watchdogtest arm")
                await controller.stop(release=False)
                await asyncio.sleep(watchdog + wait)
                value = int((await self._transport.read_holding(1100, 1))[0])
                ok = value == 0
                if not ok:
                    with contextlib.suppress(Exception):
                        await controller.release()
                return {
                    "ok": ok,
                    "action": "watchdog",
                    "watchdog_s": watchdog,
                    "waited_s": round(watchdog + wait, 1),
                    "register_1100": value,
                    "message": (
                        "Watchdog werkt: Remote Mode is automatisch uitgevallen"
                        if ok
                        else "Watchdog werkte niet: 1100 bleef actief"
                    ),
                }
            finally:
                with contextlib.suppress(Exception):
                    await controller.release()
                with contextlib.suppress(Exception):
                    await controller.stop(release=False)

    async def run_ramp_test(
        self,
        action: str,
        max_power_w: float = 600.0,
        duration_s: float = 10.0,
        settle_s: float = 5.0,
        steps: int = 3,
    ) -> dict[str, Any]:
        """Trapstest: oplopende laad- of ontlaadstappen met hold ertussen."""
        if action not in {"charge", "discharge"}:
            raise ValueError(f"Onbekende trapactie {action!r}")
        if self.control_enabled:
            raise ValueError("Zet batterijbesturing uit voordat je de trapstest start")
        if self._identity is None or self._profile is None or self._profile.control is None:
            raise ValueError("Deye-profiel/Remote Mode is niet geladen")
        if self._identity.grid_relay_closed is not True:
            raise ValueError("Netrelais open/onbekend; trapstest geweigerd")
        power = max(50.0, min(float(max_power_w), 3000.0))
        # Houd de totale trapstest binnen de HA-proxytijd: 3 stappen x
        # (5 s settle + 10 s meten) ≈ 45 s.
        duration = max(2.0, min(float(duration_s), 10.0))
        settle = max(0.0, min(float(settle_s), 5.0))
        count = max(1, min(int(steps), 3))
        async with self._test_lock:
            fresh = await self._read_values_once()
            if fresh:
                self._values = fresh
            soc = self._values.get("battery_soc")
            if soc is None or not 10.0 <= float(soc) <= 95.0:
                raise ValueError(f"Batterij-SOC {soc} buiten 10-95%; test geweigerd")
            controller = DeyeRemoteController(
                transport=self._transport,
                lock=self._io_lock,
                identity=self._identity,
                profile=self._profile,
                options=self.options,
                values=lambda: self._values,
                control_enabled=True,
            )
            await controller.start()
            step_results: list[dict[str, Any]] = []
            try:
                await controller.set_power(0, reason="trapstest hold")
                await asyncio.sleep(settle)
                last_samples: list[dict[str, float]] = []
                for index in range(1, count + 1):
                    target = power * index / count
                    if action == "discharge":
                        target = -target
                    outcome = await controller.set_power(
                        target,
                        reason=f"trapstest {index}/{count}",
                        respect_charge_limiter=False,
                    )
                    await asyncio.sleep(settle)
                    last_samples = await self._measure_window(duration)
                    measured = self._average(last_samples, "battery_power") or 0.0
                    measured_min = min(
                        (float(s["battery_power"]) for s in last_samples if s.get("battery_power") is not None),
                        default=measured,
                    )
                    measured_max = max(
                        (float(s["battery_power"]) for s in last_samples if s.get("battery_power") is not None),
                        default=measured,
                    )
                    step_ok = bool(
                        outcome.ok
                        and (measured > 50.0 if action == "charge" else measured < -50.0)
                    )
                    step_results.append(
                        {
                            "step": index,
                            "target_w": round(target, 1),
                            "applied_w": outcome.applied_w,
                            "measured_w": measured,
                            "measured_min_w": measured_min,
                            "measured_max_w": measured_max,
                            "sample_count": len(last_samples),
                            "ok": step_ok,
                        }
                    )
                    await controller.set_power(0, reason="trapstest hold")
                    await asyncio.sleep(settle)
                pv_power = sum(
                    self._average(last_samples, key) or 0.0
                    for key in ("pv1_power", "pv2_power", "pv3_power", "pv4_power")
                )
                ok = all(step["ok"] for step in step_results)
                return {
                    "ok": ok,
                    "action": f"ramp_{action}",
                    "power_w": power,
                    "settle_s": settle,
                    "duration_s": duration,
                    "steps": step_results,
                    "soc_pct": self._average(last_samples, "battery_soc") or float(soc),
                    "grid_power_w": self._average(last_samples, "grid_power"),
                    "pv_power_w": pv_power,
                    "grid_charge_enable": self._values.get("grid_charge_enable"),
                    "grid_charge_current": self._values.get("grid_charge_current"),
                    "message": "Trapstest geslaagd" if ok else "Niet alle trapstappen volgden",
                }
            finally:
                with contextlib.suppress(Exception):
                    await controller.release()
                with contextlib.suppress(Exception):
                    await controller.stop(release=False)

    async def read_register_block(self, address: int, count: int) -> list[int]:
        if not 0 <= address <= 65535 or not 1 <= count <= 125:
            raise ValueError("ongeldig registerbereik")
        async with self._io_lock:
            return await self._transport.read_holding(address, count)

    # ------------------------------------------------------------------
    # Diagnostiek
    # ------------------------------------------------------------------
    def _control_reason(self) -> str:
        if not self.control_enabled:
            return "control_enabled staat uit (read-only)"
        if self._identity is None:
            return "identiteit nog niet gelezen"
        if self._identity.allow_remote is False:
            return "Allow_Remote staat op 10; Remote Mode wordt geprobeerd"
        if self._identity.allow_remote is None:
            return "Allow_Remote (228) is niet leesbaar; Remote Mode wordt geprobeerd"
        if self._identity.grid_relay_closed is not True:
            return "netrelais open of onbekend (off-grid)"
        if self._profile is None:
            return "geen ondersteund profiel"
        if self._profile.control is None:
            return "profiel ondersteunt geen Remote Mode"
        return "controller wordt gestart"

    def diagnostics(self) -> dict[str, Any]:
        data = super().diagnostics()
        controller = self._controller
        data.update(
            {
                "plugin": "deye",
                "profile": self._profile.id if self._profile else "",
                "model": self._identity.model_label if self._identity else "",
                "transport": self.transport_name,
                "host": self.host,
                "port": self.port,
                "last_read_at": self._last_ok.isoformat() if self._last_ok else None,
                "startup_notice": self._startup_notice,
                "work_mode": {
                    "energy_management": self._work_mode_raw.get(141),
                    "limit_control": self._work_mode_raw.get(142),
                    "solar_sell": self._work_mode_raw.get(145),
                    "tou": self._work_mode_raw.get(146),
                    "limit_control_label": {
                        0: "sell",
                        1: "zero export to load",
                        2: "zero export to CT",
                    }.get(self._work_mode_raw.get(142, -1), "onbekend"),
                },
                "read_only": not self.control_enabled,
                "stale_remote_checked": self._stale_remote_checked,
                "byte_swap": self._byte_swap,
                "identity": self._identity.as_dict() if self._identity else None,
                "control": (
                    controller.status()
                    if controller
                    else {
                        "enabled": self.control_enabled,
                        "ready": False,
                        "reason": self._control_reason(),
                    }
                ),
                "decoded": dict(self._values),
                "blocks": [{"start": block.start, "count": block.count} for block in self._blocks],
                "points": [
                    {
                        "key": point.key,
                        "address": point.address,
                        "high_address": point.high_address,
                        "count": point.count,
                        "data_type": point.data_type,
                        "scale": point.scale,
                        "sign": point.sign,
                        "unit": point.unit,
                        "role": point.role,
                        "value": self._values.get(point.key),
                        "raw": [
                            self._raw.get(point.address + offset)
                            for offset in range(point.count)
                        ],
                        "high_raw": (
                            self._raw.get(point.high_address)
                            if point.high_address is not None
                            else None
                        ),
                    }
                    for point in self._points
                ],
            }
        )
        return data
