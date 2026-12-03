from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from hems.api.app import create_app
from hems.config import APP_DEFAULT_CONFIG, Settings
from hems.core.domain import AssetKind, Capability
from hems.core.ledger import LedgerStore
from hems.plugins.contract import DiscoveredDevice
from hems.plugins.ha_bridge.discovery import candidate_urls, normalize_url
from hems.plugins.ha_bridge.mapping import map_heat_pump
from hems.plugins.ha_bridge.plugin import HABridgePlugin
from hems.plugins.weheat.plugin import WeheatPlugin
from hems.runtime.engine import HemsRuntime
from hems.storage.database import Database

ENTITIES = [
    {"entity_id": "sensor.weheat_power_input", "name": "Power input", "translation_key": "power_input", "state": "1240", "device_class": "power", "unit": "W"},
    {"entity_id": "sensor.weheat_power_output", "name": "Power output", "translation_key": "power_output", "state": "4100", "device_class": "power", "unit": "W"},
    {"entity_id": "sensor.weheat_cop", "name": "COP", "translation_key": "cop", "state": "3.31", "device_class": "", "unit": ""},
    {"entity_id": "sensor.weheat_water_inlet", "name": "Water inlet", "translation_key": "water_inlet_temperature", "state": "34.2", "device_class": "temperature", "unit": "°C"},
    {"entity_id": "sensor.weheat_water_outlet", "name": "Water outlet", "translation_key": "water_outlet_temperature", "state": "38.1", "device_class": "temperature", "unit": "°C"},
    {"entity_id": "sensor.weheat_outside", "name": "Outside", "translation_key": "outside_temperature", "state": "3.4", "device_class": "temperature", "unit": "°C"},
    {"entity_id": "sensor.weheat_state", "name": "State", "translation_key": "heat_pump_state", "state": "heating", "device_class": "enum", "unit": ""},
    {"entity_id": "sensor.weheat_electricity", "name": "Electricity used", "translation_key": "electricity_used", "state": "9874.9", "device_class": "energy", "unit": "kWh"},
    {"entity_id": "sensor.weheat_heat", "name": "Energy output", "translation_key": "energy_output", "state": "28421.8", "device_class": "energy", "unit": "kWh"},
    {"entity_id": "sensor.weheat_electricity_heating", "name": "Electricity used heating", "translation_key": "electricity_used_heating", "state": "5717", "device_class": "energy", "unit": "kWh"},
]


def test_normalize_url_respects_explicit_scheme_and_port() -> None:
    assert normalize_url("10.0.10.10") == "http://10.0.10.10:8123"
    assert normalize_url("homeassistant.local:8123") == "http://homeassistant.local:8123"
    assert normalize_url("http://10.0.10.10") == "http://10.0.10.10"
    assert normalize_url("http://10.0.10.10:80") == "http://10.0.10.10:80"
    assert normalize_url("https://ha.example.com") == "https://ha.example.com"
    assert normalize_url("http://ha.local:8123/") == "http://ha.local:8123"
    assert candidate_urls("10.0.10.10") == [
        "http://10.0.10.10:8123",
        "http://10.0.10.10",
    ]
    assert candidate_urls("http://10.0.10.10") == [
        "http://10.0.10.10",
        "http://10.0.10.10:8123",
    ]


def test_mapping_prefers_translation_keys_and_keeps_decoys_unmapped() -> None:
    mapping, unmapped = map_heat_pump(ENTITIES)
    assert mapping["hp_power_in"] == "sensor.weheat_power_input"
    assert mapping["hp_power_out"] == "sensor.weheat_power_output"
    assert mapping["hp_cop"] == "sensor.weheat_cop"
    assert mapping["hp_water_out"] == "sensor.weheat_water_outlet"
    assert mapping["hp_air_in"] == "sensor.weheat_outside"
    assert mapping["hp_state"] == "sensor.weheat_state"
    assert mapping["hp_energy_electric"] == "sensor.weheat_electricity"
    assert mapping["hp_energy_heat"] == "sensor.weheat_heat"
    assert [entity["entity_id"] for entity in unmapped] == ["sensor.weheat_electricity_heating"]


def test_mapping_falls_back_to_entity_id_keywords() -> None:
    entities = [
        {"entity_id": "sensor.blackbird_power_input", "name": "Input", "translation_key": "", "state": "900"},
        {"entity_id": "sensor.blackbird_cop", "name": "COP", "translation_key": "", "state": "3.0"},
        {"entity_id": "sensor.blackbird_outside_temperature", "name": "Buiten", "translation_key": "", "state": "5"},
    ]
    mapping, _unmapped = map_heat_pump(entities)
    assert mapping["hp_power_in"] == "sensor.blackbird_power_input"
    assert mapping["hp_cop"] == "sensor.blackbird_cop"
    assert mapping["hp_air_in"] == "sensor.blackbird_outside_temperature"


def test_weheat_plugin_filters_on_integration(monkeypatch) -> None:
    calls: list[str | None] = []

    async def fake_list(url: str, token: str, *, platform=None, **kwargs):
        calls.append(platform)
        return [
            {
                "id": "weheat:device-1",
                "platform": "weheat",
                "device_id": "device-1",
                "name": "Weheat Blackbird",
                "manufacturer": "Weheat",
                "model": "P60",
                "entity_count": 21,
            }
        ]

    monkeypatch.setattr("hems.plugins.weheat.plugin.list_devices", fake_list)
    plugin = WeheatPlugin()
    result = asyncio.run(plugin.preview({"url": "10.0.10.10", "token": "t"}))
    assert result["ok"] is True
    assert calls == ["weheat"]
    assert result["devices"][0]["platform"] == "weheat"


def test_weheat_plugin_reports_missing_integration(monkeypatch) -> None:
    async def fake_list(url: str, token: str, **kwargs):
        return []

    monkeypatch.setattr("hems.plugins.weheat.plugin.list_devices", fake_list)
    plugin = WeheatPlugin()
    result = asyncio.run(plugin.preview({"url": "http://ha", "token": "t"}))
    assert result["ok"] is False
    assert "Weheat" in result["message"]


def test_weheat_plugin_maps_only_weheat_device(monkeypatch) -> None:
    async def fake_discover(url: str, token: str, selection: str, **kwargs):
        return {
            "selection": selection,
            "platform": "weheat",
            "device_id": "device-1",
            "name": "Weheat Blackbird",
            "manufacturer": "Weheat",
            "model": "P60",
            "entities": ENTITIES,
        }

    monkeypatch.setattr("hems.plugins.weheat.plugin.discover_device", fake_discover)
    plugin = WeheatPlugin()
    result = asyncio.run(
        plugin.preview({"url": "http://ha", "token": "t", "device_id": "weheat:device-1"})
    )
    assert result["ok"] is True
    assert result["options"]["integration"] == "weheat"
    assert result["options"]["entities"]["hp_power_in"] == "sensor.weheat_power_input"


def test_plugin_preview_lists_devices(monkeypatch) -> None:
    async def fake_list(url: str, token: str, **kwargs):
        assert url == "http://ha.local:8123"
        return [
            {
                "id": "weheat:device-1",
                "platform": "weheat",
                "device_id": "device-1",
                "name": "Weheat Blackbird",
                "manufacturer": "Weheat",
                "model": "P60",
                "entity_count": 21,
            }
        ]

    monkeypatch.setattr("hems.plugins.ha_bridge.plugin.list_devices", fake_list)
    plugin = HABridgePlugin()
    result = asyncio.run(plugin.preview({"url": "http://ha.local:8123", "token": "t"}))
    assert result["ok"] is True
    assert result["devices"][0]["platform"] == "weheat"
    assert "Kies" in result["message"]


def test_plugin_preview_maps_entities_and_builds_options(monkeypatch) -> None:
    async def fake_discover(url: str, token: str, selection: str, **kwargs):
        assert selection == "weheat:device-1"
        return {
            "selection": selection,
            "platform": "weheat",
            "device_id": "device-1",
            "name": "Weheat Blackbird",
            "manufacturer": "Weheat",
            "model": "P60",
            "entities": ENTITIES,
        }

    monkeypatch.setattr("hems.plugins.ha_bridge.plugin.discover_device", fake_discover)
    plugin = HABridgePlugin()
    result = asyncio.run(
        plugin.preview({"url": "http://ha.local:8123", "token": "t", "device_id": "weheat:device-1"})
    )
    assert result["ok"] is True
    assert result["mapped"] >= 8
    assert result["options"]["device_name"] == "Weheat Blackbird"
    assert result["options"]["entities"]["hp_power_in"] == "sensor.weheat_power_input"
    assert result["values"]["COP"] == 3.31


def test_plugin_default_assets_are_read_only() -> None:
    plugin = HABridgePlugin()
    device = DiscoveredDevice(
        plugin_id="ha_bridge",
        device_id="wehat",
        host="",
        metadata={
            "device_name": "Weheat Blackbird",
            "manufacturer": "Weheat",
            "model": "P60",
            "entities": {"hp_power_in": "sensor.x"},
        },
    )
    assets = plugin.default_assets(device)
    assert len(assets) == 1
    asset = assets[0]
    assert asset.kind is AssetKind.HEAT_PUMP
    assert asset.name == "Weheat Blackbird"
    assert Capability.SET_ON_OFF not in asset.capabilities
    assert Capability.MEASURE_POWER in asset.capabilities


def _api_client(tmp_path: Path) -> tuple[TestClient, HemsRuntime]:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'ha.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    runtime = HemsRuntime(settings, config, store)
    return TestClient(create_app(runtime, settings, store, start_runtime=False)), runtime


def test_preview_api_keeps_token_from_options(tmp_path, monkeypatch) -> None:
    captured: dict = {}

    class FakePlugin:
        manifest = SimpleNamespace(setup={"mode": "discover"})

        async def preview(self, options):
            captured.update(options)
            return {"ok": False, "message": "test"}

    monkeypatch.setattr("hems.api.app.plugin_for", lambda plugin_id: FakePlugin())
    client, _runtime = _api_client(tmp_path)
    with client:
        response = client.post(
            "/api/setup/preview",
            json={
                "plugin_id": "ha_bridge",
                "options": {"url": "10.0.10.10", "token": "ha-token"},
            },
        )
    assert response.status_code == 200
    assert captured["url"] == "10.0.10.10"
    assert captured["token"] == "ha-token"


def test_setup_complete_hostless_ha_bridge(tmp_path) -> None:
    client, runtime = _api_client(tmp_path)
    with client:
        response = client.post(
            "/api/setup/complete",
            json={
                "plugin_id": "ha_bridge",
                "host": "",
                "options": {
                    "url": "http://ha.local:8123",
                    "token": "ha-token",
                    "device_id": "weheat:device-1",
                    "integration": "weheat",
                    "device_name": "Weheat Blackbird",
                    "manufacturer": "Weheat",
                    "model": "P60",
                    "entities": {"hp_power_in": "sensor.weheat_power_input"},
                },
            },
        )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["assets"] == ["heat_pump"]
    adapter = next(item for item in runtime.config.adapters if item.id == data["adapter_id"])
    assert adapter.type == "ha_bridge"
    assert adapter.options["entities"]["hp_power_in"] == "sensor.weheat_power_input"
    assert adapter.options["token"] == "ha-token"
    asset = next(item for item in runtime.config.assets if item.kind is AssetKind.HEAT_PUMP)
    assert asset.name == "Weheat Blackbird"
    assert runtime.config.heat_pump.asset_id == "heat_pump"


def test_setup_assets_proposal_and_custom_names(tmp_path) -> None:
    client, runtime = _api_client(tmp_path)
    with client:
        proposed = client.post(
            "/api/setup/assets",
            json={"plugin_id": "weheat", "options": {"device_name": "Mijn Weheat"}},
        )
        assert proposed.status_code == 200
        assert proposed.json()["assets"][0]["name"] == "Mijn Weheat"

        raedian = client.post("/api/setup/assets", json={"plugin_id": "raedian", "options": {}})
        assert raedian.json()["assets"][0]["id"] == "ev_charger"

        complete = client.post(
            "/api/setup/complete",
            json={
                "plugin_id": "raedian",
                "host": "127.0.0.1",
                "port": 1,
                "options": {},
                "asset_names": {"ev_charger": "Laadpaal oprit"},
            },
        )
    assert complete.status_code == 200, complete.text
    adapter_id = complete.json()["adapter_id"]
    asset = next(item for item in runtime.config.assets if item.adapter == adapter_id)
    assert asset.name == "Laadpaal oprit"

    with client:
        updated = client.put(
            f"/api/setup/devices/{adapter_id}",
            json={
                "plugin_id": "raedian",
                "host": "127.0.0.1",
                "port": 1,
                "options": {},
                "asset_names": {"ev_charger": "Laadpaal garage"},
            },
        )
    assert updated.status_code == 200, updated.text
    asset = next(item for item in runtime.config.assets if item.adapter == adapter_id)
    assert asset.name == "Laadpaal garage"
