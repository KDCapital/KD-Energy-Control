from __future__ import annotations

import json
from pathlib import Path

import pytest

from hems.config import (
    APP_DEFAULT_CONFIG,
    DEFAULT_CONFIG,
    apply_ha_options,
    capacity_tariff_for,
    config_from_dict,
    load_config,
    normalize_homewizard_config,
    strip_simulated_devices,
    tax_table_for,
)
from hems.core.domain import AssetConfig, AssetKind, AssetLimits


def test_tax_tables_and_capacity_tariffs() -> None:
    assert tax_table_for(2026).energy_tax_electricity_incl_vat == pytest.approx(0.1108)
    assert tax_table_for(2027).energy_tax_electricity_incl_vat == pytest.approx(0.1065)
    assert tax_table_for(2030).year == 2027
    assert capacity_tariff_for("liander", 2027).light_connection_eur_year_excl_vat == pytest.approx(382.52)
    assert capacity_tariff_for("onbekend", 2027) is None


def test_ha_options_override_and_disable_simulator(tmp_path: Path) -> None:
    options = {
        "demo": False,
        "strategy": "peak_guard",
        "tax_year": 2027,
        "grid_operator": "enexis",
        "fuse_a": 35,
        "battery_capacity_kwh": 15.5,
        "ev_departure_time": "06:15",
        "pv_kwp": 6.5,
        "dry_run": True,
    }
    path = tmp_path / "options.json"
    path.write_text(json.dumps(options), encoding="utf-8")
    config = apply_ha_options(DEFAULT_CONFIG, path)
    assert config.optimizer.strategy.value == "cost_minimization"  # strategie is UI-beheerd
    assert config.tariffs.tax_year is None  # tariefkeuzes lopen via de wizard
    assert config.grid.operator == "enexis"
    assert config.grid.fuse_a == 35
    assert config.battery.capacity_kwh == pytest.approx(15.5)
    assert config.ev.departure_time == "06:15"
    assert config.forecast.pv_kwp == pytest.approx(6.5)
    assert config.optimizer.dry_run is True
    simulator = next(adapter for adapter in config.adapters if adapter.type == "simulator")
    assert simulator.enabled is False


def test_config_rejects_unknown_adapter_reference() -> None:
    data = DEFAULT_CONFIG.model_dump(mode="json")
    data["assets"].append(
        AssetConfig(
            id="wees",
            name="Wees",
            kind=AssetKind.SMART_PLUG,
            adapter="bestaat-niet",
            limits=AssetLimits(),
        ).model_dump(mode="json")
    )
    with pytest.raises(ValueError):
        config_from_dict(data)


def test_config_roundtrip() -> None:
    data = DEFAULT_CONFIG.model_dump(mode="json")
    config = config_from_dict(data)
    assert config.site.name == DEFAULT_CONFIG.site.name
    assert len(config.adapters) == len(DEFAULT_CONFIG.adapters)


def test_manual_source_forces_fixed_contract() -> None:
    data = DEFAULT_CONFIG.model_dump(mode="json")
    data["tariffs"]["price_source"] = "manual"
    data["tariffs"]["contract_type"] = "dynamic_quarter"
    config = config_from_dict(data)
    assert config.tariffs.contract_type.value == "fixed"
    assert config.tariffs.price_source.value == "manual"


def test_legacy_energy_sources_are_migrated_and_require_setup() -> None:
    data = DEFAULT_CONFIG.model_dump(mode="json")
    data["tariffs"]["price_source"] = "energyzero"
    data["tariffs"]["price_api_url"] = "https://example.invalid"
    data["tariffs"]["entsoe_token"] = "oud"
    config = config_from_dict(data)
    assert config.tariffs.price_source.value == "epexprijzen"
    assert config.setup_completed is False
    dumped = config.tariffs.model_dump()
    assert "price_api_url" not in dumped
    assert "entsoe_token" not in dumped


def test_legacy_ere_compensation_is_migrated_to_compensation_section() -> None:
    data = DEFAULT_CONFIG.model_dump(mode="json")
    data.pop("compensation", None)
    data["ere"].update(
        {
            "enabled": True,
            "compensation_mode": "dynamic",
            "rate_eur_kwh": 0.05,
            "dynamic_vat_pct": 21.0,
            "dynamic_surcharge_eur_kwh": 0.1,
            "dynamic_interval": "quarter",
            "backup_rate_eur_kwh": 0.2,
            "require_mid_meter": False,
            "year": 2026,
        }
    )
    config = config_from_dict(data)
    compensation = config.compensation
    assert compensation.enabled is True
    assert compensation.mode == "dynamic"
    assert compensation.rate_eur_kwh == pytest.approx(0.05)
    assert compensation.dynamic_surcharge_pct == pytest.approx(21.0)
    assert compensation.dynamic_surcharge_eur_kwh == pytest.approx(0.1)
    assert compensation.dynamic_interval == "quarter"
    assert compensation.backup_rate_eur_kwh == pytest.approx(0.2)
    assert compensation.require_mid_meter is False
    dumped_ere = config.ere.model_dump()
    for obsolete in (
        "enabled",
        "compensation_mode",
        "rate_eur_kwh",
        "dynamic_surcharge_pct",
        "dynamic_vat_pct",
        "require_mid_meter",
        "year",
    ):
        assert obsolete not in dumped_ere


def test_production_default_has_no_simulated_devices() -> None:
    assert APP_DEFAULT_CONFIG.assets == []
    assert not any(adapter.type == "simulator" for adapter in APP_DEFAULT_CONFIG.adapters)
    assert APP_DEFAULT_CONFIG.battery.enabled is False
    assert APP_DEFAULT_CONFIG.ev.enabled is False


def test_strip_simulated_devices_removes_demo_assets(tmp_path: Path) -> None:
    stripped = strip_simulated_devices(DEFAULT_CONFIG)
    assert not any(adapter.type == "simulator" for adapter in stripped.adapters)
    assert stripped.assets == []
    assert all(asset.adapter != "sim" for asset in stripped.assets)
    assert stripped.battery.enabled is False
    assert stripped.ev.enabled is False


def test_load_config_first_start_is_empty(tmp_path: Path) -> None:
    config = load_config(tmp_path / "bestaat-niet.json")
    assert config.assets == []
    assert not any(adapter.type == "simulator" for adapter in config.adapters)


def test_load_config_upgrade_strips_simulator(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(DEFAULT_CONFIG.model_dump(mode="json")), encoding="utf-8")
    config = load_config(path)
    assert not any(adapter.type == "simulator" for adapter in config.adapters)
    assert config.assets == []
    assert config.battery.enabled is False
    assert config.ev.enabled is False


def test_homewizard_tls_hostname_is_normalized() -> None:
    data = APP_DEFAULT_CONFIG.model_dump(mode="json")
    data["adapters"].append(
        {
            "id": "hw",
            "type": "homewizard_p1",
            "enabled": True,
            "options": {
                "host": "192.0.2.10",
                "serial": "5C2FAF49137A",
                "product_type": "HWE-P1",
                "tls_hostname": "appliance/HWE-P1/5C2FAF49137A",
            },
        }
    )
    config = normalize_homewizard_config(config_from_dict(data))
    adapter = next(item for item in config.adapters if item.id == "hw")
    assert adapter.options["product_type"] == "p1dongle"
    assert adapter.options["tls_hostname"] == "appliance/p1dongle/5c2faf49137a"


def test_load_config_removes_disabled_placeholders(tmp_path: Path) -> None:
    data = APP_DEFAULT_CONFIG.model_dump(mode="json")
    data["adapters"] = [
        {"id": "dsmr", "type": "dsmr_p1", "enabled": False, "options": {}},
        {"id": "ocpp", "type": "ocpp", "enabled": False, "options": {}},
        {"id": "modbus", "type": "modbus", "enabled": False, "options": {}},
    ]
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    config = load_config(path)
    assert config.adapters == []
    assert config.assets == []



def test_ev_config_creates_default_vehicle_schedule() -> None:
    from hems.config import EvConfig

    cfg = EvConfig(vehicle="Tesla", battery_capacity_kwh=75, target_soc_pct=70, departure_time="06:45")
    assert len(cfg.vehicles) == 1
    assert cfg.active_profile.name == "Tesla"
    assert cfg.active_profile.capacity_kwh == 75
    assert cfg.active_profile.schedule["mon"] == "06:45"
    assert cfg.active_profile.schedule["sun"] == "06:45"


def test_legacy_horizon_option_is_ignored() -> None:
    data = DEFAULT_CONFIG.model_dump(mode="json")
    data["optimizer"]["horizon_h"] = 72
    config = config_from_dict(data)
    assert "horizon_h" not in config.optimizer.model_dump()
