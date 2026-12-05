"""De continue HEMS-besturing: veiligheidslus, MPC-lus, grootboek en watchdog.

Twee snelheden:

* elke seconde: P1-fasestromen bewaken en de EV-laadstroom begrenzen;
* elke 5-15 minuten: prijzen en voorspellingen verversen, MILP/MPC oplossen en
  uitsluitend de eerste tijdstap naar de apparaten schrijven.

De veiligheidslus deelt nooit een solver met de MPC-lus en blijft daarom werken
als de optimizer vastloopt of een externe API traag is.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from ..adapters.base import AdapterEvent
from ..config import VERSION, HemsConfig, Settings
from ..core.domain import (
    AssetKind,
    AssetState,
    BatteryState,
    Capability,
    CommandAction,
    CommandResult,
    ControlCommand,
    ControlSource,
    EvState,
    HouseState,
    OptimizationInput,
    OptimizationParams,
    OptimizerStatus,
    Plan,
    PlanSlot,
    PriceSeries,
    PriceSlot,
    RuntimeStatus,
    ThermalState,
    TimeSlot,
)
from ..core.forecasting.baseload import default_profile_w
from ..core.forecasting.service import ForecastBundle, ForecastService
from ..core.ledger import LedgerRecorder, LedgerStore
from ..core.pricing.engine import PriceService, TariffEngine
from ..core.pricing.providers import MarketPrice
from ..core.timeutil import DEFAULT_TZ, UTC, ensure_utc, floor_to, slot_grid
from ..plugins.discovery import DiscoveryManager
from .battery_group import BatteryGroupController, aggregate_battery_state, split_power
from .battery_zero_export import BatteryZeroExportPolicy
from .deadman import DeadmanSwitch
from .ev_control import EvDecision, EvLoadpointPolicy, desired_phases
from .manager import AdapterManager, AggregatedSnapshot, grid_state, meter_from_grid_state
from .safety import CommandGate, SafetyController
from .vehicle_soc import VehicleSocService

logger = logging.getLogger(__name__)

MAX_PLANNING_HORIZON_H = 48


class HemsRuntime:
    def __init__(self, settings: Settings, config: HemsConfig, store: LedgerStore) -> None:
        self.settings = settings
        self.config = config
        self.store = store
        self.tz = ZoneInfo(config.site.timezone or DEFAULT_TZ.key)
        self.adapters = AdapterManager(config)
        self.adapters.set_safe_mode(settings.safe_mode)
        self.battery_group = BatteryGroupController(config, self.adapters)
        self.discovery = DiscoveryManager()
        self.discovered_at: datetime | None = None
        self.price_service = PriceService(config, self.tz)
        self.forecast_service = ForecastService(config, store)
        self.safety = SafetyController(config)
        self.gate = CommandGate(
            min_interval_s=config.safety.write_throttle_s,
            hysteresis=0.1,
            max_per_hour=120,
        )
        # De dead-man bewaakt de MPC-cyclus, niet de veiligheidslus: die laatste
        # heeft een eigen tijdsbewaking. De timeout is altijd ruimer dan een
        # volledige MPC-cyclus plus solver tijd.
        control_timeout = max(
            config.safety.deadman_timeout_s,
            config.optimizer.interval_s + 120,
        )
        self.deadman = DeadmanSwitch(control_timeout, config.safety.watchdog_enabled)
        self._last_safety_at: float | None = None
        self.ledger = LedgerRecorder(store, config)
        self.started_at = datetime.now(UTC)
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[Any]] = []
        self._read_lock = asyncio.Lock()
        self._snapshot = AggregatedSnapshot()
        self.house = HouseState(now=self.started_at)
        self.prices = PriceSeries(slots=[])
        self.forecast: ForecastBundle | None = None
        self.plan: Plan | None = None
        self.optimizer_status = OptimizerStatus(strategy=config.optimizer.strategy)
        self.safety_status = self.safety.evaluate(None, None, None)[0]
        self.watchdog_status = self.deadman.check()[1]
        self.warnings: list[str] = []
        self._adapter_warnings: list[str] = []
        self.restart_required = False
        self._last_house_read = 0.0
        self._last_sample = 0.0
        self._last_forecast_at: datetime | None = None
        self._last_price_refresh = 0.0
        self._next_mpc_at: datetime | None = None
        self._last_dispatch_quarter: datetime | None = None
        self._battery_target_info: dict[str, Any] | None = None
        self._ev_policy = EvLoadpointPolicy()
        self._ev_last_current = 0.0
        self._ev_status_reason = ""
        self._ev_phase_switch_at = 0.0
        self.battery_zero_export = BatteryZeroExportPolicy()
        self._zero_export_last = 0.0
        self._zero_export_phase_last: dict[int, float] = {}
        self.manual_battery_mode = "auto"
        self._manual_battery_task: asyncio.Task[Any] | None = None
        self._zero_export_task: asyncio.Task[Any] | None = None
        self._last_active_session_refresh = 0.0
        self.vehicle_soc = VehicleSocService()
        self._active_vehicle_override: str | None = None
        self._battery_plan_missing = False
        self._safe_applied = False
        self._running = False

    # -- levenscyclus ---------------------------------------------------------

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self.started_at = datetime.now(UTC)
        self.settings.ensure_directories()
        errors = await self.adapters.start_all()
        self.warnings.extend(errors)
        self.deadman.touch()
        self._last_safety_at = time.monotonic()
        try:
            await self.refresh_prices()
            self._last_price_refresh = time.monotonic()
        except Exception as exc:
            self.warnings.append(f"Prijzen laden bij start mislukt: {exc}")
        with contextlib.suppress(Exception):
            await self.vehicle_soc.refresh(self.config, self.config.ev.active_profile, force=True)
        await self.refresh_house(force=True)
        await self._wait_for_devices()
        self._tasks = [
            asyncio.create_task(self._safety_loop(), name="hems-safety"),
            asyncio.create_task(self._mpc_loop(), name="hems-mpc"),
            asyncio.create_task(self._ledger_loop(), name="hems-ledger"),
            asyncio.create_task(self._watchdog_loop(), name="hems-watchdog"),
            asyncio.create_task(self._discovery_loop(), name="hems-discovery"),
            asyncio.create_task(self._ev_control_loop(), name="hems-ev"),
            asyncio.create_task(self._soc_loop(), name="hems-soc"),
        ]
        for task in self._tasks:
            task.add_done_callback(self._task_done)
        self._sync_zero_export_task()
        logger.info("HEMS runtime gestart (demo=%s, adapters=%s)", self.demo, list(self.adapters.adapters))

    async def stop(self) -> None:
        self._stop.set()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        manual_task = self._manual_battery_task
        self._manual_battery_task = None
        if manual_task is not None:
            manual_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.gather(manual_task, return_exceptions=True)
        zero_task = self._zero_export_task
        self._zero_export_task = None
        if zero_task is not None:
            zero_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.gather(zero_task, return_exceptions=True)
        try:
            await self.adapters.safe_defaults()
        except Exception:
            logger.warning("Veilige stand bij afsluiten mislukt", exc_info=True)
        await self.adapters.stop_all()
        self._running = False
        logger.info("HEMS runtime gestopt")

    def _task_done(self, task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Achtergrondtaak %s gestopt met fout: %s", task.get_name(), exc, exc_info=exc)
            self.warnings.append(f"Taak {task.get_name()} gestopt: {exc}")

    @property
    def demo(self) -> bool:
        return any(adapter.type == "simulator" for adapter in self.adapters.adapters.values())

    @property
    def mode(self) -> Literal["live", "dry_run", "simulation"]:
        if self.demo:
            return "simulation"
        if not self.config.assets or self.config.optimizer.dry_run:
            return "dry_run"
        return "live"

    # -- lezen ----------------------------------------------------------------

    async def refresh_house(self, force: bool = False) -> HouseState:
        if not force and time.monotonic() - self._last_house_read < 0.8:
            return self.house
        async with self._read_lock:
            self._snapshot = await self.adapters.read_all()
            self.house = self._build_house(self._snapshot)
            self._last_house_read = time.monotonic()
            # Adapterwaarschuwingen zijn vluchtig: ze gelden alleen voor de
            # laatst gelezen snapshot. Een oude "nog geen meting" mag dus niet
            # blijven hangen nadat de meter wel data levert.
            self._adapter_warnings = []
            for warning in self._snapshot.warnings[-5:]:
                if warning not in self._adapter_warnings:
                    self._adapter_warnings.append(warning)
        return self.house

    def _build_house(self, snapshot: AggregatedSnapshot) -> HouseState:
        now = datetime.now(UTC)
        states = snapshot.states
        meter = snapshot.meter
        if meter is None:
            grid = grid_state(states)
            if grid is not None:
                meter = meter_from_grid_state(grid, self.config.grid.phases)
        pv_w = sum(abs(state.power_w) for state in states if state.kind is AssetKind.PV_INVERTER)
        battery_state = self._battery_state(states)
        ev_state = self._ev_state(states, now)
        thermal = self._thermal_state(states)
        ev_power = ev_state.power_w if ev_state else 0.0
        hp_power = thermal.power_w if thermal else 0.0
        battery_charge = max(0.0, battery_state.power_w) if battery_state else 0.0
        battery_discharge = max(0.0, -battery_state.power_w) if battery_state else 0.0
        net = meter.net_power_w if meter else 0.0
        baseload = max(0.0, net + pv_w + battery_discharge - battery_charge - ev_power - hp_power)
        return HouseState(
            now=now,
            meter=meter,
            assets=states,
            battery=battery_state,
            ev=ev_state,
            thermal=thermal,
            pv_power_w=round(pv_w, 1),
            baseload_w=round(baseload, 1),
        )

    def _battery_state(self, states: list[AssetState]) -> BatteryState | None:
        return aggregate_battery_state(self.config, states)

    def _ev_state(self, states: list[AssetState], now: datetime) -> EvState | None:
        if not self.config.ev.enabled:
            return None
        state = next((item for item in states if item.asset_id == self.config.ev.asset_id), None)
        if state is None:
            return None
        extra = state.extra
        connected = bool(extra.get("connected", state.online))
        departure = self._next_departure(now)
        if extra.get("departure"):
            with contextlib.suppress(ValueError):
                departure = ensure_utc(datetime.fromisoformat(str(extra["departure"]).replace("Z", "+00:00")))
        soc = state.soc_pct if state.soc_pct is not None else extra.get("soc_pct")
        soc_source = "charger"
        soc_updated_at: datetime | None = state.ts
        soc_stale = soc is None
        profile = self._ev_profile()
        target_soc = float(extra.get("target_soc_pct", profile.target_soc_pct))
        range_km = _optional_float(extra.get("range_km"))
        if self.config.ev.soc_source == "home_assistant":
            external = self.vehicle_soc.usable(self.config, profile)
            if external.soc_pct is not None and not external.stale:
                soc = external.soc_pct
                soc_source = "home_assistant"
                soc_updated_at = external.updated_at
                soc_stale = False
                if external.target_soc_pct is not None:
                    target_soc = external.target_soc_pct
                if external.range_km is not None:
                    range_km = external.range_km
            elif soc is None and external.soc_pct is not None:
                soc = external.soc_pct
                soc_source = "home_assistant"
                soc_updated_at = external.updated_at
                soc_stale = True
        ev = EvState(
            asset_id=state.asset_id,
            connected=connected,
            charging=bool(extra.get("charging", state.power_w > 0)),
            soc_pct=float(soc) if soc is not None else None,
            target_soc_pct=target_soc,
            battery_capacity_kwh=profile.capacity_kwh,
            departure=departure,
            deadline_hard=profile.deadline_hard,
            power_w=state.power_w,
            current_a=float(state.current_a or 0.0),
            phases=int(extra.get("phases", self.config.ev.phases)),
            vehicle=str(extra.get("vehicle", self.config.ev.vehicle)),
            tag=str(extra.get("tag", self.config.ev.tag)),
            session_id=str(extra["session_id"]) if extra.get("session_id") else None,
            mode=self.config.ev.mode,
            status_reason=self._ev_status_reason,
            soc_source=soc_source,
            soc_updated_at=soc_updated_at,
            soc_stale=soc_stale,
            range_km=range_km,
        )
        return ev

    def _thermal_state(self, states: list[AssetState]) -> ThermalState | None:
        # Meten staat los van besturen: een alleen-lezen pomp (bijvoorbeeld
        # Weheat) levert wel temperaturen en vermogen, maar krijgt geen plan.
        state = next((item for item in states if item.asset_id == self.config.heat_pump.asset_id), None)
        if state is None:
            state = next((item for item in states if item.kind is AssetKind.HEAT_PUMP), None)
        if state is None:
            return None
        extra = state.extra
        return ThermalState(
            asset_id=state.asset_id,
            buffer_temp_c=_optional_float(extra.get("buffer_temp_c")),
            dhw_temp_c=_optional_float(extra.get("dhw_temp_c")),
            indoor_temp_c=_optional_float(extra.get("indoor_temp_c")),
            outdoor_temp_c=_optional_float(extra.get("outdoor_temp_c")),
            setpoint_c=float(extra.get("setpoint_c", 20.0)),
            buffer_setpoint_c=float(extra.get("buffer_setpoint_c", 45.0)),
            dhw_setpoint_c=float(extra.get("dhw_setpoint_c", 55.0)),
            on=bool(extra.get("on", state.power_w > 0)),
            power_w=state.power_w,
            sg_ready_state=int(extra.get("sg_ready_state", 2)),
        )

    def _ev_profile(self):
        return self.config.ev.profile(self._active_vehicle_override or self.config.ev.active_vehicle)

    def _next_departure(self, now: datetime) -> datetime | None:
        return self._ev_profile().departure_for(now, self.tz)

    # -- prijzen en voorspellingen -------------------------------------------

    def _horizon_slots(self, now: datetime) -> list[TimeSlot]:
        start = floor_to(now, 15)
        configured = MAX_PLANNING_HORIZON_H * 4
        configured_end = start + timedelta(minutes=15 * configured)
        known_end: datetime | None = None
        for slot in self.prices.slots:
            if slot.end <= start:
                continue
            source = getattr(slot.source, "value", slot.source)
            if source != "fallback":
                known_end = slot.end if known_end is None else max(known_end, slot.end)
        # Plan niet verder dan de laatst gepubliceerde marktprijs. Zonder
        # bekende prijzen (bijv. bij de allereerste start) blijft de ingestelde
        # horizon als veilige bovengrens gelden.
        end = configured_end if known_end is None else min(configured_end, known_end)
        count = max(4, int((end - start).total_seconds() / 900.0))
        return [
            TimeSlot(start=start + timedelta(minutes=15 * index), end=start + timedelta(minutes=15 * (index + 1)))
            for index in range(count)
        ]

    async def refresh_prices(self) -> PriceSeries:
        now = datetime.now(UTC)
        start = floor_to(now, 15) - timedelta(hours=1)
        end = start + timedelta(hours=MAX_PLANNING_HORIZON_H + 3)
        try:
            series = await self.price_service.get_prices(start, end)
            self.warnings.extend(
                warning for warning in series.warnings[-3:] if "geen marktprijs" not in warning
            )
        except Exception as exc:
            logger.warning("Prijzen ophalen mislukt: %s", exc)
            self.warnings.append(f"Prijzen ophalen mislukt: {exc}")
            series = self.store.price_series(start, end)
            if not series.slots:
                engine = TariffEngine(self.config, self.tz)
                table = self.price_service.engine.tax_table(start)
                market = max(
                    0.0,
                    self.config.tariffs.fixed_import_eur_kwh / table.vat_factor
                    - table.energy_tax_electricity_excl_vat,
                )
                series = engine.build(
                    [
                        MarketPrice(slot, slot + timedelta(minutes=15), market, self.config.tariffs.price_source)
                        for slot in slot_grid(start, end)
                    ],
                    start,
                    end,
                )
        if series.slots:
            self.store.save_prices(series)
            self.prices = series
        return series

    async def refresh_forecast(self, slots: list[TimeSlot]) -> ForecastBundle | None:
        try:
            bundle = await self.forecast_service.build(datetime.now(UTC), [slot.start for slot in slots])
            self.forecast = bundle
            self._last_forecast_at = datetime.now(UTC)
            self.warnings.extend(bundle.warnings[-3:])
            return bundle
        except Exception as exc:
            logger.warning("Voorspelling maken mislukt: %s", exc)
            self.warnings.append(f"Voorspelling maken mislukt: {exc}")
            return self.forecast

    def _prices_for_slots(self, slots: list[TimeSlot], now: datetime) -> list[PriceSlot]:
        lookup = {slot.start: slot for slot in self.prices.slots}
        engine = TariffEngine(self.config, self.tz)
        result: list[PriceSlot] = []
        fallback_market = max(0.0, self.config.tariffs.fixed_import_eur_kwh / 1.21)
        for slot in slots:
            price = lookup.get(slot.start)
            if price is None or price.end != slot.end:
                price = engine.price_for(slot.start, slot.end, fallback_market)
            result.append(price)
        return result

    def _forecast_arrays(self, slots: list[TimeSlot]) -> tuple[list[float], list[float], list[float]]:
        if self.forecast is None:
            values = [0.0 for _ in slots]
            baseload = [default_profile_w(slot.start.astimezone(self.tz)) for slot in slots]
            return values, baseload, [12.0 for _ in slots]
        lookup_pv = {point.ts: point.value for point in self.forecast.pv_series.points}
        lookup_base = {point.ts: point.value for point in self.forecast.baseload_series.points}
        lookup_temp = dict(zip(self.forecast.slots, self.forecast.temperature_c, strict=False))
        pv = [lookup_pv.get(slot.start, 0.0) for slot in slots]
        baseload = [lookup_base.get(slot.start, default_profile_w(slot.start.astimezone(self.tz))) for slot in slots]
        temps = [lookup_temp.get(slot.start, 12.0) for slot in slots]
        return pv, baseload, temps

    # -- MPC ------------------------------------------------------------------

    def _apply_dynamic_target(self, data: OptimizationInput) -> None:
        """Bereken een zacht laaddoel voor de duurste aaneengesloten periode."""
        self._battery_target_info = None
        cfg = self.config.battery
        dynamic_target = bool(cfg.dynamic_target)
        if not dynamic_target or data.battery is None or not data.params.battery_enabled:
            return
        count = len(data.slots)
        if count == 0:
            return
        window = max(1, min(count, round(cfg.target_window_h * 4)))
        capacity = max(0.1, float(data.battery.capacity_kwh))
        min_soc = max(0.0, float(data.params.battery_min_soc_pct))
        max_soc = max(min_soc, float(data.params.battery_max_soc_pct))
        reserve_soc = min(max_soc, max(min_soc, float(data.params.battery_reserve_soc_pct)))
        max_kwh = capacity * max_soc / 100.0
        reserve_kwh = capacity * reserve_soc / 100.0
        stored_kwh = max(0.0, float(data.battery.soc_pct) / 100.0 * capacity)
        max_charge_w = max(0.0, float(data.battery.max_charge_w))
        # Een doel dat over enkele minuten begint is onhaalbaar: eerst moet de
        # accu nog volgeladen worden. Kies alleen vensters waarvoor voldoende
        # laadtijd vóór de start beschikbaar is.
        lead_slots = (
            max(4, int((max(0.0, max_kwh - stored_kwh) / max(0.1, max_charge_w * 0.9) * 4.0) + 0.999))
            if max_charge_w > 0
            else count
        )
        start = 0
        if count > window:
            candidate_range = range(max(1, lead_slots), count - window + 1)
            best_average: float | None = None
            for candidate in candidate_range:
                average = sum(
                    price.import_eur_kwh
                    for price in data.prices[candidate : candidate + window]
                ) / window
                if best_average is None or average > best_average:
                    best_average = average
                    start = candidate
            if best_average is None:
                return
        elif count <= window:
            return
        end = start + window
        window_slots = data.slots[start:end]
        baseload_kwh = sum(
            data.baseload_w[index] * slot.duration_h
            for index, slot in zip(range(start, end), window_slots, strict=True)
        )
        pv_kwh = sum(
            data.pv_w[index] * slot.duration_h
            for index, slot in zip(range(start, end), window_slots, strict=True)
        )
        heat_pump_w = self._historical_heat_pump_w(
            window_slots, include=data.params.heat_pump_enabled
        )
        heat_pump_kwh = sum(
            power * slot.duration_h for power, slot in zip(heat_pump_w, window_slots, strict=True)
        )
        ev_kwh = 0.0
        ev = data.ev
        if cfg.target_include_ev and ev is not None and ev.connected and ev.energy_needed_kwh:
            departure = ensure_utc(ev.departure) if ev.departure is not None else None
            if departure is not None and window_slots[0].start <= departure <= window_slots[-1].end:
                ev_kwh = float(ev.energy_needed_kwh)
        load_kwh = baseload_kwh + heat_pump_kwh + ev_kwh
        need_kwh = max(0.0, load_kwh - pv_kwh) * (1.0 + cfg.target_margin_pct / 100.0)
        target_kwh = min(max_kwh, need_kwh + reserve_kwh)
        if target_kwh <= reserve_kwh + 0.1:
            return
        data.params.battery_target_kwh = round(target_kwh, 4)
        data.params.battery_target_index = start
        # Begrens het laden tot de goedkoopste kwartieren die nodig zijn om het
        # doel te halen. Zo kan een hoog target niet tegen 90-100 ct worden
        # gevuld terwijl er goedkopere uren beschikbaar zijn.
        needed_kwh = max(0.0, target_kwh - stored_kwh)
        price_candidates = sorted(
            (
                (float(price.import_eur_kwh), slot)
                for price, slot in zip(data.prices[:start], data.slots[:start], strict=False)
            ),
            key=lambda item: item[0],
        )
        remaining = needed_kwh
        target_max_price = 0.0
        for price, slot in price_candidates:
            energy = max_charge_w * float(slot.duration_h) / 1000.0
            if energy <= 0.0:
                continue
            target_max_price = price
            remaining -= energy
            if remaining <= 0.0:
                break
        data.params.battery_target_max_price_eur_kwh = max(0.0, target_max_price)
        local_start = window_slots[0].start.astimezone(self.tz)
        local_end = window_slots[-1].end.astimezone(self.tz)
        self._battery_target_info = {
            "target_kwh": round(target_kwh, 2),
            "target_soc_pct": round(target_kwh / capacity * 100.0, 1),
            "index": start,
            "start": local_start.isoformat(),
            "end": local_end.isoformat(),
            "start_label": local_start.strftime("%H:%M"),
            "end_label": local_end.strftime("%H:%M"),
            "window_h": round(window / 4.0, 2),
            "baseload_kwh": round(baseload_kwh, 2),
            "heat_pump_kwh": round(heat_pump_kwh, 2),
            "ev_kwh": round(ev_kwh, 2),
            "pv_kwh": round(pv_kwh, 2),
            "need_kwh": round(need_kwh, 2),
            "reserve_kwh": round(reserve_kwh, 2),
        }

    def _historical_heat_pump_w(
        self, slots: list[TimeSlot], *, include: bool
    ) -> list[float]:
        if not include:
            return [0.0 for _ in slots]
        fallback = (
            float(self.house.thermal.power_w)
            if self.house.thermal is not None and self.house.thermal.on
            else 0.0
        )
        if self.store is None:
            return [fallback for _ in slots]
        end = datetime.now(UTC)
        rows = self.store.energy_intervals(end - timedelta(days=14), end)
        buckets: dict[tuple[int, int, int], list[float]] = {}
        for row in rows:
            try:
                moment = datetime.fromisoformat(
                    str(row["interval_start"]).replace("Z", "+00:00")
                ).astimezone(self.tz)
            except (TypeError, ValueError):
                continue
            kwh = float(row.get("heat_pump_kwh") or 0.0)
            if kwh <= 0.0:
                continue
            key = (int(moment.weekday() >= 5), moment.hour, moment.minute)
            buckets.setdefault(key, []).append(kwh * 4.0 * 1000.0)
        averages = {
            key: sum(values) / len(values) for key, values in buckets.items() if values
        }
        result: list[float] = []
        for slot in slots:
            local = slot.start.astimezone(self.tz)
            key = (int(local.weekday() >= 5), local.hour, local.minute)
            result.append(averages.get(key, fallback))
        return result

    def _warn_target_shortfall(self, plan: Plan, data: OptimizationInput) -> None:
        info = self._battery_target_info
        if info is None or data.battery is None:
            return
        target_soc = float(info["target_soc_pct"])
        index = int(info["index"])
        if index > 0:
            actual = plan.slots[index - 1].soc_pct if index - 1 < len(plan.slots) else None
        else:
            actual = data.battery.soc_pct
        if actual is not None and actual + max(1.0, target_soc * 0.02) < target_soc:
            message = (
                f"Dynamisch laaddoel niet gehaald: {actual:.0f}% om "
                f"{info['start_label']} in plaats van {target_soc:.0f}%."
            )
            if message not in plan.warnings:
                plan.warnings.append(message)
        if not data.params.use_milp:
            note = "Dynamisch laaddoel wordt alleen door de MILP ondersteund."
            if note not in plan.warnings:
                plan.warnings.append(note)

    async def run_optimizer(self) -> Plan | None:
        now = datetime.now(UTC)
        if not self.config.setup_completed:
            self.optimizer_status = OptimizerStatus(
                last_run=now,
                next_run=now + timedelta(seconds=self.config.optimizer.interval_s),
                strategy=self.config.optimizer.strategy,
                error="Setup nog niet voltooid; doorloop de prijsbron-wizard.",
                feasible=False,
            )
            return None
        if not self.config.assets:
            self.optimizer_status = OptimizerStatus(
                last_run=now,
                next_run=now + timedelta(seconds=self.config.optimizer.interval_s),
                strategy=self.config.optimizer.strategy,
                error="Geen apparaten geconfigureerd; voeg je P1-meter toe.",
                feasible=False,
            )
            return None
        slots = self._horizon_slots(now)
        prices = self._prices_for_slots(slots, now)
        await self.refresh_forecast(slots)
        pv, baseload, _ = self._forecast_arrays(slots)
        ev = self.house.ev
        if ev is not None and not ev.connected:
            ev = ev.model_copy(update={"departure": None, "energy_needed_kwh": 0.0})
        data = OptimizationInput(
            now=now,
            slots=slots,
            prices=prices,
            pv_w=pv,
            baseload_w=baseload,
            battery=self.house.battery,
            ev=ev,
            thermal=self.house.thermal,
            params=self._optimizer_params(ev),
        )
        self._apply_dynamic_target(data)
        self._battery_plan_missing = bool(
            self.config.battery.enabled and not data.params.battery_enabled
        )
        started = time.perf_counter()
        try:
            plan = await asyncio.to_thread(self._solve, data)
        except Exception as exc:
            logger.exception("Optimizer mislukt")
            self.optimizer_status = OptimizerStatus(
                last_run=now,
                next_run=now + timedelta(seconds=self.config.optimizer.interval_s),
                strategy=self.config.optimizer.strategy,
                error=str(exc),
                feasible=False,
            )
            self.warnings.append(f"Optimizer mislukt: {exc}")
            return self.plan
        solve_ms = (time.perf_counter() - started) * 1000.0
        plan.solve_ms = round(plan.solve_ms or solve_ms, 2)
        self.plan = plan
        self.optimizer_status = OptimizerStatus(
            last_run=now,
            next_run=now + timedelta(seconds=self.config.optimizer.interval_s),
            last_solve_ms=plan.solve_ms,
            solver=plan.solver,
            feasible=plan.feasible,
            objective_eur=plan.objective_eur,
            strategy=plan.strategy,
            error="" if plan.feasible else "; ".join(plan.warnings[:2]),
            dry_run=self.config.optimizer.dry_run,
        )
        try:
            self.store.save_plan(plan)
        except Exception:
            logger.warning("Plan opslaan mislukt", exc_info=True)
        self._warn_target_shortfall(plan, data)
        if self.config.battery.enabled and not data.params.battery_enabled:
            message = (
                "Batterij niet in plan: besturing (SET_POWER) is niet beschikbaar "
                "of de batterij is offline."
            )
            if message not in plan.warnings:
                plan.warnings.append(message)
            if message not in self.warnings:
                self.warnings.append(message)
        self.deadman.touch(now)
        if self.config.optimizer.dry_run:
            logger.info("MPC dry-run: plan %s, € %.4f, solver %s", plan.plan_id, plan.objective_eur, plan.solver)
        else:
            await self._apply_plan(plan)
        for warning in plan.warnings[-3:]:
            if warning.startswith("Dynamisch laaddoel"):
                continue
            if warning not in self.warnings:
                self.warnings.append(warning)
        return plan

    @staticmethod
    def _solve(data: OptimizationInput) -> Plan:
        from ..core.optimizer import optimize

        return optimize(data)

    def _asset_capabilities(self, asset_id: str) -> set[Capability]:
        """Capabilities die de adapter nu echt kan (niet alleen de config)."""
        adapter = self.adapters.adapter_for_asset(asset_id)
        if adapter is not None:
            try:
                return adapter.capabilities(asset_id)
            except Exception:
                logger.debug("capabilities van %s lezen mislukt", asset_id, exc_info=True)
        asset = next((item for item in self.config.assets if item.id == asset_id), None)
        return set(asset.capabilities) if asset is not None else set()

    def _command_supported(self, command: ControlCommand) -> bool:
        mapping = {
            CommandAction.SET_POWER: Capability.SET_POWER,
            CommandAction.SET_CURRENT: Capability.SET_CURRENT,
            CommandAction.SET_ON_OFF: Capability.SET_ON_OFF,
            CommandAction.SET_CHARGING_PROFILE: Capability.SET_CHARGING_PROFILE,
            CommandAction.SET_SOC_TARGET: Capability.SET_SOC_TARGET,
            CommandAction.SET_PHASE_MODE: Capability.SET_PHASE_MODE,
            CommandAction.CURTAIL: Capability.CURTAIL,
            CommandAction.SG_READY: Capability.SG_READY,
        }
        capability = mapping.get(command.action)
        return capability is None or capability in self._asset_capabilities(command.asset_id)

    def _optimizer_params(self, ev: EvState | None) -> OptimizationParams:
        cfg = self.config
        battery_caps = self._asset_capabilities(cfg.battery.asset_id)
        battery_online = bool(self.house.battery is not None and self.house.battery.online)
        ev_caps = self._asset_capabilities(cfg.ev.asset_id)
        hp_caps = self._asset_capabilities(cfg.heat_pump.asset_id)
        pv_curtail = any(
            Capability.CURTAIL in self._asset_capabilities(asset.id)
            for asset in cfg.assets
            if asset.kind is AssetKind.PV_INVERTER
        )
        return OptimizationParams(
            strategy=cfg.optimizer.strategy,
            battery_enabled=(
                cfg.battery.enabled
                and battery_online
                and Capability.SET_POWER in battery_caps
            ),
            battery_min_soc_pct=cfg.battery.min_soc_pct,
            battery_max_soc_pct=cfg.battery.max_soc_pct,
            battery_reserve_soc_pct=cfg.battery.reserve_soc_pct,
            battery_degradation_eur_kwh=cfg.battery.degradation_cost_eur_kwh,
            battery_allow_export=cfg.battery.allow_export,
            battery_allow_grid_charge=cfg.battery.allow_grid_charge,
            battery_grid_charge_tax_ack=cfg.battery.grid_charge_tax_ack,
            battery_max_charge_price_eur_kwh=cfg.battery.max_charge_price_eur_kwh,
            ev_enabled=(
                cfg.ev.enabled
                and cfg.ev.mode == "smart"
                and ev is not None
                and ev.connected
                and Capability.SET_CURRENT in ev_caps
            ),
            ev_min_current_a=cfg.ev.min_current_a,
            ev_max_current_a=cfg.ev.max_current_a,
            ev_phases=cfg.ev.phases,
            ev_voltage_v=cfg.ev.voltage_v,
            ev_target_soc_pct=ev.target_soc_pct if ev else self._ev_profile().target_soc_pct,
            ev_departure=ev.departure if ev else None,
            ev_deadline_hard=self._ev_profile().deadline_hard,
            ev_battery_capacity_kwh=self._ev_profile().capacity_kwh,
            ev_charge_efficiency=cfg.ev.charge_efficiency,
            heat_pump_enabled=(
                cfg.heat_pump.enabled
                and self.house.thermal is not None
                and Capability.SET_ON_OFF in hp_caps
            ),
            heat_pump_max_w=cfg.heat_pump.max_power_w,
            heat_pump_min_w=cfg.heat_pump.min_power_w,
            heat_pump_min_run_slots=cfg.heat_pump.min_run_slots,
            heat_pump_min_off_slots=cfg.heat_pump.min_off_slots,
            grid_fuse_a=cfg.grid.fuse_a,
            grid_phases=cfg.grid.phases,
            grid_voltage_v=cfg.grid.voltage_v,
            grid_safety_margin_a=cfg.grid.safety_margin_a,
            max_grid_import_w=cfg.grid.max_import_w,
            max_grid_export_w=cfg.grid.max_export_w,
            allow_export=True,
            allow_curtailment=cfg.optimizer.allow_curtailment and pv_curtail,
            self_consumption_weight_eur_kwh=cfg.optimizer.self_consumption_weight_eur_kwh,
            peak_penalty_eur_kw=cfg.optimizer.peak_penalty_eur_kw,
            comfort_band_c=cfg.heat_pump.comfort_band_c,
            soft_constraint_penalty_eur_kwh=cfg.optimizer.soft_constraint_penalty_eur_kwh,
            time_limit_s=cfg.optimizer.time_limit_s,
            mip_gap=cfg.optimizer.mip_gap,
            use_milp=cfg.optimizer.use_milp,
        )

    @staticmethod
    def _slot_at(plan: Plan, moment: datetime) -> PlanSlot | None:
        return next((slot for slot in plan.slots if slot.start <= moment < slot.end), None)

    async def _dispatch_quarter(self, now: datetime) -> None:
        """Pas het plan voor het nieuwe kwartier toe zonder op de MPC-run te wachten.

        De MPC-lus start niet noodzakelijk op de kwartiergrens. Zonder deze
        dispatcher verloopt de laatste opdracht halverwege het kwartier en gaat
        de batterij enkele minuten op hold voordat de volgende run komt. De
        opdracht forceert de command-gate: een kwartierwissel mag niet door de
        dertigseconden-throttle van een net daarvoor toegepaste MPC-opdracht
        worden tegengehouden.
        """
        if self.config.optimizer.dry_run or self.plan is None:
            return
        quarter = floor_to(now, 15)
        if self._last_dispatch_quarter == quarter:
            return
        slot = self._slot_at(self.plan, now)
        if slot is None:
            return
        self._last_dispatch_quarter = quarter
        await self._apply_slot(self.plan, slot, force=True)

    async def _apply_plan(self, plan: Plan) -> None:
        now = datetime.now(UTC)
        slot = self._slot_at(plan, now) or plan.first_slot
        if slot is None:
            return
        # Een opdracht die over enkele seconden verloopt, alleen nog maar de
        # gate bezet houden, is zinloos; de kwartierdispatcher neemt het over.
        if slot.end - now < timedelta(seconds=max(1.0, self.gate.min_interval_s)):
            return
        await self._apply_slot(plan, slot)

    async def _apply_slot(self, plan: Plan, slot: PlanSlot, *, force: bool = False) -> None:
        now = datetime.now(UTC)
        commands: list[ControlCommand] = []
        if (
            self.config.ev.enabled
            and self.config.ev.mode == "smart"
            and self.house.ev
            and self.house.ev.connected
        ):
            commands.append(
                ControlCommand(
                    asset_id=self.config.ev.asset_id,
                    action=CommandAction.SET_CURRENT,
                    value=round(slot.ev_current_a, 1),
                    source=ControlSource.OPTIMIZER,
                    reason=f"MPC {plan.strategy.value}",
                    created_at=now,
                    valid_until=slot.end,
                )
            )
        if (
            self.config.battery.enabled
            and self.house.battery
            and self.house.battery.online
        ):
            grid_charge_allowed = bool(
                self.config.battery.allow_grid_charge
                and self.config.battery.grid_charge_tax_ack
            )
            local_self_consumption = bool(
                self.config.battery.local_self_consumption
                and slot.grid_export_w <= 1.0
                and slot.curtail_w <= 1.0
                and slot.battery_charge_w <= 1.0
                and slot.ev_power_w <= 1.0
            )
            commands.append(
                ControlCommand(
                    asset_id=self.config.battery.asset_id,
                    action=CommandAction.SET_POWER,
                    value=round(slot.battery_charge_w - slot.battery_discharge_w, 1),
                    mode="self_consumption" if local_self_consumption else "setpoint",
                    source=ControlSource.OPTIMIZER,
                    reason=(
                        f"MPC {plan.strategy.value} · lokaal eigen verbruik"
                        if local_self_consumption
                        else f"MPC {plan.strategy.value}"
                    ),
                    payload={"allow_grid_charge": grid_charge_allowed},
                    created_at=now,
                    valid_until=slot.end,
                )
            )
        hp_caps = self._asset_capabilities(self.config.heat_pump.asset_id)
        if (
            self.config.heat_pump.enabled
            and self.house.thermal
            and Capability.SET_ON_OFF in hp_caps
        ):
            commands.append(
                ControlCommand(
                    asset_id=self.config.heat_pump.asset_id,
                    action=CommandAction.SET_ON_OFF,
                    value=1.0 if slot.hp_on else 0.0,
                    source=ControlSource.OPTIMIZER,
                    reason=f"MPC {plan.strategy.value}",
                    created_at=now,
                    valid_until=slot.end,
                )
            )
        pv_asset = next((asset for asset in self.config.assets if asset.kind is AssetKind.PV_INVERTER), None)
        if pv_asset is not None:
            commands.append(
                ControlCommand(
                    asset_id=pv_asset.id,
                    action=CommandAction.CURTAIL,
                    value=round(slot.curtail_w, 1),
                    source=ControlSource.OPTIMIZER,
                    reason="MPC curtailment" if slot.curtail_w > 0 else "MPC curtailment opheffen",
                    created_at=now,
                )
            )
        for command in commands:
            if not self._command_supported(command):
                continue
            if not self.gate.allow(
                command.asset_id,
                command.action.value,
                float(command.value or 0.0),
                now,
                force=force,
            ):
                continue
            result = await self._apply_control(command)
            try:
                self.store.log_command(command, result)
            except Exception:
                logger.debug("Commando loggen mislukt", exc_info=True)
            if not result.ok:
                self.warnings.append(f"Commando {command.action.value} op {command.asset_id}: {result.message}")

    def _is_battery_group_command(self, command: ControlCommand) -> bool:
        """Alleen planner-/gebruikerscommando's voor de groep, niet de DLB."""
        if command.action is not CommandAction.SET_POWER:
            return False
        if command.source is ControlSource.SAFETY:
            return False
        if command.asset_id != self.config.battery.asset_id:
            return False
        asset = self.config.asset(command.asset_id)
        return (
            asset is not None
            and asset.kind is AssetKind.BATTERY
            and len(self.battery_group.asset_ids) > 1
        )

    async def _apply_control(self, command: ControlCommand) -> CommandResult:
        """Pas een commando toe; batterijgroepen worden eerst verdeeld."""
        if not self._is_battery_group_command(command):
            return await self.adapters.apply(command)
        value = float(command.value or 0.0)
        if command.mode == "self_consumption" or abs(value) < 0.1:
            results = await self.battery_group.release(
                source=command.source,
                reason=command.reason or "batterijgroep 0 W",
                mode=command.mode,
            )
        else:
            results = await self.battery_group.apply_power(
                value,
                states=self.house.assets,
                valid_until=command.valid_until,
                source=command.source,
                reason=command.reason,
                mode=command.mode,
                payload=command.payload,
            )
        if not results:
            return CommandResult(
                asset_id=command.asset_id,
                command_id=command.command_id or "battery-group",
                ok=False,
                message="Geen online batterij met SET_POWER in de groep",
            )
        failed = [result.message for result in results if not result.ok]
        return CommandResult(
            asset_id=command.asset_id,
            command_id=command.command_id or "battery-group",
            ok=any(result.ok for result in results),
            applied=any(result.applied for result in results),
            message=(
                f"Groep: {sum(1 for result in results if result.ok)}/{len(results)} units ok"
                + (f"; {failed[0]}" if failed else "")
            ),
        )

    # -- lussen ---------------------------------------------------------------

    async def _ev_control_loop(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                await self._ev_control_step()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("EV-regellus fout")
                self._ev_status_reason = "regelfout"
            interval = max(2.0, float(self.config.ev.control_interval_s))
            elapsed = time.monotonic() - started
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=max(0.5, interval - elapsed))

    def _zero_export_applicable(self) -> bool:
        cfg = self.config.battery
        if not cfg.zero_export_enabled or not cfg.enabled:
            return False
        if cfg.grid_control != "hems":
            return False
        asset = self.config.asset(cfg.asset_id)
        adapter = (
            next((item for item in self.config.adapters if item.id == asset.adapter), None)
            if asset is not None
            else None
        )
        return not (
            adapter is not None
            and adapter.type == "deye"
            and cfg.local_self_consumption
        )

    def _sync_zero_export_task(self) -> None:
        if not self._running or self._stop.is_set():
            return
        if not self._zero_export_applicable():
            task = self._zero_export_task
            self._zero_export_task = None
            if task is not None and not task.done():
                task.cancel()
            return
        if self._zero_export_task is None or self._zero_export_task.done():
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return
            self._zero_export_task = asyncio.create_task(
                self._zero_export_loop(), name="hems-zero-export"
            )
            self._zero_export_task.add_done_callback(self._task_done)

    async def set_battery_manual(self, mode: str) -> str:
        if mode not in {"auto", "charge", "discharge"}:
            raise ValueError("Onbekende handmatige batterijmodus")
        self.manual_battery_mode = mode
        task = self._manual_battery_task
        self._manual_battery_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.gather(task, return_exceptions=True)
        if mode == "auto":
            # Laat de volgende planstap/het volgende kwartier weer leidend zijn.
            asset = self.config.battery.asset_id
            if Capability.SET_POWER in self._asset_capabilities(asset):
                with contextlib.suppress(Exception):
                    await self._apply_control(
                        ControlCommand(
                            asset_id=asset,
                            action=CommandAction.SET_POWER,
                            value=0.0,
                            source=ControlSource.USER,
                            reason="Handmatige batterijmodus uit",
                        )
                    )
            return mode
        if not self.config.battery.enabled:
            raise ValueError("Batterij is niet ingeschakeld")
        if Capability.SET_POWER not in self._asset_capabilities(self.config.battery.asset_id):
            raise ValueError("Batterijbesturing is niet beschikbaar")
        self._manual_battery_task = asyncio.create_task(
            self._manual_battery_loop(), name="hems-manual-battery"
        )
        self._manual_battery_task.add_done_callback(self._task_done)
        return mode

    async def _manual_battery_loop(self) -> None:
        while not self._stop.is_set() and self.manual_battery_mode != "auto":
            try:
                await self._manual_battery_step()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Handmatige batterijmodus fout")
                self.warnings.append("Handmatige batterijmodus fout; zie logboek.")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=5.0)

    async def _manual_battery_step(self) -> None:
        mode = self.manual_battery_mode
        if mode == "auto" or self.settings.safe_mode or self.config.optimizer.dry_run:
            return
        battery = self.house.battery
        if battery is None or not battery.online:
            return
        if self.safety_status.dlb_active:
            return
        cfg = self.config.battery
        soc = float(battery.soc_pct)
        if mode == "charge" and soc >= float(cfg.max_soc_pct) - 0.5:
            await self.set_battery_manual("auto")
            self.warnings.append("Handmatig laden gestopt: max. SOC bereikt.")
            return
        if mode == "discharge" and soc <= max(float(cfg.reserve_soc_pct), float(cfg.min_soc_pct)) + 0.5:
            await self.set_battery_manual("auto")
            self.warnings.append("Handmatig ontladen gestopt: reserve-SOC bereikt.")
            return
        target = float(cfg.max_charge_w) if mode == "charge" else -float(cfg.max_discharge_w)
        now = datetime.now(UTC)
        command = ControlCommand(
            asset_id=cfg.asset_id,
            action=CommandAction.SET_POWER,
            value=round(target, 1),
            source=ControlSource.USER,
            reason="Handmatig laden" if mode == "charge" else "Handmatig ontladen",
            payload={"allow_grid_charge": mode == "charge"},
            created_at=now,
            valid_until=now + timedelta(seconds=15),
        )
        await self._apply_control(command)

    async def _zero_export_loop(self) -> None:
        while not self._stop.is_set():
            if not self._zero_export_applicable():
                break
            started = time.monotonic()
            try:
                await self._zero_export_step()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Zero-exportregellus fout")
            interval = max(1.0, float(self.config.battery.zero_export_interval_s))
            elapsed = time.monotonic() - started
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=max(0.5, interval - elapsed))

    @staticmethod
    def _meter_phase_power(meter: Any) -> dict[int, float]:
        """Fasevermogen uit de P1-meting; fallback via stroom maal spanning."""
        extra = getattr(meter, "extra", None) or {}
        values: dict[int, float] = {}
        for phase in (1, 2, 3):
            raw = extra.get(f"power_l{phase}_w")
            if raw is not None:
                with contextlib.suppress(TypeError, ValueError):
                    values[phase] = float(raw)
        if values:
            return values
        total = float(getattr(meter, "net_power_w", 0.0) or 0.0)
        sign = 1.0 if total >= 0 else -1.0
        currents = meter.per_phase_current() if hasattr(meter, "per_phase_current") else []
        for index, current in enumerate(currents, start=1):
            voltage = float(getattr(meter, f"voltage_l{index}_v", 230.0) or 230.0)
            values[index] = sign * abs(float(current)) * voltage
        return values

    async def _zero_export_phase_step(
        self,
        cfg: Any,
        slot: Any,
        plan_power_w: float,
    ) -> bool:
        """Per-fase zero-export voor meerdere units op verschillende fasen."""
        units = self.battery_group.units(self.house.assets)
        phased = [unit for unit in units if unit.phase in (1, 2, 3)]
        if not phased:
            return False
        phase_power = self._meter_phase_power(self.house.meter)
        if not phase_power:
            return False
        total_weight = sum(
            max(unit.max_charge_w, unit.max_discharge_w) for unit in phased
        ) or 1.0
        targets: dict[str, float] = {}
        for phase in (1, 2, 3):
            phase_units = [unit for unit in phased if unit.phase == phase]
            if not phase_units:
                continue
            weight = (
                sum(max(unit.max_charge_w, unit.max_discharge_w) for unit in phase_units)
                / total_weight
            )
            plan_phase = float(plan_power_w) * weight
            net = float(phase_power.get(phase, 0.0))
            target = plan_phase - net * float(cfg.zero_export_gain)
            max_charge = sum(unit.max_charge_w for unit in phase_units if unit.online)
            max_discharge = sum(unit.max_discharge_w for unit in phase_units if unit.online)
            target = max(-max_discharge, min(max_charge, target))
            soc_weight = sum(unit.capacity_kwh for unit in phase_units) or 1.0
            soc = sum(unit.soc_pct * unit.capacity_kwh for unit in phase_units) / soc_weight
            if target > 0 and soc >= float(cfg.max_soc_pct) - 0.5:
                target = 0.0
            if target < 0 and soc <= max(float(cfg.min_soc_pct), float(cfg.reserve_soc_pct)) + 0.5:
                target = 0.0
            if abs(target) < float(cfg.zero_export_deadband_w):
                target = 0.0
            if abs(target - self._zero_export_phase_last.get(phase, 0.0)) < 25.0:
                continue
            split = split_power(self.config, phase_units, target)
            if split:
                targets.update(split)
                self._zero_export_phase_last[phase] = target
        if not targets:
            return True
        now = datetime.now(UTC)
        results = await self.battery_group.apply_targets(
            targets,
            valid_until=now + timedelta(seconds=max(10.0, 3.0 * float(cfg.zero_export_interval_s))),
            source=ControlSource.OPTIMIZER,
            reason="Zero-export per fase",
        )
        if any(result.ok for result in results):
            return True
        self.warnings.append("Zero-export per fase mislukt")
        return True

    async def _zero_export_step(self) -> None:
        cfg = self.config.battery
        if not cfg.zero_export_enabled or self.config.optimizer.dry_run:
            return
        if self.manual_battery_mode != "auto":
            return
        if not cfg.enabled or Capability.SET_POWER not in self._asset_capabilities(cfg.asset_id):
            return
        battery = self.house.battery
        if battery is None or not battery.online or self.house.meter is None:
            return
        if self.safety_status.dlb_active:
            return
        asset = self.config.asset(cfg.asset_id)
        adapter = next((item for item in self.config.adapters if item.id == asset.adapter), None) if asset else None
        if adapter is not None and adapter.type == "deye" and cfg.local_self_consumption:
            return
        slot = self._slot_at(self.plan, datetime.now(UTC)) if self.plan is not None else None
        if slot is None:
            return
        plan_power = float(slot.battery_charge_w) - float(slot.battery_discharge_w)
        if (
            cfg.zero_export_per_phase
            and len(self.battery_group.asset_ids) > 1
            and self.house.meter is not None
            and int(self.house.meter.phases) > 1
            and float(slot.grid_export_w) <= 50.0
            and float(slot.battery_charge_w) <= 50.0
        ):
            handled = await self._zero_export_phase_step(cfg, slot, plan_power)
            if handled:
                return
        decision = self.battery_zero_export.decide(
            enabled=True,
            net_power_w=float(self.house.meter.net_power_w),
            plan_power_w=float(slot.battery_charge_w) - float(slot.battery_discharge_w),
            soc_pct=float(battery.soc_pct),
            reserve_pct=float(cfg.reserve_soc_pct),
            min_soc_pct=float(cfg.min_soc_pct),
            max_soc_pct=float(cfg.max_soc_pct),
            max_charge_w=float(cfg.max_charge_w),
            max_discharge_w=float(cfg.max_discharge_w),
            deadband_w=float(cfg.zero_export_deadband_w),
            gain=float(cfg.zero_export_gain),
            export_planned=float(slot.grid_export_w) > 50.0,
            charge_planned=float(slot.battery_charge_w) > 50.0,
        )
        if decision is None:
            return
        if abs(decision.power_w - self._zero_export_last) < 25.0:
            return
        now = datetime.now(UTC)
        command = ControlCommand(
            asset_id=cfg.asset_id,
            action=CommandAction.SET_POWER,
            value=round(decision.power_w, 1),
            source=ControlSource.OPTIMIZER,
            reason=f"Zero-export: {decision.reason}",
            created_at=now,
            valid_until=now + timedelta(seconds=max(10.0, 3.0 * cfg.zero_export_interval_s)),
        )
        result = await self._apply_control(command)
        with contextlib.suppress(Exception):
            self.store.log_command(command, result)
        if result.ok:
            self._zero_export_last = decision.power_w
        else:
            self.warnings.append(f"Zero-exportcommando mislukt: {result.message}")

    async def _soc_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.vehicle_soc.refresh(self.config, self._ev_profile())
                plugs = await self.vehicle_soc.refresh_plugs(self.config)
                plugged = next((vehicle_id for vehicle_id, on in plugs.items() if on), None)
                if plugged and plugged != self._ev_profile().id:
                    self._active_vehicle_override = plugged
                    await self.vehicle_soc.refresh(
                        self.config, self.config.ev.profile(plugged), force=True
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Auto-SoC verversen mislukt")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=30.0)

    async def _ev_control_step(self) -> None:
        if not self.config.ev.enabled:
            return
        if self.config.optimizer.dry_run:
            self._ev_status_reason = "dry-run"
            return
        mode = self.config.ev.mode
        if mode == "smart":
            self._ev_policy.reset()
            self._ev_status_reason = "planning"
            if self._ev_last_current > 0.0:
                await self._apply_ev_current(0.0, "overdracht aan planner", mode)
            return
        if Capability.SET_CURRENT not in self._asset_capabilities(self.config.ev.asset_id):
            self._ev_status_reason = "laadpaal ondersteunt geen stroomsturing"
            return
        ev_state = self.house.ev
        if (
            self.config.ev.auto_phases
            and mode in ("pv", "min_pv", "fast")
            and ev_state is not None
            and ev_state.connected
            and not self.safety_status.dlb_active
            and Capability.SET_PHASE_MODE in self._asset_capabilities(self.config.ev.asset_id)
        ):
            surplus = self._ev_policy.surplus_w(self.config, self.house)
            wanted = desired_phases(
                mode,
                surplus,
                self.config.ev.min_current_a,
                self.config.ev.voltage_v,
                ev_state.phases or self.config.ev.phases,
            )
            if wanted != ev_state.phases and time.monotonic() - self._ev_phase_switch_at > 12.0:
                await self._switch_ev_phases(wanted, mode)
                return
        if self.safety_status.dlb_active:
            decision = EvDecision(0.0, "DLB actief")
        else:
            decision = self._ev_policy.decide(
                config=self.config, house=self.house, ev=self.house.ev
            )
        self._ev_status_reason = decision.reason
        changed = abs(decision.current_a - self._ev_last_current) >= 0.4
        if not changed and not (decision.current_a <= 0.0 < self._ev_last_current):
            return
        await self._apply_ev_current(decision.current_a, decision.reason, mode)

    async def _switch_ev_phases(self, phases: int, mode: str) -> None:
        phases = 3 if phases >= 3 else 1
        await self._apply_ev_current(0.0, f"fasewissel naar {phases}-fase", mode)
        self._ev_last_current = 0.0
        await asyncio.sleep(2.0)
        command = ControlCommand(
            asset_id=self.config.ev.asset_id,
            action=CommandAction.SET_PHASE_MODE,
            value=float(phases),
            source=ControlSource.OPTIMIZER,
            reason=f"EV fasewissel naar {phases}-fase",
            created_at=datetime.now(UTC),
        )
        result = await self.adapters.apply(command)
        with contextlib.suppress(Exception):
            self.store.log_command(command, result)
        await asyncio.sleep(2.0)
        self._ev_phase_switch_at = time.monotonic()
        if result.ok:
            self._ev_status_reason = f"Fasewissel naar {phases}-fase"
        else:
            self._ev_status_reason = f"Fasewissel mislukt: {result.message}"

    async def _apply_ev_current(self, current_a: float, reason: str, mode: str) -> None:
        now = datetime.now(UTC)
        command = ControlCommand(
            asset_id=self.config.ev.asset_id,
            action=CommandAction.SET_CURRENT,
            value=round(current_a, 1),
            source=ControlSource.OPTIMIZER,
            reason=f"EV {mode}: {reason}",
            created_at=now,
            valid_until=now + timedelta(seconds=max(15.0, 3.0 * self.config.ev.control_interval_s)),
        )
        result = await self.adapters.apply(command)
        if result.ok:
            self._ev_last_current = current_a
        with contextlib.suppress(Exception):
            self.store.log_command(command, result)
        if not result.ok:
            self.warnings.append(f"EV-commando mislukt: {result.message}")

    async def _safety_loop(self) -> None:
        interval = max(0.5, self.config.safety.interval_s)
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                await self.refresh_house()
                now = datetime.now(UTC)
                await self._dispatch_quarter(now)
                ev = self.house.ev
                status, commands = self.safety.evaluate(
                    self.house.meter, ev, self.plan, self.house.assets, now
                )
                for command in commands:
                    if not self._command_supported(command):
                        continue
                    urgent = command.reason.startswith(("DLB: hoofdzekering", "DLB: niet-kritieke", "DLB: batterij"))
                    if not urgent and not self.gate.allow(
                        command.asset_id,
                        command.action.value,
                        float(command.value or 0.0),
                        now,
                    ):
                        continue
                    command.command_id = f"safe-{int(now.timestamp())}-{command.asset_id}"
                    result = await self.adapters.apply(command)
                    with contextlib.suppress(Exception):
                        self.store.log_command(command, result)
                self.safety_status = status
                self._last_safety_at = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Veiligheidslus fout")
                self.warnings.append("Veiligheidslus fout; zie logboek.")
            elapsed = time.monotonic() - started
            await asyncio.sleep(max(0.1, interval - elapsed))

    async def _wait_for_devices(self, timeout_s: float = 30.0) -> None:
        """Wacht na een herstart tot de eerste nuttige meting binnen is."""
        if not self.config.assets:
            return
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.house.meter is not None:
                battery_ok = not self.config.battery.enabled or (
                    self.house.battery is not None
                    and self.house.battery.online
                    and Capability.SET_POWER
                    in self._asset_capabilities(self.config.battery.asset_id)
                )
                if battery_ok:
                    return
            await asyncio.sleep(1.0)
            await self.refresh_house(force=True)
        self.warnings.append(
            "Apparaten waren bij de start nog niet online; de planning volgt zodra ze meten."
        )

    async def _mpc_loop(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            plan = None
            try:
                # Day-aheadprijzen komen gedurende de middag binnen. Ververs
                # daarom regelmatig, ook zonder nieuwe MPC-run of herstart.
                if time.monotonic() - self._last_price_refresh >= 300.0:
                    await self.refresh_prices()
                    self._last_price_refresh = time.monotonic()
                await self.refresh_house(force=True)
                plan = await self.run_optimizer()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("MPC-lus fout")
                self.warnings.append("MPC-lus fout; zie logboek.")
            elapsed = time.monotonic() - started
            wait = max(10.0, self.config.optimizer.interval_s - elapsed)
            if plan is None or not plan.feasible:
                wait = min(60.0, wait)
            if self.config.battery.enabled and (
                self._battery_plan_missing
                or Capability.SET_POWER
                not in self._asset_capabilities(self.config.battery.asset_id)
            ):
                wait = min(60.0, wait)
            if any(getattr(slot.source, "value", slot.source) == "fallback" for slot in self.prices.slots):
                wait = min(wait, 300.0)
            self._next_mpc_at = datetime.now(UTC) + timedelta(seconds=wait)
            self.optimizer_status.next_run = self._next_mpc_at
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=wait)

    async def _ledger_loop(self) -> None:
        while not self._stop.is_set():
            try:
                now = datetime.now(UTC)
                await self.refresh_house()
                if time.monotonic() - self._last_sample >= max(10, self.config.ledger.sample_interval_s):
                    self.ledger.record_snapshot(self.house.meter, self.house.assets)
                    self._last_sample = time.monotonic()
                for adapter in self.adapters.adapters.values():
                    for event in adapter.drain_events():
                        self._handle_event(event)
                self.ledger.finalize(now)
                self._refresh_active_sessions()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Grootboeklus fout")
                self.warnings.append("Grootboeklus fout; zie logboek.")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=10.0)

    def _refresh_active_sessions(self) -> None:
        """Werk de kostprijs van actieve sessies periodiek bij.

        Een sessie wordt pas bij loskoppelen afgerond, maar de gebruiker wil
        tijdens het laden al kosten en vergoeding zien.
        """
        if time.monotonic() - self._last_active_session_refresh < 60.0:
            return
        self._last_active_session_refresh = time.monotonic()
        for session in self.store.active_ev_sessions():
            if session.energy_kwh <= 0.0:
                continue
            with contextlib.suppress(Exception):
                self.ledger.ev_costs.finalize_session(session.session_id)

    def _handle_event(self, event: AdapterEvent) -> None:
        try:
            self.ledger.handle_event(event)
        except Exception:
            logger.exception("EV-event verwerken mislukt: %s", event.kind)

    async def _discovery_loop(self) -> None:
        # Achtergronddetectie: nooit automatisch een veiligheidskritieke meter
        # koppelen; de UI toont het resultaat en de gebruiker bevestigt.
        while not self._stop.is_set():
            try:
                await self.discovery.scan(timeout_s=3.0)
                self.discovered_at = self.discovery.scanned_at
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Achtergronddiscovery mislukt")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=300.0)

    async def scan_discovery(self, subnet: str | None = None) -> list[dict[str, object]]:
        await self.discovery.scan(subnet=subnet, timeout_s=4.0)
        self.discovered_at = self.discovery.scanned_at
        return [device.model_dump(mode="json") for device in self.discovery.results]

    async def _watchdog_loop(self) -> None:
        while not self._stop.is_set():
            try:
                should_trigger, status = self.deadman.check()
                safety_age = (
                    time.monotonic() - self._last_safety_at if self._last_safety_at is not None else float("inf")
                )
                safety_limit = max(30.0, self.config.safety.interval_s * 10)
                if safety_age > safety_limit:
                    should_trigger = True
                    status = status.model_copy(
                        update={
                            "ok": False,
                            "triggered": True,
                            "reason": f"veiligheidslus {safety_age:.0f} s stil",
                        }
                    )
                self.watchdog_status = status
                if should_trigger:
                    self._safe_applied = True
                    self.plan = None
                    results = await self.adapters.safe_defaults()
                    self.warnings.append("Dead-man geactiveerd: veilige standen toegepast.")
                    logger.error("Dead-man: %s resultaten", [result.message for result in results])
                elif not status.triggered and self._safe_applied:
                    self._safe_applied = False
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Watchdog fout")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=5.0)

    # -- status en configuratie ----------------------------------------------

    def _battery_control_status(self) -> dict[str, Any] | None:
        for adapter in self.adapters.adapters.values():
            if adapter.type != "deye":
                continue
            control_status = getattr(adapter, "control_status", None)
            if callable(control_status):
                with contextlib.suppress(Exception):
                    return control_status()
        return None

    def status(self) -> RuntimeStatus:
        self.warnings = self.warnings[-200:]
        warnings: list[str] = []
        for warning in (self.warnings + self._adapter_warnings)[-25:]:
            if warning not in warnings:
                warnings.append(warning)
        target_info = self._battery_target_info
        if target_info is not None:
            try:
                target_end = ensure_utc(datetime.fromisoformat(str(target_info.get("end"))))
                if target_end <= datetime.now(UTC):
                    target_info = None
            except (TypeError, ValueError):
                target_info = None
        return RuntimeStatus(
            started_at=self.started_at,
            now=datetime.now(UTC),
            setup_required=not self.config.setup_completed,
            mode=self.mode,
            demo=self.demo,
            safe_mode=self.settings.safe_mode,
            battery_manual=self.manual_battery_mode,
            strategy=self.config.optimizer.strategy,
            house=self.house,
            optimizer=self.optimizer_status,
            safety=self.safety_status,
            watchdog=self.watchdog_status,
            adapters=self.adapters.health_map(),
            battery_target=target_info,
            vehicle_soc=self.vehicle_soc.state.as_dict(),
            battery_control=self._battery_control_status(),
            active_vehicle=self._ev_profile().id,
            warnings=warnings,
            version=VERSION,
        )

    def latest_plan(self) -> Plan | None:
        if self.plan is not None:
            return self.plan
        return self.store.latest_plan()

    def update_config(self, config: HemsConfig) -> bool:
        """Pas niet-adapterinstellingen live toe. Retourneert True als herstart nodig is."""
        old_adapters = [
            (adapter.id, adapter.type, adapter.enabled, repr(sorted(adapter.options.items())))
            for adapter in self.config.adapters
        ]
        old_assets = [(asset.id, asset.adapter, asset.kind) for asset in self.config.assets]
        new_adapters = [
            (adapter.id, adapter.type, adapter.enabled, repr(sorted(adapter.options.items())))
            for adapter in config.adapters
        ]
        new_assets = [(asset.id, asset.adapter, asset.kind) for asset in config.assets]
        restart = old_adapters != new_adapters or old_assets != new_assets
        self.config = config
        self.battery_group.config = config
        self.tz = ZoneInfo(config.site.timezone or DEFAULT_TZ.key)
        self.price_service = PriceService(config, self.tz)
        self.forecast_service = ForecastService(config, self.store)
        self.safety = SafetyController(config)
        self.gate = CommandGate(config.safety.write_throttle_s)
        self.ledger.config = config
        self.ledger.ev_costs.config = config
        self.restart_required = restart
        self._sync_zero_export_task()
        return restart

    async def apply_config(self, config: HemsConfig) -> bool:
        """Pas configuratie live toe en herlaad adapters zonder app-herstart."""
        needs_reload = self.update_config(config)
        if not needs_reload:
            return False
        try:
            await self.adapters.safe_defaults()
        except Exception as exc:
            self.warnings.append(f"Veilige stand voor adapterherlaad mislukt: {exc}")
        async with self._read_lock:
            errors = await self.adapters.reload(config)
        self.warnings.extend(errors)
        self.restart_required = False
        self.deadman.touch()
        self._last_house_read = 0.0
        try:
            await self.refresh_house(force=True)
        except Exception as exc:
            self.warnings.append(f"Huistoestand na adapterherlaad mislukt: {exc}")
        return False


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
