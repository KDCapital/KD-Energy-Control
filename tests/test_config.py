from __future__ import annotations

import json
from pathlib import Path

import pytest

from hems.config import DEFAULT_CONFIG, apply_ha_options, capacity_tariff_for, config_from_dict, tax_table_for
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
    assert config.optimizer.strategy.value == "peak_guard"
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
