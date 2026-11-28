"""Virtueel Nederlands huis voor demo, tests en dry-run.

De simulator vervangt alle hardware tegelijk: netmeter, PV, thuisbatterij,
EV-laadpaal en warmtepomp. Hij is deterministisch (seed/constante opties), heeft
geen externe afhankelijkheden en gebruikt een virtuele klok die standaard met de
echte tijd meeloopt. Met ``options.speed`` (bijvoorbeeld 60) gaat de simulatie
versneld; met :meth:`SimulatorAdapter.advance` kan een test de klok expliciet
vooruit zetten zonder te slapen.

Belangrijkste opties (allemaal optioneel)::

    seed                 42          deterministische variatie
    speed                1.0         virtuele seconden per echte seconde
    pv_kwp               4.0         piekvermogen zonnepanelen
    cloud_cover          0.10       0..1 bewolking
    pv_curtail_w         None        maximale PV-uitvoer (W), None = vrij
    battery_kwh          10.0        batterijcapaciteit
    battery_efficiency   0.95        round-trip-/laadrendement
    initial_soc_pct      50.0        start-SoC batterij
    ev_battery_kwh       60.0        accucapaciteit van de auto
    ev_connected_hours   [17..6]     lokale uren waarop de EV verbonden is
    ev_initial_soc_pct   40.0        start-SoC van de auto
    ev_target_soc_pct    80.0        laaddoel van de auto
    household_base_w     350.0       sluipverbruik
    heat_pump_enabled    True        warmtepomp mag thermostaat volgen
    latitude/longitude   52.37/4.90  locatie voor zonne-elevatie

De vermogensbalans is ``net = huis + warmtepomp + EV + batterijladen - PV``;
een negatief netvermogen betekent teruglevering. Fasecurrenten zijn absolute
waarden (P1-meters tonen bij teruglevering soms negatieve stromen, maar de
veiligheidslaag rekent met magnitudes).
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta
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
from hems.core.timeutil import DEFAULT_TZ, UTC

from .base import Adapter, AdapterSnapshot

DEFAULT_EV_HOURS = [17, 18, 19, 20, 21, 22, 23, 0, 1, 2, 3, 4, 5, 6]


# ---------------------------------------------------------------------------
# Deterministische natuurmodellen
# ---------------------------------------------------------------------------
def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def solar_elevation_deg(ts: datetime, latitude: float, longitude: float) -> float:
    """Benaderde zonne-elevatie in graden (NOAA-formule, geen pvlib nodig).

    *ts* moet timezone-aware zijn; de berekening gebeurt in UTC. De fout is
    ruim binnen een graad — ruim voldoende voor een huishoudsimulatie.
    """
    moment = ts.astimezone(UTC)
    day = moment.timetuple().tm_yday
    hour = moment.hour + moment.minute / 60.0 + moment.second / 3600.0
    days_in_year = 366 if _is_leap(moment.year) else 365
    gamma = 2.0 * math.pi / days_in_year * (day - 1 + (hour - 12.0) / 24.0)
    declination = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma)
        + 0.000907 * math.sin(2 * gamma)
        - 0.002697 * math.cos(3 * gamma)
        + 0.00148 * math.sin(3 * gamma)
    )
    equation_of_time = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2 * gamma)
        - 0.040849 * math.sin(2 * gamma)
    )
    minutes_utc = hour * 60.0
    true_solar_time = (minutes_utc + equation_of_time + 4.0 * longitude) % 1440.0
    hour_angle = math.radians(true_solar_time / 4.0 - 180.0)
    latitude_rad = math.radians(latitude)
    cos_zenith = math.sin(latitude_rad) * math.sin(declination) + math.cos(latitude_rad) * math.cos(
        declination
    ) * math.cos(hour_angle)
    return math.degrees(math.asin(_clamp(cos_zenith, -1.0, 1.0)))


def _is_leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------
class SimulatorAdapter(Adapter):
    """Volledige huissimulatie achter dezelfde interface als echte hardware."""

    type = "simulator"

    def __init__(
        self,
        adapter_id: str,
        config: AdapterConfig,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> None:
        super().__init__(adapter_id, config, assets, tz)
        opts = self.options
        self.seed = self._option_int(opts, "seed", 42)
        self.speed = max(0.0, self._option_float(opts, "speed", 1.0))
        self.pv_kwp = max(0.0, self._option_float(opts, "pv_kwp", 4.0))
        self.cloud_cover = _clamp(self._option_float(opts, "cloud_cover", 0.1), 0.0, 1.0)
        self.latitude = self._option_float(opts, "latitude", 52.3676)
        self.longitude = self._option_float(opts, "longitude", 4.9041)
        self.household_base_w = max(0.0, self._option_float(opts, "household_base_w", 350.0))
        self.voltage_v = self._option_float(opts, "voltage_v", 230.0)

        grid = self.first_asset_of_kind(AssetKind.GRID_METER)
        self.phases = int(grid.limits.phases) if grid is not None else 3
        self.phases = max(1, self.phases)
        if grid is not None:
            self.voltage_v = grid.limits.voltage_v or self.voltage_v

        battery = self.first_asset_of_kind(AssetKind.BATTERY)
        self.battery_asset = battery
        self.battery_capacity_kwh = max(
            0.1,
            self._option_float(
                opts,
                "battery_kwh",
                battery.limits.capacity_kwh if battery and battery.limits.capacity_kwh else 10.0,
            ),
        )
        self.battery_efficiency = _clamp(
            self._option_float(
                opts,
                "battery_efficiency",
                battery.limits.efficiency if battery else 0.95,
            ),
            0.1,
            1.0,
        )
        self.battery_max_charge_w = max(
            0.0,
            self._option_float(
                opts,
                "battery_max_charge_w",
                battery.limits.max_charge_w if battery and battery.limits.max_charge_w else 5000.0,
            ),
        )
        self.battery_max_discharge_w = max(
            0.0,
            self._option_float(
                opts,
                "battery_max_discharge_w",
                battery.limits.max_discharge_w if battery and battery.limits.max_discharge_w else 5000.0,
            ),
        )
        self.battery_min_soc = battery.limits.min_soc_pct if battery else 5.0
        self.battery_max_soc = battery.limits.max_soc_pct if battery else 100.0

        ev = self.first_asset_of_kind(AssetKind.EV_CHARGER)
        self.ev_asset = ev
        self.ev_battery_kwh = max(
            1.0,
            self._option_float(
                opts,
                "ev_battery_kwh",
                ev.options.get("battery_capacity_kwh", 60.0) if ev else 60.0,
            ),
        )
        self.ev_min_current_a = ev.limits.min_current_a if ev and ev.limits.min_current_a else 6.0
        self.ev_max_current_a = ev.limits.max_current_a if ev and ev.limits.max_current_a else 16.0
        self.ev_max_power_w = ev.limits.max_power_w if ev and ev.limits.max_power_w else 11040.0
        self.ev_phases = ev.limits.phases if ev else 3
        self.ev_connected_hours = self._parse_hours(opts.get("ev_connected_hours", DEFAULT_EV_HOURS))
        self.ev_always_connected = self._option_bool(opts, "ev_always_connected", False)
        self.ev_charge_efficiency = _clamp(self._option_float(opts, "ev_charge_efficiency", 0.92), 0.1, 1.0)
        self.ev_vehicle = str(opts.get("ev_vehicle") or (ev.model if ev else "Simulator EV"))
        self.ev_tag = str(opts.get("ev_tag", "SIM-TAG"))

        hp = self.first_asset_of_kind(AssetKind.HEAT_PUMP)
        self.hp_asset = hp
        self.hp_max_power_w = hp.limits.max_power_w if hp and hp.limits.max_power_w else 3000.0
        self.hp_min_power_w = hp.limits.min_power_w if hp and hp.limits.min_power_w else 800.0
        self.hp_cop = max(1.0, self._option_float(opts, "cop", 3.3))
        self.hp_loss_w_per_k = max(0.0, self._option_float(opts, "heat_loss_w_per_k", 180.0))
        self.hp_thermal_kwh_per_k = max(1.0, self._option_float(opts, "thermal_capacity_kwh_per_k", 8.0))
        self.hp_setpoint_c = self._option_float(opts, "indoor_setpoint_c", 20.0)
        self.hp_comfort_band_c = max(0.0, self._option_float(opts, "comfort_band_c", 0.5))

        # Virtuele klok
        self._wall_start = datetime.now(UTC)
        self._monotonic_start = time.monotonic()
        self._extra_seconds = 0.0
        self._last_tick: datetime | None = None

        # Toestand
        self._battery_soc = _clamp(
            self._option_float(opts, "initial_soc_pct", 50.0), self.battery_min_soc, self.battery_max_soc
        )
        self._battery_power_w = 0.0
        self._battery_target_soc = self.battery_max_soc
        self._battery_cycles = 0.0
        self._battery_throughput_kwh = 0.0

        self._ev_soc = _clamp(self._option_float(opts, "ev_initial_soc_pct", 40.0), 0.0, 100.0)
        self._ev_target_soc = _clamp(self._option_float(opts, "ev_target_soc_pct", 80.0), 0.0, 100.0)
        self._ev_current_a = 0.0
        self._ev_phases = max(1, min(3, int(self.ev_phases)))
        self._ev_connected = False
        self._ev_charging = False
        self._ev_enabled = True
        self._ev_meter_kwh = max(0.0, self._option_float(opts, "ev_meter_start_kwh", 1000.0))
        self._ev_session_active = False
        self._ev_session_id: str | None = None
        self._ev_session_seq = 0
        self._ev_session_start_kwh = self._ev_meter_kwh
        self._ev_session_start_ts: datetime | None = None

        self._hp_enabled = self._option_bool(opts, "heat_pump_enabled", True)
        self._hp_on = False
        self._hp_power_w = 0.0
        self._indoor_temp_c = self._option_float(opts, "indoor_temp_c", 19.5)
        self._outdoor_temp_c = self._option_float(opts, "outdoor_temp_c", 8.0)
        self._sg_ready_state = 2

        self._pv_limit_w: float | None = None
        self._pv_curtail_fraction = 1.0
        self._pv_energy_kwh = 0.0

        self._import_energy_kwh = max(0.0, self._option_float(opts, "import_energy_start_kwh", 12000.0))
        self._export_energy_kwh = max(0.0, self._option_float(opts, "export_energy_start_kwh", 3000.0))
        self._gas_m3 = max(0.0, self._option_float(opts, "gas_start_m3", 1500.0))
        self._tariff_indicator = 1
        self._last_net_power_w = 0.0

    # ------------------------------------------------------------------
    # Klok en levenscyclus
    # ------------------------------------------------------------------
    def virtual_now(self) -> datetime:
        """Huidige tijd op de virtuele klok (UTC)."""
        elapsed = (time.monotonic() - self._monotonic_start) * self.speed + self._extra_seconds
        return self._wall_start + timedelta(seconds=max(0.0, elapsed))

    def advance(self, seconds: float) -> None:
        """Zet de virtuele klok *seconds* vooruit en integreer direct.

        Bedoeld voor deterministische tests; in productie loopt de klok vanzelf.
        """
        step = max(0.0, float(seconds))
        self._ensure_initialized()
        self._extra_seconds += step
        self._integrate(step)

    async def start(self) -> None:
        self._ensure_initialized()
        self._integrate(0.0)
        self._set_health(DeviceHealth.ONLINE, "simulator actief")
        self._started = True
        self.log.info("simulator %s gestart (speed=%s)", self.adapter_id, self.speed)

    async def stop(self) -> None:
        self._started = False
        self._set_health(DeviceHealth.OFFLINE, "simulator gestopt")

    def _ensure_initialized(self) -> None:
        if self._last_tick is None:
            self._last_tick = self.virtual_now()
        if self._health is DeviceHealth.UNKNOWN:
            self._set_health(DeviceHealth.ONLINE, "simulator actief")

    # ------------------------------------------------------------------
    # Natuurkundige modellen
    # ------------------------------------------------------------------
    def _pv_available_w(self, ts: datetime) -> float:
        elevation = solar_elevation_deg(ts, self.latitude, self.longitude)
        if elevation <= 0:
            return 0.0
        clear_sky = math.sin(math.radians(elevation)) ** 1.25
        cloud_factor = _clamp(1.0 - 0.75 * self.cloud_cover, 0.05, 1.0)
        return max(0.0, self.pv_kwp * 1000.0 * clear_sky * cloud_factor)

    def _pv_power_w(self, ts: datetime) -> float:
        available = self._pv_available_w(ts) * _clamp(self._pv_curtail_fraction, 0.0, 1.0)
        if self._pv_limit_w is not None:
            available = min(available, max(0.0, self._pv_limit_w))
        return max(0.0, available)

    def _household_power_w(self, ts: datetime) -> float:
        local = ts.astimezone(self.tz)
        hour = local.hour + local.minute / 60.0 + local.second / 3600.0
        morning = 90.0 * math.exp(-(((hour - 7.5) / 1.4) ** 2))
        evening = 180.0 * math.exp(-(((hour - 19.0) / 2.0) ** 2))
        midday = 40.0 * math.exp(-(((hour - 12.5) / 2.5) ** 2))
        return max(0.0, self.household_base_w + morning + evening + midday)

    def _outdoor_temperature(self, ts: datetime) -> float:
        if "outdoor_temp_c" in self.options:
            return float(self.options["outdoor_temp_c"])
        local = ts.astimezone(self.tz)
        hour = local.hour + local.minute / 60.0
        return 8.0 + 4.0 * math.sin(math.pi * (hour - 9.0) / 12.0)

    def _connected_now(self, ts: datetime) -> bool:
        if self.ev_always_connected:
            return True
        local = ts.astimezone(self.tz)
        return local.hour in self.ev_connected_hours

    # ------------------------------------------------------------------
    # Integratie
    # ------------------------------------------------------------------
    def _integrate(self, dt_s: float) -> None:
        now = self.virtual_now()
        dt = max(0.0, min(float(dt_s), 86400.0))
        hours = dt / 3600.0
        pv_w = self._pv_power_w(now)
        self._pv_energy_kwh += pv_w * hours / 1000.0

        self._update_heat_pump(now, dt)

        # Batterij: positief = laden. Bij vol/leeg wordt het setpoint 0.
        power = self._battery_power_w
        if power > 0:
            self._battery_power_w = min(power, self.battery_max_charge_w)
            stored_kwh = self._battery_power_w * hours * self.battery_efficiency / 1000.0
            self._battery_soc += stored_kwh / self.battery_capacity_kwh * 100.0
            self._battery_throughput_kwh += stored_kwh
            if self._battery_soc >= self.battery_max_soc:
                self._battery_soc = self.battery_max_soc
                self._battery_power_w = 0.0
        elif power < 0:
            self._battery_power_w = max(power, -self.battery_max_discharge_w)
            delivered_kwh = abs(self._battery_power_w) * hours / 1000.0
            drawn_kwh = delivered_kwh / self.battery_efficiency
            self._battery_soc -= drawn_kwh / self.battery_capacity_kwh * 100.0
            self._battery_throughput_kwh += drawn_kwh
            if self._battery_soc <= self.battery_min_soc:
                self._battery_soc = self.battery_min_soc
                self._battery_power_w = 0.0
        self._battery_cycles = self._battery_throughput_kwh / (2.0 * self.battery_capacity_kwh)

        self._update_ev(now, dt)

        net_w = (
            self._household_power_w(now)
            + self._hp_power_w
            + self._ev_power_w
            + self._battery_power_w
            - pv_w
        )
        self._last_net_power_w = net_w
        if net_w >= 0:
            self._import_energy_kwh += net_w * hours / 1000.0
        else:
            self._export_energy_kwh += -net_w * hours / 1000.0
        self._last_tick = now

    def _update_heat_pump(self, ts: datetime, dt_s: float) -> None:
        if self.hp_asset is None:
            self._hp_power_w = 0.0
            return
        self._outdoor_temp_c = self._outdoor_temperature(ts)
        if not self._hp_enabled or self._sg_ready_state == 1:
            self._hp_on = False
        elif self._sg_ready_state in (3, 4) or self._indoor_temp_c < self.hp_setpoint_c - self.hp_comfort_band_c:
            self._hp_on = True
        elif self._indoor_temp_c > self.hp_setpoint_c + self.hp_comfort_band_c:
            self._hp_on = False
        self._hp_power_w = self.hp_max_power_w if self._hp_on else 0.0
        if self._hp_power_w > 0:
            self._hp_power_w = max(self.hp_min_power_w, self._hp_power_w)
        heat_in_w = self._hp_power_w * self.hp_cop
        loss_w = self.hp_loss_w_per_k * max(0.0, self._indoor_temp_c - self._outdoor_temp_c)
        delta_k = (heat_in_w - loss_w) * dt_s / (self.hp_thermal_kwh_per_k * 3_600_000.0)
        self._indoor_temp_c = _clamp(self._indoor_temp_c + delta_k, 5.0, 35.0)

    def _update_ev(self, ts: datetime, dt_s: float) -> None:
        if self.ev_asset is None:
            self._ev_power_w = 0.0
            return
        connected = self._connected_now(ts)
        if connected and not self._ev_connected:
            self._start_ev_session(ts)
        elif not connected and self._ev_connected:
            self._stop_ev_session(ts)
        self._ev_connected = connected
        self._ev_phases = max(1, min(3, int(self._ev_phases)))

        charging = (
            connected
            and self._ev_enabled
            and self._ev_current_a > 0
            and self._ev_soc < self._ev_target_soc
        )
        self._ev_charging = charging
        if not charging:
            self._ev_power_w = 0.0
            return
        power_w = self._ev_current_a * self.voltage_v * self._ev_phases
        power_w = min(power_w, self.ev_max_power_w)
        hours = dt_s / 3600.0
        self._ev_meter_kwh += power_w * hours / 1000.0
        added_kwh = power_w * hours / 1000.0 * self.ev_charge_efficiency
        self._ev_soc = _clamp(self._ev_soc + added_kwh / self.ev_battery_kwh * 100.0, 0.0, 100.0)
        if self._ev_soc >= self._ev_target_soc:
            self._ev_power_w = 0.0
            self._ev_charging = False
        else:
            self._ev_power_w = power_w

    def _start_ev_session(self, ts: datetime) -> None:
        self._ev_session_seq += 1
        self._ev_session_id = f"sim-{self.adapter_id}-{self._ev_session_seq:04d}"
        self._ev_session_active = True
        self._ev_session_start_kwh = self._ev_meter_kwh
        self._ev_session_start_ts = ts
        self._emit(
            "ev_session_started",
            self.ev_asset.id if self.ev_asset else "ev_charger",
            {
                "session_id": self._ev_session_id,
                "meter_start_kwh": round(self._ev_session_start_kwh, 6),
                "tag": self.ev_tag,
                "vehicle": self.ev_vehicle,
            },
            ts=ts,
        )

    def _stop_ev_session(self, ts: datetime) -> None:
        if not self._ev_session_active:
            return
        self._ev_session_active = False
        self._emit(
            "ev_session_stopped",
            self.ev_asset.id if self.ev_asset else "ev_charger",
            {
                "session_id": self._ev_session_id,
                "meter_start_kwh": round(self._ev_session_start_kwh, 6),
                "meter_stop_kwh": round(self._ev_meter_kwh, 6),
                "energy_kwh": round(max(0.0, self._ev_meter_kwh - self._ev_session_start_kwh), 6),
                "tag": self.ev_tag,
                "vehicle": self.ev_vehicle,
            },
            ts=ts,
        )

    # ------------------------------------------------------------------
    # Lezen
    # ------------------------------------------------------------------
    async def read(self) -> AdapterSnapshot:
        try:
            self._ensure_initialized()
            now = self.virtual_now()
            if self._last_tick is None:
                self._last_tick = now
            self._integrate((now - self._last_tick).total_seconds())
            states: list[AssetState] = []
            for asset in self.assets:
                state = self._asset_state(asset, now)
                if state is not None:
                    states.append(state)
            meter = self._meter_reading(now)
            if self._ev_connected and self._ev_session_active:
                self._emit(
                    "ev_meter",
                    self.ev_asset.id if self.ev_asset else "ev_charger",
                    {
                        "session_id": self._ev_session_id,
                        "power_w": round(self._ev_power_w, 3),
                        "current_a": round(self._ev_current_a, 3),
                        "energy_kwh": round(self._ev_meter_kwh, 6),
                        "soc_pct": round(self._ev_soc, 2),
                        "meter_start_kwh": round(self._ev_session_start_kwh, 6),
                        "tag": self.ev_tag,
                        "vehicle": self.ev_vehicle,
                    },
                    ts=now,
                )
            return self._snapshot(states, meter)
        except Exception as exc:  # pragma: no cover - defensieve grens
            self._set_health(DeviceHealth.OFFLINE, f"simulatorfout: {exc}")
            self._warning(f"simulator {self.adapter_id} faalde: {exc}")
            return self._snapshot([], None)

    def _asset_state(self, asset: AssetConfig, ts: datetime) -> AssetState | None:
        health = DeviceHealth.ONLINE
        if asset.kind is AssetKind.GRID_METER:
            net = self._last_net_power_w
            return self._state(
                asset,
                power_w=net,
                energy_kwh=self._import_energy_kwh + self._export_energy_kwh,
                phases=self.phases,
                detail="virtuele slimme meter",
                extra={
                    "power_import_w": max(0.0, net),
                    "power_export_w": max(0.0, -net),
                    "import_energy_kwh": round(self._import_energy_kwh, 6),
                    "export_energy_kwh": round(self._export_energy_kwh, 6),
                    "tariff_indicator": self._tariff_indicator,
                },
                ts=ts,
                health=health,
            )
        if asset.kind is AssetKind.PV_INVERTER:
            power = self._pv_power_w(ts)
            return self._state(
                asset,
                power_w=power,
                energy_kwh=self._pv_energy_kwh,
                phases=asset.limits.phases,
                detail="virtuele PV-omvormer",
                extra={
                    "available_power_w": round(self._pv_available_w(ts), 3),
                    "curtail_fraction": self._pv_curtail_fraction,
                    "curtail_limit_w": self._pv_limit_w,
                    "elevation_deg": round(solar_elevation_deg(ts, self.latitude, self.longitude), 2),
                },
                ts=ts,
                health=health,
            )
        if asset.kind is AssetKind.BATTERY:
            return self._state(
                asset,
                power_w=self._battery_power_w,
                soc_pct=round(self._battery_soc, 3),
                energy_kwh=self.battery_capacity_kwh,
                detail="virtuele thuisbatterij",
                extra={
                    "capacity_kwh": self.battery_capacity_kwh,
                    "efficiency": self.battery_efficiency,
                    "max_charge_w": self.battery_max_charge_w,
                    "max_discharge_w": self.battery_max_discharge_w,
                    "cycles_total": round(self._battery_cycles, 4),
                    "target_soc_pct": self._battery_target_soc,
                },
                ts=ts,
                health=health,
            )
        if asset.kind is AssetKind.EV_CHARGER:
            return self._state(
                asset,
                power_w=self._ev_power_w,
                soc_pct=round(self._ev_soc, 3),
                energy_kwh=self._ev_meter_kwh,
                current_a=self._ev_current_a,
                phases=self._ev_phases,
                detail="virtuele laadpaal",
                extra={
                    "connected": self._ev_connected,
                    "charging": self._ev_charging,
                    "enabled": self._ev_enabled,
                    "transaction_id": self._ev_session_id,
                    "session_id": self._ev_session_id,
                    "meter_start_kwh": round(self._ev_session_start_kwh, 6),
                    "meter_stop_kwh": None
                    if self._ev_session_active
                    else round(self._ev_meter_kwh, 6),
                    "energy_kwh": round(
                        max(0.0, self._ev_meter_kwh - self._ev_session_start_kwh), 6
                    ),
                    "tag": self.ev_tag,
                    "vehicle": self.ev_vehicle,
                    "last_meter_ts": ts.isoformat(),
                    "target_soc_pct": self._ev_target_soc,
                    "battery_capacity_kwh": self.ev_battery_kwh,
                },
                ts=ts,
                health=health,
            )
        if asset.kind is AssetKind.HEAT_PUMP:
            return self._state(
                asset,
                power_w=self._hp_power_w,
                temperature_c=round(self._indoor_temp_c, 2),
                phases=asset.limits.phases,
                detail="virtuele warmtepomp",
                extra={
                    "on": self._hp_on,
                    "enabled": self._hp_enabled,
                    "outdoor_temp_c": round(self._outdoor_temp_c, 2),
                    "setpoint_c": self.hp_setpoint_c,
                    "sg_ready_state": self._sg_ready_state,
                    "cop": self.hp_cop,
                },
                ts=ts,
                health=health,
            )
        if asset.kind in (AssetKind.SMART_PLUG, AssetKind.BASELOAD):
            power = self._household_power_w(ts) if asset.kind is AssetKind.BASELOAD else 0.0
            return self._state(asset, power_w=power, detail="virtueel huishouden", ts=ts)
        return None

    def _meter_reading(self, ts: datetime) -> MeterReading | None:
        if self.first_asset_of_kind(AssetKind.GRID_METER) is None:
            return None
        net = self._last_net_power_w
        per_phase = abs(net) / (self.phases * self.voltage_v) if self.phases else 0.0
        return MeterReading(
            ts=ts,
            power_import_w=max(0.0, net),
            power_export_w=max(0.0, -net),
            current_l1_a=per_phase,
            current_l2_a=per_phase if self.phases >= 2 else 0.0,
            current_l3_a=per_phase if self.phases >= 3 else 0.0,
            voltage_l1_v=self.voltage_v,
            voltage_l2_v=self.voltage_v,
            voltage_l3_v=self.voltage_v,
            import_energy_kwh=self._import_energy_kwh,
            export_energy_kwh=self._export_energy_kwh,
            gas_m3=self._gas_m3,
            tariff_indicator=self._tariff_indicator,
            phases=self.phases,
            source="simulator",
            extra={
                "net_power_w": round(net, 3),
                "pv_power_w": round(self._pv_power_w(ts), 3),
                "battery_power_w": round(self._battery_power_w, 3),
                "ev_power_w": round(self._ev_power_w, 3),
                "heat_pump_power_w": round(self._hp_power_w, 3),
                "household_power_w": round(self._household_power_w(ts), 3),
            },
        )

    # ------------------------------------------------------------------
    # Commando's
    # ------------------------------------------------------------------
    async def apply(self, command: ControlCommand) -> CommandResult:
        try:
            return self._apply(command)
        except Exception as exc:  # pragma: no cover - defensieve grens
            return self._failure(command, f"simulator kon commando niet uitvoeren: {exc}")

    def _apply(self, command: ControlCommand) -> CommandResult:
        now = self.virtual_now()
        self._ensure_initialized()
        action = command.action
        payload = command.payload or {}

        if action is CommandAction.NOOP:
            return self._result(command, ok=True, applied=False, message="noop")

        if action is CommandAction.SET_POWER:
            asset = self.asset(command.asset_id)
            if asset is None or asset.kind is not AssetKind.BATTERY:
                return self._failure(command, f"SET_POWER vereist een batterij, kreeg {command.asset_id!r}")
            value = command.value if command.value is not None else payload.get("power_w", payload.get("power"))
            if value is None:
                return self._failure(command, "SET_POWER zonder vermogen")
            requested = float(value)
            limited = _clamp(requested, -self.battery_max_discharge_w, self.battery_max_charge_w)
            if limited > 0 and self._battery_soc >= self.battery_max_soc:
                limited = 0.0
            if limited < 0 and self._battery_soc <= self.battery_min_soc:
                limited = 0.0
            self._battery_power_w = limited
            message = "batterijsetpoint toegepast"
            if limited != requested:
                message += f" (begrensd van {requested:.0f} W naar {limited:.0f} W)"
            return self._result(command, ok=True, applied=True, message=message)

        if action is CommandAction.SET_CURRENT:
            asset = self.asset(command.asset_id)
            if asset is None or asset.kind is not AssetKind.EV_CHARGER:
                return self._failure(command, f"SET_CURRENT vereist een EV-lader, kreeg {command.asset_id!r}")
            value = command.value if command.value is not None else payload.get(
                "current_a", payload.get("current", payload.get("amps"))
            )
            if value is None:
                return self._failure(command, "SET_CURRENT zonder stroom")
            requested = float(value)
            applied = self._clamp_current(requested)
            if applied > 0:
                self._ev_enabled = True
            message = f"laadstroom {applied:.1f} A"
            if abs(applied - requested) > 1e-9:
                message += f" (begrensd van {requested:.1f} A)"
            return self._result(command, ok=True, applied=True, message=message)

        if action is CommandAction.SET_ON_OFF:
            return self._set_on_off(command, now)

        if action is CommandAction.SET_CHARGING_PROFILE:
            asset = self.asset(command.asset_id)
            if asset is None:
                return self._failure(command, f"onbekend asset {command.asset_id!r}")
            if asset.kind is AssetKind.EV_CHARGER:
                raw = command.value
                profile = payload.get("charging_profile") or payload.get("profile") or {}
                if raw is None:
                    raw = payload.get(
                        "limit_a",
                        payload.get("current_a", payload.get("amps", profile.get("limit_a"))),
                    )
                if raw is None:
                    return self._failure(command, "SET_CHARGING_PROFILE zonder stroomlimiet")
                applied = self._clamp_current(float(raw))
                self._ev_enabled = applied > 0
                return self._result(
                    command,
                    ok=True,
                    applied=True,
                    message=f"laadprofiel {applied:.1f} A",
                )
            if asset.kind is AssetKind.BATTERY:
                return self._result(command, ok=True, applied=False, message="batterij kent geen laadprofiel")
            return self._failure(command, "SET_CHARGING_PROFILE wordt hier niet ondersteund")

        if action is CommandAction.SET_SOC_TARGET:
            if command.value is None:
                return self._failure(command, "SET_SOC_TARGET zonder waarde")
            target = _clamp(float(command.value), 0.0, 100.0)
            asset = self.asset(command.asset_id)
            if asset is not None and asset.kind is AssetKind.BATTERY:
                self._battery_target_soc = target
            elif asset is not None and asset.kind is AssetKind.EV_CHARGER:
                self._ev_target_soc = target
            else:
                return self._failure(command, f"SET_SOC_TARGET niet van toepassing op {command.asset_id!r}")
            return self._result(command, ok=True, applied=True, message=f"SoC-doel {target:.0f}%")

        if action is CommandAction.SET_PHASE_MODE:
            if command.value is None:
                return self._failure(command, "SET_PHASE_MODE zonder waarde")
            phases = round(float(command.value))
            if phases not in (1, 2, 3):
                return self._failure(command, "fase-aantal moet 1, 2 of 3 zijn")
            self._ev_phases = phases
            return self._result(command, ok=True, applied=True, message=f"EV op {phases} fase(n)")

        if action is CommandAction.CURTAIL:
            asset = self.asset(command.asset_id)
            if asset is not None and asset.kind is AssetKind.PV_INVERTER:
                fraction = payload.get("fraction")
                if fraction is not None:
                    self._pv_curtail_fraction = _clamp(float(fraction), 0.0, 1.0)
                    self._pv_limit_w = None
                    return self._result(
                        command,
                        ok=True,
                        applied=True,
                        message=f"PV beperkt tot {self._pv_curtail_fraction * 100:.0f}%",
                    )
                value = command.value if command.value is not None else payload.get("limit_w", 0.0)
                numeric = max(0.0, float(value))
                if 0.0 < numeric <= 1.0 and "limit_w" not in payload:
                    self._pv_curtail_fraction = numeric
                    self._pv_limit_w = None
                    return self._result(
                        command,
                        ok=True,
                        applied=True,
                        message=f"PV beperkt tot {numeric * 100:.0f}%",
                    )
                self._pv_limit_w = numeric
                return self._result(
                    command,
                    ok=True,
                    applied=True,
                    message=f"PV-uitvoer begrensd op {self._pv_limit_w:.0f} W",
                )
            if asset is not None and asset.kind is AssetKind.BATTERY:
                return self._result(command, ok=True, applied=False, message="CURTAIL niet nodig voor batterij")
            return self._failure(command, f"CURTAIL niet ondersteund voor {command.asset_id!r}")

        if action is CommandAction.SG_READY:
            if command.value is None:
                return self._failure(command, "SG_READY zonder stand")
            state = round(float(command.value))
            if state not in (1, 2, 3, 4):
                return self._failure(command, "SG-Ready stand moet 1..4 zijn")
            self._sg_ready_state = state
            return self._result(command, ok=True, applied=True, message=f"SG-Ready stand {state}")

        return self._failure(command, f"onbekende actie {action!r}")

    def _set_on_off(self, command: ControlCommand, now: datetime) -> CommandResult:
        asset = self.asset(command.asset_id)
        if asset is None:
            return self._failure(command, f"onbekend asset {command.asset_id!r}")
        value = command.value if command.value is not None else command.payload.get("on")
        if value is None:
            return self._failure(command, "SET_ON_OFF zonder waarde")
        on = bool(value)
        if asset.kind is AssetKind.EV_CHARGER:
            self._ev_enabled = on
            if on and self._ev_current_a <= 0:
                self._ev_current_a = self.ev_min_current_a
            return self._result(command, ok=True, applied=True, message=f"EV {'aan' if on else 'uit'}")
        if asset.kind is AssetKind.HEAT_PUMP:
            self._hp_enabled = on
            if not on:
                self._hp_power_w = 0.0
                self._hp_on = False
            return self._result(command, ok=True, applied=True, message=f"warmtepomp {'aan' if on else 'uit'}")
        if asset.kind is AssetKind.PV_INVERTER:
            self._pv_limit_w = None if on else 0.0
            return self._result(command, ok=True, applied=True, message=f"PV {'vrij' if on else 'uit'}")
        return self._failure(command, f"SET_ON_OFF niet ondersteund voor {asset.kind.value}")

    def _clamp_current(self, requested: float) -> float:
        if requested <= 0:
            self._ev_current_a = 0.0
            return 0.0
        maximum = self.ev_max_current_a
        max_by_power = self.ev_max_power_w / (self.voltage_v * max(1, self._ev_phases))
        maximum = min(maximum, max_by_power)
        minimum = min(self.ev_min_current_a, maximum)
        applied = _clamp(requested, minimum, maximum)
        self._ev_current_a = applied
        return applied

    def _parse_hours(self, value: Any) -> set[int]:
        if value is None:
            return set(DEFAULT_EV_HOURS)
        hours: set[int] = set()
        if isinstance(value, (list, tuple, set)):
            for item in value:
                try:
                    hour = int(item)
                except (TypeError, ValueError):
                    continue
                if 0 <= hour <= 23:
                    hours.add(hour)
            return hours
        return set(DEFAULT_EV_HOURS)


#: Korte alias.
Simulator = SimulatorAdapter
