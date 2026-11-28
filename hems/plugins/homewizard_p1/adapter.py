"""HomeWizard P1-adapter: pollt API v2 en levert een canonieke MeterReading."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter, AdapterSnapshot
from ...core.domain import (
    AssetKind,
    AssetState,
    CommandResult,
    ControlCommand,
    DeviceHealth,
    MeterReading,
)
from ...core.timeutil import DEFAULT_TZ, UTC
from .client import HomeWizardAuthError, HomeWizardClient, HomeWizardError
from .models import HomeWizardMeasurement, normalize_v1_measurement, parse_measurement

logger = logging.getLogger(__name__)


class HomeWizardP1Adapter(Adapter):
    """Lees-only adapter voor de Wi-Fi P1-meter (HomeWizard API v2)."""

    type = "homewizard_p1"
    meter_priority = 10

    def __init__(self, adapter_config: Any, assets: list[Any], tz: ZoneInfo = DEFAULT_TZ) -> None:
        super().__init__(adapter_config.id, adapter_config, assets, tz)
        opts = self.options
        self.host = str(opts.get("host", "")).strip()
        self.port = self._option_int(opts, "port", 443)
        self.token = str(opts.get("token", "")).strip()
        self.serial = str(opts.get("serial", "")).strip()
        self.product_type = "p1dongle"
        self.tls_hostname = str(opts.get("tls_hostname", "")).strip()
        if self.serial:
            expected = f"appliance/p1dongle/{self.serial.lower()}"
            if not self.tls_hostname.startswith("appliance/p1dongle/"):
                self.tls_hostname = expected
        self.poll_interval_s = max(0.5, self._option_float(opts, "poll_interval_s", 1.0))
        self.timeout_s = max(0.5, self._option_float(opts, "timeout_s", 2.5))
        self.stale_after_s = max(2.0, self._option_float(opts, "stale_after_s", 5.0))
        self.verify_tls = self._option_bool(opts, "verify_tls", True)
        self.api_version = str(opts.get("api_version", "2")).strip() or "2"
        self._client = HomeWizardClient(
            self.host,
            self.port,
            self.token,
            self.serial,
            self.product_type,
            self.timeout_s,
            self.verify_tls,
            self.tls_hostname,
            self.api_version,
        )
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._measurement: HomeWizardMeasurement | None = None
        self._last_ok: datetime | None = None
        self._last_error = ""
        self._last_raw: dict[str, Any] = {}
        self._consecutive_errors = 0
        self._device_info: dict[str, Any] = {}

        grid = self.first_asset_of_kind(AssetKind.GRID_METER)
        self.grid_asset = grid
        self.phases = int(grid.limits.phases) if grid and grid.limits.phases else 3

    # -- levenscyclus ---------------------------------------------------------

    async def start(self) -> None:
        if not self.host:
            self._set_health(DeviceHealth.OFFLINE, "HomeWizard host ontbreekt")
            self._warning("HomeWizard: host ontbreekt")
            return
        if self.api_version != "1" and not self.token:
            self._set_health(DeviceHealth.OFFLINE, "HomeWizard-token ontbreekt; koppel het apparaat eerst")
            self._warning("HomeWizard: token ontbreekt")
            return
        if self._task is not None and not self._task.done():
            return
        await self._client.start()
        self._stop.clear()
        self._task = asyncio.create_task(self._poll_loop(), name=f"homewizard-{self.adapter_id}")
        self._set_health(DeviceHealth.UNKNOWN, "wacht op eerste meting")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        await self._client.close()
        self._set_health(DeviceHealth.OFFLINE, "gestopt")

    async def _poll_loop(self) -> None:
        while not self._stop.is_set():
            started = asyncio.get_running_loop().time()
            try:
                payload = await self._client.measurement()
                self._last_raw = dict(payload)
                if self.api_version == "1":
                    payload = normalize_v1_measurement(payload)
                measurement = parse_measurement(payload)
                if measurement.unique_id and not self.serial:
                    # Handmatige configuratie zonder mDNS-serial: na de eerste
                    # meting hebben we alsnog de meteridentiteit.
                    self.serial = measurement.unique_id
                self._measurement = measurement
                self._last_ok = datetime.now(UTC)
                self._consecutive_errors = 0
                self._last_error = ""
                self._set_health(DeviceHealth.ONLINE, "HomeWizard P1 online")
            except HomeWizardAuthError as exc:
                self._last_error = str(exc)
                self._consecutive_errors += 1
                self._set_health(DeviceHealth.OFFLINE, str(exc))
                self._warning("HomeWizard: token geweigerd; koppel opnieuw.")
            except (HomeWizardError, ValueError) as exc:
                self._last_error = str(exc)
                self._consecutive_errors += 1
                self._set_health(DeviceHealth.OFFLINE, str(exc))
                if self._consecutive_errors == 1:
                    self._warning(f"HomeWizard: {exc}")
            elapsed = asyncio.get_running_loop().time() - started
            backoff = min(30.0, 2.0 * max(0, self._consecutive_errors - 1))
            wait = max(0.5, self.poll_interval_s - elapsed) if self._consecutive_errors == 0 else max(backoff, self.poll_interval_s)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=wait)

    # -- lezen ----------------------------------------------------------------

    async def read(self) -> AdapterSnapshot:
        now = datetime.now(UTC)
        if self._measurement is None or self._last_ok is None:
            return self._stale_snapshot("nog geen HomeWizard-meting")
        age = (now - self._last_ok).total_seconds()
        if age > self.stale_after_s:
            self._set_health(DeviceHealth.OFFLINE, f"laatste meting {age:.0f} s oud")
            return self._stale_snapshot(f"laatste meting {age:.0f} s oud")
        reading = self._meter_reading(self._measurement, now)
        state = AssetState(
            asset_id=self.grid_asset.id if self.grid_asset else self.adapter_id,
            kind=AssetKind.GRID_METER,
            ts=now,
            online=True,
            power_w=reading.net_power_w,
            energy_kwh=reading.import_energy_kwh,
            current_a=reading.max_current_a,
            phases=reading.phases,
            health=DeviceHealth.ONLINE,
            detail="HomeWizard P1",
            extra={
                "current_l1_a": reading.current_l1_a,
                "current_l2_a": reading.current_l2_a,
                "current_l3_a": reading.current_l3_a,
                "import_energy_kwh": reading.import_energy_kwh,
                "export_energy_kwh": reading.export_energy_kwh,
                "serial": self.serial,
                "device_info": self._device_info,
            },
        )
        return self._snapshot([state], reading, [])

    def _stale_snapshot(self, warning: str) -> AdapterSnapshot:
        state = AssetState(
            asset_id=self.grid_asset.id if self.grid_asset else self.adapter_id,
            kind=AssetKind.GRID_METER,
            ts=datetime.now(UTC),
            online=False,
            health=DeviceHealth.OFFLINE,
            detail=warning,
        )
        return self._snapshot([state], None, [warning])

    def _meter_reading(self, measurement: HomeWizardMeasurement, now: datetime) -> MeterReading:
        phase_powers = [
            float(value)
            for value in (measurement.power_l1_w, measurement.power_l2_w, measurement.power_l3_w)
            if value is not None
        ]
        power = float(measurement.power_w) if measurement.power_w is not None else sum(phase_powers)
        phases = int(measurement.phases() or self.phases)
        voltage = float(measurement.voltage_v or measurement.voltage_l1_v or 230.0)
        l1 = measurement.current_l1_a
        l2 = measurement.current_l2_a
        l3 = measurement.current_l3_a
        if l1 is None and measurement.power_l1_w is not None and voltage:
            l1 = abs(float(measurement.power_l1_w)) / voltage
        if l2 is None and measurement.power_l2_w is not None and voltage:
            l2 = abs(float(measurement.power_l2_w)) / voltage
        if l3 is None and measurement.power_l3_w is not None and voltage:
            l3 = abs(float(measurement.power_l3_w)) / voltage
        return MeterReading(
            ts=now,
            power_import_w=max(0.0, power),
            power_export_w=max(0.0, -power),
            current_l1_a=abs(float(l1 or 0.0)),
            current_l2_a=abs(float(l2 or 0.0)) if phases >= 2 else 0.0,
            current_l3_a=abs(float(l3 or 0.0)) if phases >= 3 else 0.0,
            voltage_l1_v=float(measurement.voltage_l1_v or voltage),
            voltage_l2_v=float(measurement.voltage_l2_v or voltage),
            voltage_l3_v=float(measurement.voltage_l3_v or voltage),
            import_energy_kwh=measurement.import_total(),
            export_energy_kwh=measurement.export_total(),
            gas_m3=measurement.gas_m3(),
            tariff_indicator=measurement.tariff,
            phases=phases,
            source="homewizard_p1",
            extra={
                "unique_id": measurement.unique_id,
                "meter_model": measurement.meter_model,
                "protocol_version": measurement.protocol_version,
                "meter_timestamp": measurement.timestamp,
                "frequency_hz": measurement.frequency_hz,
                "power_l1_w": measurement.power_l1_w,
                "power_l2_w": measurement.power_l2_w,
                "power_l3_w": measurement.power_l3_w,
                "serial": self.serial,
                "device_info": self._device_info,
            },
        )

    # -- schrijven ------------------------------------------------------------

    async def apply(self, command: ControlCommand) -> CommandResult:
        return self._result(
            command,
            ok=False,
            applied=False,
            message="HomeWizard P1 is een meetapparaat en kan niet worden aangestuurd",
        )


    def diagnostics(self) -> dict[str, Any]:
        data = super().diagnostics()
        data.update(
            {
                "plugin": "homewizard_p1",
                "api_version": self.api_version,
                "host": self.host,
                "port": self.port,
                "serial": self.serial,
                "last_read_at": self._last_ok.isoformat() if self._last_ok else None,
                "raw": self._last_raw,
                "decoded": {
                    "power_w": self._measurement.power_w if self._measurement else None,
                    "import_kwh": self._measurement.import_total() if self._measurement else None,
                    "export_kwh": self._measurement.export_total() if self._measurement else None,
                    "gas_m3": self._measurement.gas_m3() if self._measurement else None,
                },
            }
        )
        return data
