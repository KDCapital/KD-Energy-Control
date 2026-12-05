"""Canonieke domeinmodellen — geen I/O, geen netwerk, geen database.

Alle bedragen zijn euro's, alle energiedebieten kWh, alle vermogens watt en alle
tijdstempels UTC. Een positief vermogen betekent verbruik/inkoop; een negatief
vermogen betekent opwek/levering. Voor de batterij geldt: positief = laden,
negatief = ontladen. Dit is de enige conventie in de hele codebase.
"""

from __future__ import annotations

import itertools
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

from .timeutil import UTC, ensure_utc


class DomainModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, str_strip_whitespace=True)


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class AssetKind(StrEnum):
    GRID_METER = "grid_meter"
    PV_INVERTER = "pv_inverter"
    BATTERY = "battery"
    EV_CHARGER = "ev_charger"
    HEAT_PUMP = "heat_pump"
    SMART_PLUG = "smart_plug"
    BASELOAD = "baseload"
    WEATHER = "weather"


class Capability(StrEnum):
    MEASURE_POWER = "measure_power"
    MEASURE_ENERGY = "measure_energy"
    MEASURE_PHASES = "measure_phases"
    READ_SOC = "read_soc"
    SET_POWER = "set_power"
    SET_CURRENT = "set_current"
    SET_ON_OFF = "set_on_off"
    SET_CHARGING_PROFILE = "set_charging_profile"
    SET_SOC_TARGET = "set_soc_target"
    SET_PHASE_MODE = "set_phase_mode"
    CURTAIL = "curtail"
    SG_READY = "sg_ready"
    READ_TEMPERATURE = "read_temperature"
    RFID = "rfid"
    MID_METER = "mid_meter"


class CommandAction(StrEnum):
    SET_POWER = "set_power"
    SET_CURRENT = "set_current"
    SET_ON_OFF = "set_on_off"
    SET_CHARGING_PROFILE = "set_charging_profile"
    SET_SOC_TARGET = "set_soc_target"
    SET_PHASE_MODE = "set_phase_mode"
    CURTAIL = "curtail"
    SG_READY = "sg_ready"
    NOOP = "noop"


class StrategyName(StrEnum):
    COST_MINIMIZATION = "cost_minimization"
    MAX_SELF_CONSUMPTION = "max_self_consumption"
    PEAK_GUARD = "peak_guard"
    COMFORT = "comfort"


class ContractType(StrEnum):
    DYNAMIC_QUARTER = "dynamic_quarter"
    DYNAMIC_HOUR = "dynamic_hour"
    FIXED = "fixed"
    VARIABLE = "variable"


class PriceSource(StrEnum):
    EPEXPRIJZEN = "epexprijzen"
    MANUAL = "manual"
    FALLBACK = "fallback"


class AllocationRule(StrEnum):
    PROPORTIONAL = "proportional"
    PRIORITY = "priority"


class EnergyOrigin(StrEnum):
    GRID = "grid"
    SOLAR = "solar"
    BATTERY = "battery"
    UNKNOWN = "unknown"


class SessionStatus(StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    ERROR = "error"


class DeviceHealth(StrEnum):
    ONLINE = "online"
    DEGRADED = "degraded"
    OFFLINE = "offline"
    UNKNOWN = "unknown"


class ControlSource(StrEnum):
    OPTIMIZER = "optimizer"
    SAFETY = "safety"
    USER = "user"
    DEADMAN = "deadman"
    ADAPTER = "adapter"


class PlanReason(StrEnum):
    PRICE = "price"
    SELF_CONSUMPTION = "self_consumption"
    PEAK = "peak"
    COMFORT = "comfort"
    RESERVE = "reserve"
    IDLE = "idle"
    CURTAIL = "curtail"
    GRID_CHARGE = "grid_charge"


# ---------------------------------------------------------------------------
# Tijd en prijzen
# ---------------------------------------------------------------------------


class TimeSlot(DomainModel):
    start: datetime
    end: datetime

    @field_validator("start", "end")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _ordered(self) -> TimeSlot:
        if self.end <= self.start:
            raise ValueError("einde moet na start liggen")
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def duration_h(self) -> float:
        return (self.end - self.start).total_seconds() / 3600.0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def duration_min(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)


class PriceSlot(TimeSlot):
    """Marginale prijs voor één kwartier of uur.

    ``import_eur_kwh`` is inclusief energiebelasting, btw, inkoopopslag en
    terugleverkosten-vrij; ``export_eur_kwh`` is wat de gebruiker netto ontvangt
    bij teruglevering (na terugleverkosten). Beide zijn de prijzen die de
    optimizer daadwerkelijk als marge voelt.
    """

    import_eur_kwh: float
    export_eur_kwh: float
    market_eur_kwh: float | None = None
    components: dict[str, float] = Field(default_factory=dict)
    source: PriceSource = PriceSource.MANUAL
    saldering: bool = False
    confidence: float = 1.0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def spread_eur_kwh(self) -> float:
        return self.import_eur_kwh - self.export_eur_kwh

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_negative(self) -> bool:
        return self.import_eur_kwh < 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def import_ct_kwh(self) -> float:
        return self.import_eur_kwh * 100.0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def export_ct_kwh(self) -> float:
        return self.export_eur_kwh * 100.0


class PriceSeries(DomainModel):
    slots: list[PriceSlot]
    source: PriceSource = PriceSource.MANUAL
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    currency: str = "EUR"
    warnings: list[str] = Field(default_factory=list)

    @field_validator("slots")
    @classmethod
    def _sorted(cls, slots: list[PriceSlot]) -> list[PriceSlot]:
        ordered = sorted(slots, key=lambda s: s.start)
        for previous, current in itertools.pairwise(ordered):
            if previous.end > current.start:
                raise ValueError("prijsslots overlappen")
        return ordered

    @field_validator("generated_at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    def at(self, moment: datetime) -> PriceSlot | None:
        target = ensure_utc(moment)
        for slot in self.slots:
            if slot.start <= target < slot.end:
                return slot
        return None

    def between(self, start: datetime, end: datetime) -> list[PriceSlot]:
        lo, hi = ensure_utc(start), ensure_utc(end)
        return [slot for slot in self.slots if slot.start < hi and slot.end > lo]

    def values_for(self, starts: list[datetime]) -> list[PriceSlot]:
        index = {slot.start: slot for slot in self.slots}
        missing = [start for start in starts if start not in index]
        if missing:
            raise ValueError(f"geen prijs voor {len(missing)} tijdstempels, o.a. {missing[0]}")
        return [index[start] for start in starts]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def negative_slots(self) -> int:
        return sum(1 for slot in self.slots if slot.import_eur_kwh < 0)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def average_import(self) -> float:
        if not self.slots:
            return 0.0
        total_h = sum(slot.duration_h for slot in self.slots)
        return sum(slot.import_eur_kwh * slot.duration_h for slot in self.slots) / total_h if total_h else 0.0


class TaxTable(DomainModel):
    year: int
    vat_pct: float
    energy_tax_electricity_incl_vat: float
    energy_tax_gas_incl_vat: float
    saldering_ends_on: datetime = datetime(2026, 12, 31, 23, 0, tzinfo=UTC)
    export_min_pct_of_supply: float = 0.5
    source: str = "Belastingplan"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def vat_factor(self) -> float:
        return 1.0 + self.vat_pct / 100.0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def energy_tax_electricity_excl_vat(self) -> float:
        return self.energy_tax_electricity_incl_vat / self.vat_factor

    @computed_field  # type: ignore[prop-decorator]
    @property
    def energy_tax_gas_excl_vat(self) -> float:
        return self.energy_tax_gas_incl_vat / self.vat_factor


class CapacityTariff(DomainModel):
    operator: str
    year: int
    light_connection_eur_year_excl_vat: float
    heavy_connection_eur_year_excl_vat: float
    note: str = ""


# ---------------------------------------------------------------------------
# Meter, apparaten en besturing
# ---------------------------------------------------------------------------


class MeterReading(DomainModel):
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    power_import_w: float = 0.0
    power_export_w: float = 0.0
    current_l1_a: float = 0.0
    current_l2_a: float = 0.0
    current_l3_a: float = 0.0
    voltage_l1_v: float = 230.0
    voltage_l2_v: float = 230.0
    voltage_l3_v: float = 230.0
    import_energy_kwh: float | None = None
    export_energy_kwh: float | None = None
    gas_m3: float | None = None
    tariff_indicator: int | None = None
    phases: int = 3
    source: str = "unknown"
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("ts")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def net_power_w(self) -> float:
        return self.power_import_w - self.power_export_w

    @computed_field  # type: ignore[prop-decorator]
    @property
    def max_current_a(self) -> float:
        return max(self.current_l1_a, self.current_l2_a, self.current_l3_a)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_current_a(self) -> float:
        return self.current_l1_a + self.current_l2_a + self.current_l3_a

    def per_phase_current(self) -> list[float]:
        values = [self.current_l1_a, self.current_l2_a, self.current_l3_a]
        return values[: self.phases]


class AssetLimits(DomainModel):
    max_power_w: float | None = None
    min_power_w: float | None = None
    min_current_a: float | None = None
    max_current_a: float | None = None
    phases: int = 1
    voltage_v: float = 230.0
    capacity_kwh: float | None = None
    max_charge_w: float | None = None
    max_discharge_w: float | None = None
    efficiency: float = 0.95
    min_soc_pct: float = 5.0
    max_soc_pct: float = 100.0
    min_run_time_s: int = 0
    min_off_time_s: int = 0


class AssetConfig(DomainModel):
    id: str
    name: str
    kind: AssetKind
    adapter: str
    enabled: bool = True
    capabilities: list[Capability] = Field(default_factory=list)
    limits: AssetLimits = Field(default_factory=AssetLimits)
    priority: int = 50
    options: dict[str, Any] = Field(default_factory=dict)
    brand: str = ""
    model: str = ""
    #: Fase waarop dit enkelfase-apparaat is aangesloten (1, 2 of 3).
    #: ``None`` betekent: onbekend of symmetrisch over alle fasen.
    phase: int | None = None

    @field_validator("id")
    @classmethod
    def _identifier(cls, value: str) -> str:
        cleaned = value.strip().lower().replace(" ", "_")
        if not cleaned or not all(character.isalnum() or character in "_-." for character in cleaned):
            raise ValueError("ongeldige asset-id")
        return cleaned

    @field_validator("phase")
    @classmethod
    def _phase(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if not 1 <= int(value) <= 3:
            raise ValueError("fase moet 1, 2 of 3 zijn")
        return int(value)


class AssetState(DomainModel):
    asset_id: str
    kind: AssetKind
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    online: bool = True
    power_w: float = 0.0
    soc_pct: float | None = None
    energy_kwh: float | None = None
    temperature_c: float | None = None
    current_a: float | None = None
    phases: int | None = None
    #: Fase voor enkelfase-apparaten; ``None`` bij symmetrisch/onbekend.
    phase: int | None = None
    health: DeviceHealth = DeviceHealth.UNKNOWN
    detail: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("ts")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class ControlCommand(DomainModel):
    asset_id: str
    action: CommandAction
    value: float | None = None
    mode: Literal["setpoint", "self_consumption"] = "setpoint"
    payload: dict[str, Any] = Field(default_factory=dict)
    source: ControlSource = ControlSource.OPTIMIZER
    reason: str = ""
    valid_until: datetime | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    command_id: str = ""

    @field_validator("created_at", "valid_until")
    @classmethod
    def _utc_optional(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None


class CommandResult(DomainModel):
    asset_id: str
    command_id: str
    ok: bool
    applied: bool = False
    message: str = ""
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))


# ---------------------------------------------------------------------------
# Voorspellingen en toestand
# ---------------------------------------------------------------------------


class ForecastPoint(DomainModel):
    ts: datetime
    value: float

    @field_validator("ts")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class ForecastSeries(DomainModel):
    kind: Literal["pv", "baseload", "temperature", "irradiance", "thermal", "gas"]
    points: list[ForecastPoint] = Field(default_factory=list)
    source: str = "unknown"
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    unit: str = "W"
    quality: float = 0.5
    warnings: list[str] = Field(default_factory=list)

    @field_validator("generated_at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    def at(self, moment: datetime) -> float | None:
        target = ensure_utc(moment)
        for point in self.points:
            if point.ts == target:
                return point.value
        return None

    def values_for(self, starts: list[datetime], default: float = 0.0) -> list[float]:
        lookup = {point.ts: point.value for point in self.points}
        return [lookup.get(start, default) for start in starts]


class BatteryState(DomainModel):
    asset_id: str = "battery"
    soc_pct: float = 50.0
    capacity_kwh: float = 10.0
    power_w: float = 0.0
    temperature_c: float | None = None
    online: bool = True
    reserve_soc_pct: float = 10.0
    max_charge_w: float = 5000.0
    max_discharge_w: float = 5000.0
    efficiency: float = 0.95
    cycles_total: float = 0.0


class EvState(DomainModel):
    asset_id: str = "ev_charger"
    connected: bool = False
    charging: bool = False
    soc_pct: float | None = None
    target_soc_pct: float = 80.0
    battery_capacity_kwh: float = 60.0
    departure: datetime | None = None
    deadline_hard: bool = True
    energy_needed_kwh: float | None = None
    power_w: float = 0.0
    current_a: float = 0.0
    phases: int = 3
    vehicle: str = ""
    tag: str = ""
    session_id: str | None = None
    mode: str = "smart"
    status_reason: str = ""
    soc_source: str = "charger"
    soc_updated_at: datetime | None = None
    soc_stale: bool = False
    range_km: float | None = None

    @field_validator("departure")
    @classmethod
    def _utc_optional(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None

    @model_validator(mode="after")
    def _derive_energy(self) -> EvState:
        if self.energy_needed_kwh is None and self.soc_pct is not None:
            delta = max(0.0, (self.target_soc_pct - self.soc_pct) / 100.0)
            self.energy_needed_kwh = round(delta * self.battery_capacity_kwh, 3)
        return self


class ThermalState(DomainModel):
    asset_id: str = "heat_pump"
    buffer_temp_c: float | None = None
    dhw_temp_c: float | None = None
    indoor_temp_c: float | None = None
    outdoor_temp_c: float | None = None
    setpoint_c: float = 20.0
    buffer_setpoint_c: float = 45.0
    dhw_setpoint_c: float = 55.0
    on: bool = False
    power_w: float = 0.0
    sg_ready_state: int = 2


class HouseState(DomainModel):
    now: datetime = Field(default_factory=lambda: datetime.now(UTC))
    meter: MeterReading | None = None
    assets: list[AssetState] = Field(default_factory=list)
    battery: BatteryState | None = None
    ev: EvState | None = None
    thermal: ThermalState | None = None
    pv_power_w: float = 0.0
    baseload_w: float = 0.0

    @field_validator("now")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    def asset(self, asset_id: str) -> AssetState | None:
        return next((asset for asset in self.assets if asset.asset_id == asset_id), None)


# ---------------------------------------------------------------------------
# Optimalisatie
# ---------------------------------------------------------------------------


class OptimizationParams(DomainModel):
    strategy: StrategyName = StrategyName.COST_MINIMIZATION
    battery_enabled: bool = True
    battery_min_soc_pct: float = 10.0
    battery_max_soc_pct: float = 100.0
    battery_reserve_soc_pct: float = 10.0
    battery_degradation_eur_kwh: float = 0.02
    battery_allow_export: bool = True
    battery_allow_grid_charge: bool = False
    battery_grid_charge_tax_ack: bool = False
    battery_max_charge_price_eur_kwh: float = 0.0
    battery_target_kwh: float = 0.0
    battery_target_index: int | None = None
    battery_target_max_price_eur_kwh: float = 0.0
    battery_target_penalty_eur_kwh: float = 0.10
    ev_enabled: bool = True
    ev_min_current_a: float = 6.0
    ev_max_current_a: float = 16.0
    ev_phases: int = 3
    ev_voltage_v: float = 230.0
    ev_target_soc_pct: float = 80.0
    ev_departure: datetime | None = None
    ev_deadline_hard: bool = True
    ev_battery_capacity_kwh: float = 60.0
    ev_charge_efficiency: float = 0.92
    heat_pump_enabled: bool = False
    heat_pump_max_w: float = 3000.0
    heat_pump_min_w: float = 800.0
    heat_pump_min_run_slots: int = 1
    heat_pump_min_off_slots: int = 1
    grid_fuse_a: float = 25.0
    grid_phases: int = 3
    grid_voltage_v: float = 230.0
    grid_safety_margin_a: float = 1.0
    max_grid_import_w: float | None = None
    max_grid_export_w: float | None = None
    allow_export: bool = True
    allow_curtailment: bool = True
    self_consumption_weight_eur_kwh: float = 0.0
    peak_penalty_eur_kw: float = 0.0
    comfort_band_c: float = 1.0
    soft_constraint_penalty_eur_kwh: float = 50.0
    time_limit_s: float = 8.0
    mip_gap: float = 0.005
    use_milp: bool = True
    min_ev_energy_soft_penalty: float = 10.0


class OptimizationInput(DomainModel):
    """Alle invoer voor één MPC-cyclus, netjes gescheiden van I/O.

    De lijsten ``prices``, ``pv_w`` en ``baseload_w`` zijn exact even lang als
    ``slots`` en op dezelfde volgorde. ``pv_w`` en ``baseload_w`` zijn positief.
    """

    now: datetime = Field(default_factory=lambda: datetime.now(UTC))
    slots: list[TimeSlot]
    prices: list[PriceSlot]
    pv_w: list[float] = Field(default_factory=list)
    baseload_w: list[float] = Field(default_factory=list)
    battery: BatteryState | None = None
    ev: EvState | None = None
    thermal: ThermalState | None = None
    params: OptimizationParams = Field(default_factory=OptimizationParams)

    @field_validator("now")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _lengths(self) -> OptimizationInput:
        count = len(self.slots)
        if len(self.prices) != count:
            raise ValueError("prijzen en slots verschillen in lengte")
        if self.pv_w and len(self.pv_w) != count:
            raise ValueError("PV-voorspelling en slots verschillen in lengte")
        if self.baseload_w and len(self.baseload_w) != count:
            raise ValueError("baseload en slots verschillen in lengte")
        for slot, price in zip(self.slots, self.prices, strict=True):
            if slot.start != price.start or slot.end != price.end:
                raise ValueError("prijs en slot zijn niet uitgelijnd")
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def horizon_start(self) -> datetime:
        return self.slots[0].start

    @computed_field  # type: ignore[prop-decorator]
    @property
    def horizon_end(self) -> datetime:
        return self.slots[-1].end


class PlanSlot(TimeSlot):
    grid_import_w: float = 0.0
    grid_export_w: float = 0.0
    battery_charge_w: float = 0.0
    battery_discharge_w: float = 0.0
    ev_power_w: float = 0.0
    ev_current_a: float = 0.0
    ev_connected: bool = False
    hp_power_w: float = 0.0
    hp_on: bool = False
    curtail_w: float = 0.0
    soc_pct: float | None = None
    ev_soc_pct: float | None = None
    baseload_w: float = 0.0
    pv_w: float = 0.0
    price_import_eur_kwh: float = 0.0
    price_export_eur_kwh: float = 0.0
    cost_eur: float = 0.0
    reason: PlanReason = PlanReason.IDLE

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_load_w(self) -> float:
        return self.baseload_w + self.ev_power_w + self.hp_power_w + max(0.0, self.battery_charge_w)


class Plan(DomainModel):
    plan_id: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    strategy: StrategyName = StrategyName.COST_MINIMIZATION
    horizon_start: datetime
    horizon_end: datetime
    slots: list[PlanSlot] = Field(default_factory=list)
    objective_eur: float = 0.0
    solver: str = "unknown"
    solve_ms: float = 0.0
    feasible: bool = True
    warnings: list[str] = Field(default_factory=list)

    @field_validator("created_at", "horizon_start", "horizon_end")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def first_slot(self) -> PlanSlot | None:
        return self.slots[0] if self.slots else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def planned_cost_eur(self) -> float:
        return round(sum(slot.cost_eur for slot in self.slots), 6)


class OptimizerStatus(DomainModel):
    last_run: datetime | None = None
    next_run: datetime | None = None
    last_solve_ms: float = 0.0
    solver: str = ""
    feasible: bool = True
    objective_eur: float = 0.0
    strategy: StrategyName = StrategyName.COST_MINIMIZATION
    error: str = ""
    dry_run: bool = False


# ---------------------------------------------------------------------------
# Veiligheid
# ---------------------------------------------------------------------------


class SafetyStatus(DomainModel):
    last_check: datetime | None = None
    fuse_limit_a: float = 25.0
    effective_limit_a: float | None = None
    phase_currents_a: list[float] = Field(default_factory=list)
    max_current_a: float = 0.0
    headroom_a: float = 25.0
    dlb_active: bool = False
    tripped: bool = False
    actions: list[str] = Field(default_factory=list)
    last_action: str = ""
    watchdog_ok: bool = True
    deadman_triggered: bool = False


class WatchdogStatus(DomainModel):
    last_seen: datetime | None = None
    age_s: float = 0.0
    ok: bool = True
    triggered: bool = False
    reason: str = ""


# ---------------------------------------------------------------------------
# Grootboek, kosten en EV-declaratie
# ---------------------------------------------------------------------------


class LedgerInterval(DomainModel):
    interval_start: datetime
    interval_end: datetime
    asset_id: str
    grid_kwh: float = 0.0
    solar_kwh: float = 0.0
    battery_kwh: float = 0.0
    total_kwh: float = 0.0
    import_price_eur_kwh: float = 0.0
    export_price_eur_kwh: float = 0.0
    cost_eur: float = 0.0
    detail: dict[str, Any] = Field(default_factory=dict)

    @field_validator("interval_start", "interval_end")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class CostEntry(DomainModel):
    interval_start: datetime
    interval_end: datetime
    asset_id: str
    energy_kwh: float
    origin: EnergyOrigin = EnergyOrigin.GRID
    unit_price_eur_kwh: float = 0.0
    cost_eur: float = 0.0
    category: str = "consumption"

    @field_validator("interval_start", "interval_end")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class CostSummary(DomainModel):
    period_start: datetime
    period_end: datetime
    total_eur: float = 0.0
    grid_import_eur: float = 0.0
    grid_export_eur: float = 0.0
    solar_eur: float = 0.0
    battery_eur: float = 0.0
    standing_charges_eur: float = 0.0
    energy_kwh: float = 0.0
    grid_import_kwh: float = 0.0
    grid_export_kwh: float = 0.0
    solar_kwh: float = 0.0
    battery_kwh: float = 0.0
    per_asset: dict[str, float] = Field(default_factory=dict)
    per_asset_kwh: dict[str, float] = Field(default_factory=dict)
    capacity_tariff_eur: float = 0.0
    notes: list[str] = Field(default_factory=list)


class EvCostBreakdown(DomainModel):
    energy_kwh: float = 0.0
    grid_kwh: float = 0.0
    solar_kwh: float = 0.0
    battery_kwh: float = 0.0
    energy_cost_eur: float = 0.0
    fixed_cost_eur: float = 0.0
    total_eur: float = 0.0
    compensation_eur: float = 0.0
    net_eur: float = 0.0
    effective_price_eur_kwh: float = 0.0
    detail: dict[str, Any] = Field(default_factory=dict)


class EvSession(DomainModel):
    session_id: str
    asset_id: str
    tag: str = ""
    vehicle: str = ""
    started_at: datetime
    ended_at: datetime | None = None
    start_meter_kwh: float | None = None
    end_meter_kwh: float | None = None
    energy_kwh: float = 0.0
    status: SessionStatus = SessionStatus.ACTIVE
    cost: EvCostBreakdown = Field(default_factory=EvCostBreakdown)
    compensation_eur: float = 0.0
    notes: str = ""
    meter_source: str = ""

    @field_validator("started_at", "ended_at")
    @classmethod
    def _utc_optional(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None


class CompensationCredit(DomainModel):
    credit_id: str
    session_id: str
    energy_kwh: float
    amount_eur: float
    status: str = "pending"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class DeclarationReport(DomainModel):
    period: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    employee: str = ""
    vehicle: str = ""
    sessions: list[EvSession] = Field(default_factory=list)
    total_kwh: float = 0.0
    integral_cost_eur: float = 0.0
    compensation_eur: float = 0.0
    net_cost_eur: float = 0.0
    fixed_cost_rule: str = ""
    notes: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Runtime en API
# ---------------------------------------------------------------------------


class RuntimeStatus(DomainModel):
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    setup_required: bool = False
    now: datetime = Field(default_factory=lambda: datetime.now(UTC))
    mode: Literal["live", "dry_run", "simulation"] = "dry_run"
    demo: bool = False
    safe_mode: bool = False
    battery_manual: str = "auto"
    strategy: StrategyName = StrategyName.COST_MINIMIZATION
    house: HouseState = Field(default_factory=HouseState)
    optimizer: OptimizerStatus = Field(default_factory=OptimizerStatus)
    safety: SafetyStatus = Field(default_factory=SafetyStatus)
    watchdog: WatchdogStatus = Field(default_factory=WatchdogStatus)
    adapters: dict[str, str] = Field(default_factory=dict)
    battery_target: dict[str, Any] | None = None
    vehicle_soc: dict[str, Any] | None = None
    battery_control: dict[str, Any] | None = None
    active_vehicle: str = ""
    warnings: list[str] = Field(default_factory=list)
    version: str = "1.0.0"


class HealthResponse(DomainModel):
    status: Literal["ok", "degraded", "error"] = "ok"
    version: str = "1.0.0"
    uptime_s: float = 0.0
    database: bool = True
    optimizer: bool = True
    adapters: dict[str, str] = Field(default_factory=dict)


class BacktestResult(DomainModel):
    period_start: datetime
    period_end: datetime
    actual_cost_eur: float = 0.0
    optimized_cost_eur: float = 0.0
    savings_eur: float = 0.0
    savings_pct: float = 0.0
    actual_import_kwh: float = 0.0
    optimized_import_kwh: float = 0.0
    actual_export_kwh: float = 0.0
    optimized_export_kwh: float = 0.0
    slots: int = 0
    solver: str = ""
    notes: list[str] = Field(default_factory=list)
