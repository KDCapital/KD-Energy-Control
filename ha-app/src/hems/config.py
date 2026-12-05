"""Configuratie: omgevingsinstellingen, Nederlandse tarieftabellen en HEMS-config.

Infrastructuur (poort, datadir, database, token) komt uit omgevingsvariabelen.
Inhoudelijke configuratie (contract, accu, EV, adapters) staat in ``/data/config.json``
en is via de webinterface en de Home Assistant App-opties aanpasbaar.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .core.domain import (
    AllocationRule,
    AssetConfig,
    AssetKind,
    AssetLimits,
    Capability,
    CapacityTariff,
    ContractType,
    PriceSource,
    StrategyName,
    TaxTable,
)
from .core.timeutil import UTC

VERSION = "1.75.0"


# ---------------------------------------------------------------------------
# Nederlandse fiscale en netwerktabellen
# ---------------------------------------------------------------------------

TAX_TABLES: dict[int, TaxTable] = {
    2026: TaxTable(
        year=2026,
        vat_pct=21.0,
        energy_tax_electricity_incl_vat=0.1108,
        energy_tax_gas_incl_vat=0.7268,
        saldering_ends_on=datetime(2026, 12, 31, 23, 0, tzinfo=UTC),
        export_min_pct_of_supply=0.5,
        source="Belastingdienst / Belastingplan 2026",
    ),
    2027: TaxTable(
        year=2027,
        vat_pct=21.0,
        energy_tax_electricity_incl_vat=0.1065,
        energy_tax_gas_incl_vat=0.7457,
        saldering_ends_on=datetime(2026, 12, 31, 23, 0, tzinfo=UTC),
        export_min_pct_of_supply=0.5,
        source="Voorstel Belastingplan 2027 (stand november 2026)",
    ),
}

CAPACITY_TARIFFS: dict[tuple[str, int], CapacityTariff] = {
    ("liander", 2026): CapacityTariff(
        operator="liander",
        year=2026,
        light_connection_eur_year_excl_vat=297.84,
        heavy_connection_eur_year_excl_vat=1489.20,
    ),
    ("enexis", 2026): CapacityTariff(
        operator="enexis",
        year=2026,
        light_connection_eur_year_excl_vat=305.36,
        heavy_connection_eur_year_excl_vat=1526.80,
    ),
    ("stedin", 2026): CapacityTariff(
        operator="stedin",
        year=2026,
        light_connection_eur_year_excl_vat=291.76,
        heavy_connection_eur_year_excl_vat=1458.80,
    ),
    ("liander", 2027): CapacityTariff(
        operator="liander",
        year=2027,
        light_connection_eur_year_excl_vat=382.52,
        heavy_connection_eur_year_excl_vat=1912.60,
    ),
    ("enexis", 2027): CapacityTariff(
        operator="enexis",
        year=2027,
        light_connection_eur_year_excl_vat=363.88,
        heavy_connection_eur_year_excl_vat=1819.40,
    ),
    ("stedin", 2027): CapacityTariff(
        operator="stedin",
        year=2027,
        light_connection_eur_year_excl_vat=346.00,
        heavy_connection_eur_year_excl_vat=1730.00,
    ),
}

GRID_OPERATORS = ("liander", "enexis", "stedin", "custom")


def tax_table_for(year: int) -> TaxTable:
    """Geef de dichtstbijzijnde bekende fiscale tabel (2026 of 2027)."""
    if year in TAX_TABLES:
        return TAX_TABLES[year]
    if year < min(TAX_TABLES):
        return TAX_TABLES[min(TAX_TABLES)]
    return TAX_TABLES[max(TAX_TABLES)]


def capacity_tariff_for(operator: str, year: int) -> CapacityTariff | None:
    key_operator = operator.strip().lower()
    if key_operator not in GRID_OPERATORS or key_operator == "custom":
        return None
    years = sorted({candidate_year for _, candidate_year in CAPACITY_TARIFFS})
    chosen = min(years, key=lambda candidate: abs(candidate - year))
    return CAPACITY_TARIFFS.get((key_operator, chosen))


# ---------------------------------------------------------------------------
# Omgevingsinstellingen
# ---------------------------------------------------------------------------


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HEMS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    data_dir: Path = Path("data")
    database_url: str = ""
    host: str = "0.0.0.0"
    port: int = 8099
    log_level: str = "INFO"
    safe_mode: bool = False
    auth_token: str = ""
    trust_ingress: bool = True
    demo: bool | None = None
    config_file: Path | None = None
    options_file: Path | None = None
    timezone: str = "Europe/Amsterdam"
    version: str = VERSION

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{self.data_dir / 'hems.db'}"

    @property
    def resolved_config_file(self) -> Path:
        return self.config_file or (self.data_dir / "config.json")

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "exports").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "logs").mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Inhoudelijke configuratie
# ---------------------------------------------------------------------------


class SiteConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = "Mijn woning"
    timezone: str = "Europe/Amsterdam"
    postcode: str = ""
    country: str = "NL"


class GridConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operator: str = "liander"
    connection: str = "3x25"
    phases: int = 3
    fuse_a: float = 25.0
    voltage_v: float = 230.0
    safety_margin_a: float = 1.0
    max_import_w: float | None = None
    max_export_w: float | None = None
    heavy_connection: bool = False

    @field_validator("operator")
    @classmethod
    def _operator(cls, value: str) -> str:
        if value.lower() not in GRID_OPERATORS:
            raise ValueError(f"onbekende netbeheerder: {value}")
        return value.lower()

    @field_validator("fuse_a")
    @classmethod
    def _fuse(cls, value: float) -> float:
        if not 5 <= value <= 200:
            raise ValueError("hoofdzekering moet tussen 5 en 200 A liggen")
        return value


class TariffConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contract_type: ContractType = ContractType.DYNAMIC_QUARTER
    supplier: str = "EnergyZero"
    price_source: PriceSource = PriceSource.EPEXPRIJZEN
    epexprijzen_api_url: str = "https://epexprijzen.nl/api/v1"
    epexprijzen_provider: str = "energyzero"
    tax_year: int | None = None

    supplier_markup_eur_kwh: float = 0.0
    purchase_fee_eur_kwh: float = 0.0
    export_fee_eur_kwh: float = 0.0
    export_fee_pct_of_supply: float | None = None
    export_fee_min_pct_of_supply: float = 0.5
    teruglever_kosten_eur_kwh: float = 0.0
    fixed_import_eur_kwh: float = 0.30
    fixed_export_eur_kwh: float = 0.05
    standing_charge_eur_day: float = 0.0
    saldering_enabled: bool = True
    saldering_remaining_kwh: float | None = None
    enforce_export_minimum: bool = True
    saldering_applies_dynamic: bool = False

    energy_tax_override_eur_kwh_incl_vat: float | None = None
    vat_override_pct: float | None = None

    @model_validator(mode="before")
    @classmethod
    def _manual_is_fixed(cls, data: Any) -> Any:
        if isinstance(data, dict):
            source = str(data.get("price_source", "")).lower()
            contract = str(data.get("contract_type", "")).lower()
            if source == "manual" and contract and contract not in ("fixed",):
                data = dict(data)
                data["contract_type"] = "fixed"
        return data

    @field_validator("contract_type", mode="before")
    @classmethod
    def _contract(cls, value: Any) -> Any:
        if isinstance(value, str):
            aliases = {
                "dynamic": "dynamic_quarter",
                "dynamic_15": "dynamic_quarter",
                "dynamic_hourly": "dynamic_hour",
                "hour": "dynamic_hour",
                "quarter": "dynamic_quarter",
            }
            return aliases.get(value.lower(), value)
        return value

    @property
    def is_dynamic(self) -> bool:
        return self.contract_type in (ContractType.DYNAMIC_QUARTER, ContractType.DYNAMIC_HOUR)


class BatteryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    asset_id: str = "battery"
    #: Alle batterij-assets die samen één logische batterij vormen. Leeg
    #: betekent: ``asset_id`` plus eventueel andere batterij-assets.
    asset_ids: list[str] = Field(default_factory=list)
    capacity_kwh: float = 10.0
    max_charge_w: float = 5000.0
    max_discharge_w: float = 5000.0
    efficiency: float = 0.95
    min_soc_pct: float = 5.0
    max_soc_pct: float = 100.0
    reserve_soc_pct: float = 10.0
    degradation_cost_eur_kwh: float = 0.02
    allow_export: bool = True
    local_self_consumption: bool = False
    #: Wie regelt de netaansluiting: de HEMS-P1-lus (aanbevolen), de CT van
    #: de batterij, of een hybride combinatie.
    grid_control: Literal["hems", "marstek_ct", "hybrid"] = "hems"
    #: Veilige stand als de HEMS-besturing wegvalt.
    on_control_loss: Literal["idle", "auto_ct", "last_setpoint"] = "idle"
    allow_grid_charge: bool = False
    grid_charge_tax_ack: bool = False
    dynamic_target: bool = False
    target_window_h: float = 4.0
    target_margin_pct: float = 15.0
    target_include_ev: bool = False
    max_charge_price_eur_kwh: float = 0.0
    zero_export_enabled: bool = False
    #: Optioneel: per fase bijsturen in plaats van op het totale netvermogen.
    #: Standaard uit: tussen fasen salderen is toegestaan; alleen de
    #: hoofdzekering per fase moet bewaakt blijven (dat doet de veiligheidslus).
    zero_export_per_phase: bool = False
    zero_export_deadband_w: float = 40.0
    zero_export_interval_s: float = 3.0
    zero_export_gain: float = 0.8

    @field_validator("target_window_h")
    @classmethod
    def _target_window(cls, value: float) -> float:
        if not 0.25 <= value <= 12.0:
            raise ValueError("Doelvenster moet tussen 0,25 en 12 uur liggen")
        return value

    @field_validator("target_margin_pct")
    @classmethod
    def _target_margin(cls, value: float) -> float:
        if not 0.0 <= value <= 100.0:
            raise ValueError("Doelmarge moet tussen 0 en 100% liggen")
        return value

    @field_validator("max_charge_price_eur_kwh")
    @classmethod
    def _max_charge_price(cls, value: float) -> float:
        if value < 0.0:
            raise ValueError("Maximale laadprijs mag niet negatief zijn")
        return value


VEHICLE_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class VehicleProfile(BaseModel):
    """Eén auto met eigen capaciteit, doel-SoC, HA-entiteiten en weekschema."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    capacity_kwh: float = 60.0
    target_soc_pct: float = 80.0
    soc_source: Literal["charger", "home_assistant"] = "home_assistant"
    soc_entity: str = ""
    range_entity: str = ""
    target_soc_entity: str = ""
    plug_entity: str = ""
    schedule: dict[str, str] = Field(default_factory=dict)
    deadline_hard: bool = True

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        cleaned = value.strip().lower().replace(" ", "_")
        if not cleaned or not all(character.isalnum() or character in "_-." for character in cleaned):
            raise ValueError("ongeldige auto-id")
        return cleaned

    @field_validator("schedule")
    @classmethod
    def _schedule(cls, value: dict[str, str]) -> dict[str, str]:
        result: dict[str, str] = {}
        for day in VEHICLE_DAYS:
            raw = str(value.get(day, "") or "").strip()
            if not raw:
                continue
            parts = raw.split(":")
            if len(parts) != 2:
                raise ValueError("vertrektijd moet HH:MM zijn")
            hour, minute = int(parts[0]), int(parts[1])
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise ValueError("ongeldige vertrektijd")
            result[day] = f"{hour:02d}:{minute:02d}"
        return result

    def departure_for(self, now: datetime, tz) -> datetime | None:
        local = now.astimezone(tz)
        for offset in range(8):
            day = local + timedelta(days=offset)
            key = VEHICLE_DAYS[day.weekday()]
            raw = self.schedule.get(key, "")
            if not raw:
                continue
            hour, minute = (int(part) for part in raw.split(":"))
            candidate = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if candidate > local + timedelta(minutes=10):
                return candidate.astimezone(UTC)
        return None


class EvConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    asset_id: str = "ev_charger"
    min_current_a: float = 6.0
    max_current_a: float = 16.0
    phases: int = 3
    auto_phases: bool = False
    voltage_v: float = 230.0
    battery_capacity_kwh: float = 60.0
    target_soc_pct: float = 80.0
    departure_time: str = "07:30"
    deadline_hard: bool = True
    charge_efficiency: float = 0.92
    vehicle: str = ""
    tag: str = ""
    mode: Literal["off", "pv", "min_pv", "fast", "smart"] = "smart"
    pv_priority: Literal["ev_first", "battery_first"] = "ev_first"
    control_interval_s: float = 5.0
    soc_source: Literal["charger", "home_assistant"] = "charger"
    soc_entity: str = ""
    range_entity: str = ""
    target_soc_entity: str = ""
    soc_refresh_s: float = 300.0
    soc_max_age_s: float = 1800.0
    vehicles: list[VehicleProfile] = Field(default_factory=list)
    active_vehicle: str = ""
    default_mode: Literal["price", "solar", "off"] = "price"
    battery_discharge_floor_pct: float = 70.0

    @model_validator(mode="after")
    def _ensure_vehicle(self) -> EvConfig:
        if not self.vehicles:
            schedule = dict.fromkeys(VEHICLE_DAYS, self.departure_time)
            self.vehicles = [
                VehicleProfile(
                    id="default",
                    name=self.vehicle or "Auto",
                    capacity_kwh=self.battery_capacity_kwh,
                    target_soc_pct=self.target_soc_pct,
                    soc_source=self.soc_source,
                    soc_entity=self.soc_entity,
                    range_entity=self.range_entity,
                    target_soc_entity=self.target_soc_entity,
                    schedule=schedule,
                    deadline_hard=self.deadline_hard,
                )
            ]
        ids = {vehicle.id for vehicle in self.vehicles}
        if self.active_vehicle not in ids:
            self.active_vehicle = self.vehicles[0].id
        return self

    @property
    def active_profile(self) -> VehicleProfile:
        return next(
            (vehicle for vehicle in self.vehicles if vehicle.id == self.active_vehicle),
            self.vehicles[0],
        )

    def profile(self, vehicle_id: str | None) -> VehicleProfile:
        return next(
            (vehicle for vehicle in self.vehicles if vehicle.id == vehicle_id),
            self.active_profile,
        )

    @field_validator("control_interval_s")
    @classmethod
    def _control_interval(cls, value: float) -> float:
        if not 2.0 <= value <= 60.0:
            raise ValueError("EV-regelinterval moet tussen 2 en 60 seconden liggen")
        return value

    @field_validator("soc_refresh_s")
    @classmethod
    def _soc_refresh(cls, value: float) -> float:
        if not 60.0 <= value <= 3600.0:
            raise ValueError("SoC-verversinterval moet tussen 60 en 3600 seconden liggen")
        return value

    @field_validator("soc_max_age_s")
    @classmethod
    def _soc_max_age(cls, value: float) -> float:
        if not 60.0 <= value <= 86400.0:
            raise ValueError("Maximale SoC-leeftijd moet tussen 60 en 86400 seconden liggen")
        return value

    @field_validator("battery_discharge_floor_pct")
    @classmethod
    def _battery_floor(cls, value: float) -> float:
        if not 0.0 <= value <= 100.0:
            raise ValueError("EV-ontlaadvloer moet tussen 0 en 100% liggen")
        return value

    @field_validator("departure_time")
    @classmethod
    def _time(cls, value: str) -> str:
        parts = value.split(":")
        if len(parts) != 2:
            raise ValueError("vertrektijd moet HH:MM zijn")
        hour, minute = int(parts[0]), int(parts[1])
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("ongeldige vertrektijd")
        return f"{hour:02d}:{minute:02d}"

    @property
    def min_power_w(self) -> float:
        return self.min_current_a * self.voltage_v * self.phases

    @property
    def max_power_w(self) -> float:
        return self.max_current_a * self.voltage_v * self.phases


class HeatPumpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    asset_id: str = "heat_pump"
    max_power_w: float = 3000.0
    min_power_w: float = 800.0
    min_run_slots: int = 1
    min_off_slots: int = 1
    buffer_volume_l: float = 200.0
    building_thermal_capacity_kwh_per_k: float = 8.0
    building_heat_loss_w_per_k: float = 180.0
    cop: float = 3.3
    sg_ready_enabled: bool = False
    comfort_band_c: float = 1.0


class OptimizerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interval_s: int = 900
    strategy: StrategyName = StrategyName.COST_MINIMIZATION
    time_limit_s: float = 8.0
    mip_gap: float = 0.005
    use_milp: bool = True
    self_consumption_weight_eur_kwh: float = 0.0
    peak_penalty_eur_kw: float = 0.0
    soft_constraint_penalty_eur_kwh: float = 50.0
    allow_curtailment: bool = True
    dry_run: bool = False

    @model_validator(mode="before")
    @classmethod
    def _drop_legacy_horizon(cls, data: Any) -> Any:
        # horizon_h is vervallen; oude configuraties mogen er nog één keer in
        # staan zonder de hele configuratie te laten falen.
        if isinstance(data, dict) and "horizon_h" in data:
            data = dict(data)
            data.pop("horizon_h", None)
        return data

    @field_validator("interval_s")
    @classmethod
    def _interval(cls, value: int) -> int:
        if not 60 <= value <= 3600:
            raise ValueError("MPC-interval moet tussen 60 en 3600 seconden liggen")
        return value


class ForecastConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pv_provider: Literal["open_meteo", "forecast_solar", "solcast", "knmi", "manual"] = "open_meteo"
    weather_provider: Literal["open_meteo", "knmi", "manual"] = "open_meteo"
    latitude: float = 52.3676
    longitude: float = 4.9041
    pv_kwp: float = 4.0
    tilt_deg: float = 35.0
    azimuth_deg: float = 180.0
    system_loss_pct: float = 14.0
    solcast_api_key: str = ""
    solcast_site_id: str = ""
    knmi_api_key: str = ""
    forecast_solar_url: str = "https://api.forecast.solar"
    baseload_model_enabled: bool = True
    thermal_model_enabled: bool = True


class SafetyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interval_s: float = 1.0
    dlb_enabled: bool = True
    fuse_margin_a: float = 1.0
    emergency_margin_a: float = 0.0
    deadman_timeout_s: int = 300
    write_throttle_s: float = 30.0
    ev_reduction_step_a: float = 1.0
    ev_throttle_grace_s: float = 8.0
    max_ev_pause_s: int = 900
    watchdog_enabled: bool = True

    @field_validator("interval_s")
    @classmethod
    def _interval(cls, value: float) -> float:
        if not 0.5 <= value <= 30:
            raise ValueError("veiligheidsinterval moet tussen 0,5 en 30 seconden liggen")
        return value


class LedgerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retention_days: int = 3650
    allocation_rule: AllocationRule = AllocationRule.PROPORTIONAL
    pv_marginal_cost_eur_kwh: float = 0.0
    battery_marginal_cost_eur_kwh: float = 0.02
    fixed_cost_per_kwh: float = 0.0
    energy_tax_refund_export: bool = False
    sample_interval_s: int = 60


class CompensationConfig(BaseModel):
    """Laadvergoeding per kWh, los van de ERE-koppeling."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    mode: Literal["fixed", "dynamic"] = "fixed"
    rate_eur_kwh: float = 0.0
    dynamic_surcharge_eur_kwh: float = 0.0
    dynamic_surcharge_pct: float = 0.0
    dynamic_interval: Literal["quarter", "hour"] = "hour"
    backup_rate_eur_kwh: float = 0.0
    require_mid_meter: bool = True

    @field_validator("dynamic_surcharge_pct")
    @classmethod
    def _surcharge_pct(cls, value: float) -> float:
        if not 0.0 <= value <= 100.0:
            raise ValueError("toeslagpercentage moet tussen 0 en 100 liggen")
        return value


class EreConfig(BaseModel):
    """Joulo-koppeling voor de ERE-positie; staat los van de laadvergoeding."""

    model_config = ConfigDict(extra="forbid")
    provider: str = "joulo"
    api_token: str = ""
    api_token_set: bool = Field(default=False, exclude=True)

    @field_validator("api_token")
    @classmethod
    def _api_token(cls, value: str) -> str:
        token = value.strip()
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        return token
    base_url: str = "https://api.joulo.nl/functions/v1/api"
    price_url: str = "https://joulo.nl/api/ere-price"
    refresh_interval_s: int = 900

    @field_validator("refresh_interval_s")
    @classmethod
    def _refresh(cls, value: int) -> int:
        if not 60 <= value <= 86400:
            raise ValueError("ERE-verversinterval moet tussen 60 en 86400 seconden liggen")
        return value


class AdapterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    type: str
    enabled: bool = False
    options: dict[str, Any] = Field(default_factory=dict)


class UiConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    language: str = "nl"
    theme: Literal["dark", "light", "auto"] = "dark"
    show_demo_banner: bool = True


class HemsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    setup_completed: bool = False
    site: SiteConfig = Field(default_factory=SiteConfig)
    grid: GridConfig = Field(default_factory=GridConfig)
    tariffs: TariffConfig = Field(default_factory=TariffConfig)
    battery: BatteryConfig = Field(default_factory=BatteryConfig)
    ev: EvConfig = Field(default_factory=EvConfig)
    heat_pump: HeatPumpConfig = Field(default_factory=HeatPumpConfig)
    optimizer: OptimizerConfig = Field(default_factory=OptimizerConfig)
    forecast: ForecastConfig = Field(default_factory=ForecastConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    ledger: LedgerConfig = Field(default_factory=LedgerConfig)
    ere: EreConfig = Field(default_factory=EreConfig)
    compensation: CompensationConfig = Field(default_factory=CompensationConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    adapters: list[AdapterConfig] = Field(default_factory=list)
    assets: list[AssetConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_references(self) -> HemsConfig:
        adapter_ids = {adapter.id for adapter in self.adapters}
        asset_ids = {asset.id for asset in self.assets}
        if len(adapter_ids) != len(self.adapters):
            raise ValueError("adapter-id's moeten uniek zijn")
        if len(asset_ids) != len(self.assets):
            raise ValueError("asset-id's moeten uniek zijn")
        for asset in self.assets:
            if asset.adapter not in adapter_ids:
                raise ValueError(f"asset {asset.id!r} verwijst naar onbekende adapter {asset.adapter!r}")
        return self

    def asset(self, asset_id: str) -> AssetConfig | None:
        return next((asset for asset in self.assets if asset.id == asset_id), None)


def _default_assets() -> list[AssetConfig]:
    return [
        AssetConfig(
            id="grid",
            name="Slimme meter",
            kind=AssetKind.GRID_METER,
            adapter="sim",
            capabilities=[
                Capability.MEASURE_POWER,
                Capability.MEASURE_ENERGY,
                Capability.MEASURE_PHASES,
            ],
            limits=AssetLimits(phases=3, max_current_a=25.0),
            brand="Simulator",
            model="P1",
        ),
        AssetConfig(
            id="pv",
            name="Zonnepanelen",
            kind=AssetKind.PV_INVERTER,
            adapter="sim",
            capabilities=[Capability.MEASURE_POWER, Capability.CURTAIL],
            limits=AssetLimits(phases=3, max_power_w=5000.0),
            brand="Simulator",
            model="PV",
        ),
        AssetConfig(
            id="battery",
            name="Thuisbatterij",
            kind=AssetKind.BATTERY,
            adapter="sim",
            capabilities=[
                Capability.MEASURE_POWER,
                Capability.READ_SOC,
                Capability.SET_POWER,
                Capability.SET_SOC_TARGET,
            ],
            limits=AssetLimits(
                phases=3,
                capacity_kwh=10.0,
                max_charge_w=5000.0,
                max_discharge_w=5000.0,
                min_soc_pct=5.0,
                max_soc_pct=100.0,
            ),
            brand="Simulator",
            model="Battery",
        ),
        AssetConfig(
            id="ev_charger",
            name="EV-laadpaal",
            kind=AssetKind.EV_CHARGER,
            adapter="sim",
            capabilities=[
                Capability.MEASURE_POWER,
                Capability.MEASURE_ENERGY,
                Capability.SET_CURRENT,
                Capability.SET_CHARGING_PROFILE,
                Capability.RFID,
                Capability.MID_METER,
            ],
            limits=AssetLimits(
                phases=3,
                min_current_a=6.0,
                max_current_a=16.0,
                max_power_w=11040.0,
            ),
            brand="Simulator",
            model="EVSE",
        ),
        AssetConfig(
            id="heat_pump",
            name="Warmtepomp",
            kind=AssetKind.HEAT_PUMP,
            adapter="sim",
            capabilities=[
                Capability.MEASURE_POWER,
                Capability.SET_ON_OFF,
                Capability.SG_READY,
                Capability.READ_TEMPERATURE,
            ],
            limits=AssetLimits(phases=1, max_power_w=3000.0, min_power_w=800.0),
            priority=40,
            brand="Simulator",
            model="HeatPump",
        ),
    ]


def _default_config(include_simulator: bool = True) -> HemsConfig:
    return HemsConfig(
        site=SiteConfig(name="Mijn woning"),
        grid=GridConfig(operator="liander", connection="3x25", phases=3, fuse_a=25.0),
        tariffs=TariffConfig(
            contract_type=ContractType.DYNAMIC_QUARTER,
            supplier="EnergyZero",
            price_source=PriceSource.EPEXPRIJZEN,
            epexprijzen_provider="energyzero",
            supplier_markup_eur_kwh=0.0,
            teruglever_kosten_eur_kwh=0.0,
            fixed_import_eur_kwh=0.30,
            fixed_export_eur_kwh=0.05,
        ),
        battery=BatteryConfig(enabled=include_simulator, capacity_kwh=10.0),
        ev=EvConfig(enabled=include_simulator),
        heat_pump=HeatPumpConfig(enabled=False),
        optimizer=OptimizerConfig(),
        ui=UiConfig(show_demo_banner=include_simulator),
        adapters=(
            [
                AdapterConfig(
                    id="sim",
                    type="simulator",
                    enabled=True,
                    options={
                        "seed": 42,
                        "pv_kwp": 4.0,
                        "battery_kwh": 10.0,
                        "ev_connected_hours": [17, 18, 19, 20, 21, 22, 23, 0, 1, 2, 3, 4, 5, 6],
                        "household_base_w": 350.0,
                    },
                )
            ]
            if include_simulator
            else []
        ),
        assets=_default_assets() if include_simulator else [],
    )


# Test-/democonfiguratie met de simulator. De applicatie gebruikt bij een
# nieuwe installatie APP_DEFAULT_CONFIG (zonder simulatiedevices).
DEFAULT_CONFIG = _default_config(include_simulator=True)
APP_DEFAULT_CONFIG = _default_config(include_simulator=False)


# ---------------------------------------------------------------------------
# Laden en opslaan
# ---------------------------------------------------------------------------


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


_ERE_COMPENSATION_FIELDS = {
    "compensation_mode": "mode",
    "rate_eur_kwh": "rate_eur_kwh",
    "dynamic_surcharge_eur_kwh": "dynamic_surcharge_eur_kwh",
    "dynamic_surcharge_pct": "dynamic_surcharge_pct",
    "dynamic_interval": "dynamic_interval",
    "backup_rate_eur_kwh": "backup_rate_eur_kwh",
    "require_mid_meter": "require_mid_meter",
    "enabled": "enabled",
}


def _migrate_ere_compensation(data: dict[str, Any]) -> dict[str, Any]:
    """Verplaats de oude laadvergoeding uit ``ere`` naar ``compensation``.

    Tot en met 1.22 zat de laadvergoeding in de ERE-configuratie. Bestaande
    waarden (inclusief het nog oudere ``dynamic_vat_pct``) worden eenmalig
    verplaatst; het ERE-blok houdt alleen de Joulo-koppeling over.
    """
    ere = data.get("ere")
    if not isinstance(ere, dict):
        return data
    ere = dict(ere)
    if "dynamic_vat_pct" in ere:
        ere.setdefault("dynamic_surcharge_pct", ere["dynamic_vat_pct"])
        ere.pop("dynamic_vat_pct", None)
    moved = {new: ere.pop(old) for old, new in _ERE_COMPENSATION_FIELDS.items() if old in ere}
    ere.pop("year", None)
    data = {**data, "ere": ere}
    if not moved:
        return data
    compensation = data.get("compensation")
    compensation = dict(compensation) if isinstance(compensation, dict) else {}
    for key, value in moved.items():
        compensation.setdefault(key, value)
    return {**data, "compensation": compensation}


def config_from_dict(data: dict[str, Any]) -> HemsConfig:
    data = _migrate_ere_compensation(data)
    base = APP_DEFAULT_CONFIG.model_dump(mode="json")
    merged = _deep_merge(base, data)

    # Migratie van de oude EnergyZero/ENTSO-E-configuraties. De bronkeuze wordt
    # niet stilzwijgend als definitief beschouwd: setup_completed blijft false,
    # zodat de wizard bij de volgende start wordt getoond.
    tariffs = merged.setdefault("tariffs", {})
    if isinstance(tariffs, dict):
        old_source = str(tariffs.get("price_source", "")).strip().lower()
        if old_source in ("energyzero", "entsoe", "fixed"):
            tariffs["price_source"] = PriceSource.EPEXPRIJZEN.value
            merged["setup_completed"] = False
        elif old_source == "manual":
            tariffs["contract_type"] = ContractType.FIXED.value
        for obsolete in ("price_api_url", "entsoe_token", "entsoe_area"):
            tariffs.pop(obsolete, None)

    return HemsConfig.model_validate(merged)


def strip_simulated_devices(config: HemsConfig) -> HemsConfig:
    """Verwijder eenmalig simulator-adapter en alle bijbehorende assets.

    De simulator blijft als plugin voor tests bestaan, maar hoort niet in een
    productieconfiguratie. Echte adapters en assets blijven ongemoeid. Als er
    geen batterij-, EV- of warmtepompasset overblijft, wordt de bijbehorende
    configuratie uitgezet zodat de UI geen spookapparaten toont.
    """
    data = config.model_dump(mode="json")
    assets = data.get("assets", [])
    used_adapters = {str(asset.get("adapter")) for asset in assets}
    # De simulator is altijd test-only. De oude lege DSMR/OCPP/Modbus/HA/SG-
    # placeholders worden alleen opgeruimd als ze uitgeschakeld zijn en geen
    # assets beheren; een echt geconfigureerde adapter blijft dus staan.
    placeholder_types = {"dsmr_p1", "ocpp", "modbus", "ha_bridge", "sg_ready"}
    removed_ids: set[str] = set()
    kept_adapters: list[dict] = []
    for adapter in data.get("adapters", []):
        adapter_id = str(adapter.get("id"))
        adapter_type = str(adapter.get("type"))
        if adapter_type == "simulator":
            removed_ids.add(adapter_id)
            continue
        if adapter_type in placeholder_types and not adapter.get("enabled") and adapter_id not in used_adapters:
            removed_ids.add(adapter_id)
            continue
        kept_adapters.append(adapter)
    if not removed_ids:
        return config
    data["adapters"] = kept_adapters
    data["assets"] = [asset for asset in assets if str(asset.get("adapter")) not in removed_ids]
    assets = data.get("assets", [])
    if not any(asset.get("kind") == AssetKind.BATTERY.value for asset in assets):
        data.setdefault("battery", {})["enabled"] = False
    if not any(asset.get("kind") == AssetKind.EV_CHARGER.value for asset in assets):
        data.setdefault("ev", {})["enabled"] = False
    if not any(asset.get("kind") == AssetKind.HEAT_PUMP.value for asset in assets):
        data.setdefault("heat_pump", {})["enabled"] = False
    data.setdefault("ui", {})["show_demo_banner"] = False
    return HemsConfig.model_validate(data)


def normalize_homewizard_config(config: HemsConfig) -> HemsConfig:
    """Corrigeer de TLS-hostnaam van bestaande HomeWizard-configuraties.

    HomeWizard noemt de P1 Meter in de API ``HWE-P1``, maar in het certificaat
    ``p1dongle``. Een oude configuratie kan daardoor een ongeldige
    ``tls_hostname`` bevatten; normaliseer die zonder de token aan te raken.
    """
    data = config.model_dump(mode="json")
    changed = False
    for adapter in data.get("adapters", []):
        if adapter.get("type") != "homewizard_p1":
            continue
        options = adapter.setdefault("options", {})
        serial = str(options.get("serial", "")).strip().lower()
        if options.get("product_type") != "p1dongle":
            options["product_type"] = "p1dongle"
            changed = True
        if serial:
            expected = f"appliance/p1dongle/{serial}"
            if options.get("tls_hostname") != expected:
                options["tls_hostname"] = expected
                changed = True
    return HemsConfig.model_validate(data) if changed else config


def load_config(path: Path | None = None) -> HemsConfig:
    config_path = path or Settings().resolved_config_file
    if not config_path.exists():
        return APP_DEFAULT_CONFIG.model_copy(deep=True)
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return APP_DEFAULT_CONFIG.model_copy(deep=True)
    return normalize_homewizard_config(strip_simulated_devices(config_from_dict(raw)))


def heat_pump_is_controllable(config: HemsConfig) -> bool:
    """Of een warmtepomp-asset daadwerkelijk door de optimizer bestuurd kan worden.

    Een alleen-lezen koppeling (zoals Weheat) heeft geen ``SET_ON_OFF`` of
    ``SG_READY``. Zo'n pomp hoort in de vaste last van de forecast en niet in de
    planner; anders plant de MPC alsof de pomp niets verbruikt.
    """
    for asset in config.assets:
        if asset.kind is not AssetKind.HEAT_PUMP:
            continue
        if Capability.SET_ON_OFF in asset.capabilities or Capability.SG_READY in asset.capabilities:
            return True
    return False


def save_config(config: HemsConfig, path: Path | None = None) -> None:
    config_path = path or Settings().resolved_config_file
    config_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = config_path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(config.model_dump(mode="json"), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    temporary.replace(config_path)


def apply_ha_options(config: HemsConfig, options_path: Path) -> HemsConfig:
    """Pas Home Assistant App-opties toe op de configuratie.

    De Supervisor schrijft opties naar ``/data/options.json``. Onbekende of lege
    waarden laten de bestaande configuratie ongemoeid.
    """
    if not options_path.exists():
        return config
    try:
        options = json.loads(options_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return config
    data = config.model_dump(mode="json")

    def set_if(key: str, section: str, field: str, transform: Any = None) -> None:
        value = options.get(key)
        if value in (None, "", []):
            return
        if transform is not None:
            try:
                value = transform(value)
            except (TypeError, ValueError):
                return
        data.setdefault(section, {})[field] = value

    set_if("grid_operator", "grid", "operator")
    set_if("fuse_a", "grid", "fuse_a", float)
    set_if("battery_capacity_kwh", "battery", "capacity_kwh", float)
    set_if("battery_max_charge_w", "battery", "max_charge_w", float)
    set_if("battery_allow_grid_charge", "battery", "allow_grid_charge", bool)
    set_if("ev_target_soc", "ev", "target_soc_pct", float)
    set_if("ev_departure_time", "ev", "departure_time")
    set_if("ev_max_current_a", "ev", "max_current_a", float)
    set_if("pv_kwp", "forecast", "pv_kwp", float)
    set_if("pv_tilt", "forecast", "tilt_deg", float)
    set_if("pv_azimuth", "forecast", "azimuth_deg", float)
    set_if("latitude", "forecast", "latitude", float)
    set_if("longitude", "forecast", "longitude", float)
    set_if("forecast_provider", "forecast", "pv_provider")
    set_if("compensation_rate", "compensation", "rate_eur_kwh", float)
    set_if("compensation_enabled", "compensation", "enabled", bool)
    set_if("dry_run", "optimizer", "dry_run", bool)
    set_if("demo", "ui", "show_demo_banner", bool)

    if options.get("demo") is False:
        for adapter in data.get("adapters", []):
            if adapter.get("type") == "simulator":
                adapter["enabled"] = False

    return HemsConfig.model_validate(data)


def env_overrides() -> dict[str, Any]:
    """Optionele env-overrides voor containeromgevingen zonder UI-stap."""
    overrides: dict[str, Any] = {}
    if os.getenv("HEMS_DEMO", "").lower() in ("0", "false", "no"):
        overrides.setdefault("adapters", [])
    return overrides
