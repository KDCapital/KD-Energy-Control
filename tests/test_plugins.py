from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from hems.api.app import create_app
from hems.config import APP_DEFAULT_CONFIG, AdapterConfig, Settings
from hems.core.domain import (
    AssetConfig,
    AssetKind,
    AssetLimits,
    Capability,
    CommandAction,
    ControlCommand,
    DeviceHealth,
)
from hems.core.ledger import LedgerStore
from hems.core.timeutil import UTC
from hems.plugins.alfen.adapter import AlfenAdapter
from hems.plugins.deye.adapter import DeyeAdapter
from hems.plugins.deye.profiles import profile_for
from hems.plugins.homewizard_p1.adapter import HomeWizardP1Adapter
from hems.plugins.homewizard_p1.discovery import _device_from_props
from hems.plugins.homewizard_p1.models import normalize_v1_measurement, parse_measurement
from hems.plugins.raedian.adapter import RaedianAdapter
from hems.plugins.registry import get_plugins, plugin_manifests
from hems.runtime.engine import HemsRuntime
from hems.storage.database import Database


def test_plugin_registry_contains_all_builtins() -> None:
    plugins = get_plugins()
    assert set(plugins) == {
        "deye",
        "alfen",
        "homewizard_p1",
        "raedian",
        "simulator",
        "dsmr_p1",
        "ocpp",
        "modbus",
        "ha_bridge",
        "sg_ready",
    }
    manifests = {manifest.id: manifest for manifest in plugin_manifests()}
    assert manifests["homewizard_p1"].discovery is True
    assert manifests["homewizard_p1"].kinds == (AssetKind.GRID_METER,)


def test_homewizard_mapping_and_stale_behavior() -> None:
    adapter_config = AdapterConfig(
        id="hw",
        type="homewizard_p1",
        enabled=True,
        options={"host": "192.0.2.10", "token": "secret", "serial": "AABBCCDDEEFF"},
    )
    asset = AssetConfig(
        id="grid",
        name="HomeWizard P1",
        kind=AssetKind.GRID_METER,
        adapter="hw",
        capabilities=[Capability.MEASURE_POWER, Capability.MEASURE_ENERGY, Capability.MEASURE_PHASES],
        limits=AssetLimits(phases=3),
    )
    adapter = HomeWizardP1Adapter(adapter_config, [asset])
    adapter._measurement = parse_measurement(
        {
            "unique_id": "AABBCCDDEEFF",
            "energy_import_kwh": 123.456,
            "energy_export_kwh": 12.5,
            "power_w": 400.0,
            "power_l1_w": 200.0,
            "power_l2_w": 300.0,
            "power_l3_w": -100.0,
            "voltage_l1_v": 230.0,
            "current_l1_a": 0.9,
            "current_l2_a": 1.3,
            "current_l3_a": -0.5,
            "tariff": 1,
            "external": [{"type": "gas_meter", "value": 42.25, "unit": "m3", "timestamp": "2026-11-28T12:00:00"}],
        }
    )
    adapter._last_ok = datetime.now(UTC)
    import asyncio

    snapshot = asyncio.run(adapter.read())
    assert snapshot.meter is not None
    meter = snapshot.meter
    assert meter.power_import_w == 400.0
    assert meter.import_energy_kwh == 123.456
    assert meter.export_energy_kwh == 12.5
    assert meter.gas_m3 == 42.25
    assert meter.current_l3_a == 0.5
    assert meter.phases == 3
    assert snapshot.states[0].online is True

    adapter._last_ok = datetime.now(UTC) - timedelta(seconds=20)
    stale = asyncio.run(adapter.read())
    assert stale.meter is None
    assert stale.states[0].online is False


class _FakeInfo:
    properties = {
        b"product_type": b"p1dongle",
        b"product_name": b"P1 Meter",
        b"serial": b"AABBCCDDEEFF",
        b"id": b"appliance/p1dongle/AABBCCDDEEFF",
        b"api_version": b"2",
    }
    port = 443

    @staticmethod
    def parsed_addresses() -> list[str]:
        return ["192.0.2.10"]


def test_homewizard_mdns_props_to_discovered_device() -> None:
    device = _device_from_props(_FakeInfo())
    assert device is not None
    assert device.plugin_id == "homewizard_p1"
    assert device.host == "192.0.2.10"
    assert device.serial == "AABBCCDDEEFF"
    assert device.port == 443
    assert device.metadata["source"] == "mdns"


def test_discovery_add_endpoint_creates_adapter_and_asset(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'discovery.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    runtime = HemsRuntime(settings, config, store)
    client = TestClient(create_app(runtime, settings, store, start_runtime=False))
    with client:
        plugins = client.get("/api/plugins").json()["plugins"]
        assert any(plugin["id"] == "homewizard_p1" for plugin in plugins)
        response = client.post(
            "/api/discovery/add",
            json={
                "plugin_id": "homewizard_p1",
                "host": "192.0.2.10",
                "serial": "AABBCCDDEEFF",
                "product": "P1 Meter",
                "token": "paired-token",
                "name": "Meterkast",
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["ok"] is True
        assert data["restart_required"] is False
        assert data["asset_id"] == "grid"
        assert runtime.adapters.adapters.get(data["adapter_id"]) is not None
        devices = client.get("/api/devices").json()["devices"]
        assert any(device["config"]["kind"] == "grid_meter" for device in devices)
        assert runtime.config.asset("grid") is not None


def test_homewizard_pairing_flow_without_network(monkeypatch) -> None:
    from hems.plugins.homewizard_p1 import discovery as discovery_module

    class FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            self.token = ""

        async def request_token(self):
            return 403, {"error": "user:creation-not-enabled"}

        async def device_info(self):
            return {"product_name": "P1 Meter", "product_type": "p1dongle", "serial": "AABBCCDDEEFF", "api_version": "2.0.0"}

        async def close(self) -> None:
            return None

    monkeypatch.setattr(discovery_module, "HomeWizardClient", FakeClient)
    import asyncio

    result = asyncio.run(discovery_module.HomeWizardDiscovery().pair("192.0.2.10"))
    assert result.status == "button_required"

    class PairedClient(FakeClient):
        async def request_token(self):
            return 200, {"token": "paired-token"}

    monkeypatch.setattr(discovery_module, "HomeWizardClient", PairedClient)
    paired = asyncio.run(discovery_module.HomeWizardDiscovery().pair("192.0.2.10"))
    assert paired.status == "paired"
    assert paired.token == "paired-token"
    assert paired.device is not None
    assert paired.device.serial == "AABBCCDDEEFF"


def test_homewizard_certificate_hostname_uses_p1dongle() -> None:
    from hems.plugins.homewizard_p1.client import tls_hostname

    assert tls_hostname("5c2faf49137a", "HWE-P1") == "appliance/p1dongle/5c2faf49137a"
    assert tls_hostname("5c2faf49137a", "p1dongle") == "appliance/p1dongle/5c2faf49137a"


def test_homewizard_mdns_p1_uses_certificate_product_name() -> None:
    class ApiP1Info(_FakeInfo):
        properties = {
            b"product_type": b"HWE-P1",
            b"product_name": b"P1 Meter",
            b"serial": b"5c2faf49137a",
            b"id": b"appliance/HWE-P1/5c2faf49137a",
            b"api_version": b"2.3.0",
        }

    device = _device_from_props(ApiP1Info())
    assert device is not None
    assert device.metadata["tls_hostname"] == "appliance/p1dongle/5c2faf49137a"


def test_delete_adapter_and_asset_endpoints(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'delete.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    runtime = HemsRuntime(settings, config, store)
    client = TestClient(create_app(runtime, settings, store, start_runtime=False))
    with client:
        added = client.post(
            "/api/discovery/add",
            json={"plugin_id": "homewizard_p1", "host": "192.0.2.10", "serial": "AABBCCDDEEFF", "token": "tok"},
        ).json()
        adapter_id = added["adapter_id"]
        asset_id = added["asset_id"]
        deleted_asset = client.delete(f"/api/assets/{asset_id}")
        assert deleted_asset.status_code == 200
        assert runtime.config.asset(asset_id) is None
        deleted_adapter = client.delete(f"/api/adapters/{adapter_id}")
        assert deleted_adapter.status_code == 200
        assert not any(adapter.id == adapter_id for adapter in runtime.config.adapters)
        assert adapter_id not in runtime.adapters.adapters
        assert client.delete(f"/api/adapters/{adapter_id}").status_code == 404


def test_homewizard_client_auto_resolves_certificate_hostname(monkeypatch) -> None:
    from hems.plugins.homewizard_p1 import client as client_module

    async def fake_discover(host, port, timeout_s=3.0, expected_serial=""):
        return "appliance/HWE-P1/5c2faf49137a", ["appliance/HWE-P1/5c2faf49137a"]

    monkeypatch.setattr(client_module, "discover_tls_hostname", fake_discover)
    client = client_module.HomeWizardClient(
        "192.0.2.10",
        serial="5c2faf49137a",
        tls_hostname_override="appliance/p1dongle/5c2faf49137a",
    )
    import asyncio

    asyncio.run(client._resolve_tls_hostname())
    assert client._hostname == "appliance/HWE-P1/5c2faf49137a"


def test_homewizard_client_derives_serial_from_certificate(monkeypatch) -> None:
    from hems.plugins.homewizard_p1 import client as client_module

    async def fake_discover(host, port, timeout_s=3.0, expected_serial=""):
        return "appliance/p1dongle/5c2faf49137a", ["appliance/p1dongle/5c2faf49137a"]

    monkeypatch.setattr(client_module, "discover_tls_hostname", fake_discover)
    client = client_module.HomeWizardClient("192.0.2.10", serial="", verify_tls=True)
    import asyncio

    asyncio.run(client._resolve_tls_hostname())
    assert client.serial == "5c2faf49137a"
    assert client._hostname == "appliance/p1dongle/5c2faf49137a"


def test_homewizard_v1_measurement_is_normalized() -> None:
    payload = normalize_v1_measurement(
        {
            "unique_id": "AABBCCDDEEFF",
            "smr_version": 5,
            "meter_model": "ISKRA",
            "total_power_import_kwh": 100.5,
            "total_power_export_kwh": 20.25,
            "active_power_w": -125.0,
            "active_power_l1_w": -125.0,
            "active_voltage_v": 230.0,
            "active_current_a": 0.54,
            "active_tariff": 2,
            "total_gas_m3": 12.5,
        }
    )
    measurement = parse_measurement(payload)
    assert measurement.import_total() == 100.5
    assert measurement.export_total() == 20.25
    assert measurement.power_w == -125.0
    assert measurement.current_l1_a == 0.54
    assert measurement.gas_m3() == 12.5


def test_homewizard_v1_mdns_props() -> None:
    class V1Info(_FakeInfo):
        properties = {
            b"product_type": b"HWE-P1",
            b"product_name": b"P1 Meter",
            b"serial": b"5c2faf49137a",
            b"api_enabled": b"1",
            b"path": b"/api/v1",
        }

    device = _device_from_props(V1Info(), "1")
    assert device is not None
    assert device.api_version == "1"
    assert device.port == 80
    assert device.auth_required is False
    assert device.metadata["path"] == "/api/v1"


def test_discovery_add_v1_creates_adapter_without_token(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'v1.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    runtime = HemsRuntime(settings, config, store)
    client = TestClient(create_app(runtime, settings, store, start_runtime=False))
    with client:
        response = client.post(
            "/api/discovery/add",
            json={
                "plugin_id": "homewizard_p1",
                "host": "192.0.2.10",
                "serial": "5c2faf49137a",
                "port": 80,
                "api_version": "1",
            },
        )
        assert response.status_code == 200
        adapter = next(item for item in runtime.config.adapters if item.id == response.json()["adapter_id"])
        assert adapter.options["api_version"] == "1"
        assert adapter.options["token"] == ""
        assert adapter.options["port"] == 80


def test_adapter_warnings_clear_after_recovery(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'warnings.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    runtime = HemsRuntime(settings, config, store)
    runtime._adapter_warnings = ["nog geen HomeWizard-meting"]
    assert "nog geen HomeWizard-meting" in runtime.status().warnings
    runtime._adapter_warnings = []
    assert "nog geen HomeWizard-meting" not in runtime.status().warnings


def test_deye_profile_and_read_only_states() -> None:
    profile = profile_for("deye-sun-12k-sg05lp3-eu-sm2")
    assert profile is not None
    assert profile.decode("battery_soc", [87]) == 87
    assert profile.decode("battery_voltage", [5120]) == 51.2
    assert profile.decode("battery_power", [0xFFFF]) == 1

    adapter_config = AdapterConfig(
        id="deye", type="deye", enabled=True,
        options={"host": "192.0.2.10", "profile": profile.id, "transport": "solarman_v5"},
    )
    pv = AssetConfig(id="pv", name="PV", kind=AssetKind.PV_INVERTER, adapter="deye", limits=AssetLimits(phases=3))
    battery = AssetConfig(id="battery", name="Battery", kind=AssetKind.BATTERY, adapter="deye", limits=AssetLimits(phases=1))
    adapter = DeyeAdapter(adapter_config, [pv, battery])
    adapter._values = {"pv1_power": 1000, "pv2_power": 500, "battery_power": 800, "battery_soc": 76, "battery_voltage": 51.2}
    adapter._raw_values = {"battery_soc": [76], "pv1_power": [1000]}
    import asyncio
    from datetime import datetime

    from hems.core.timeutil import UTC

    adapter._last_ok = datetime.now(UTC)
    snapshot = asyncio.run(adapter.read())
    assert snapshot.meter is None
    pv_state = next(state for state in snapshot.states if state.kind is AssetKind.PV_INVERTER)
    battery_state = next(state for state in snapshot.states if state.kind is AssetKind.BATTERY)
    assert pv_state.power_w == 1500
    assert battery_state.power_w == 800
    assert battery_state.soc_pct == 76
    diagnostics = adapter.diagnostics()
    assert diagnostics["plugin"] == "deye"
    assert any(point["raw"] == [76] for point in diagnostics["points"])


def test_setup_categories_and_models(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'setup.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    runtime = HemsRuntime(settings, APP_DEFAULT_CONFIG.model_copy(deep=True), store)
    client = TestClient(create_app(runtime, settings, store, start_runtime=False))
    with client:
        categories = client.get("/api/setup/categories").json()["categories"]
        assert any(item["id"] == "hybrid_inverter" for item in categories)
        plugins = client.get("/api/setup/plugins?category=hybrid_inverter").json()["plugins"]
        assert [item["id"] for item in plugins] == ["deye"]
        models = client.get("/api/setup/plugins/deye/models").json()
        assert models["models"][0]["id"] == "deye-sun-12k-sg05lp3-eu-sm2"


def test_setup_complete_deye_creates_pv_and_battery(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'deye-setup.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    runtime = HemsRuntime(settings, config, store)
    client = TestClient(create_app(runtime, settings, store, start_runtime=False))
    with client:
        response = client.post(
            "/api/setup/complete",
            json={
                "plugin_id": "deye",
                "model": "deye-sun-12k-sg05lp3-eu-sm2",
                "profile": "deye-sun-12k-sg05lp3-eu-sm2",
                "transport": "modbus_tcp",
                "host": "127.0.0.1",
                "port": 1,
                "unit_id": 1,
                "inverter_grid_fuse_a": 16,
                "inverter_grid_limit_a": 15,
                "inverter_load_fuse_a": 20,
                "inverter_load_limit_a": 18,
                "inverter_load_phases": 3,
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["ok"] is True
        assert set(data["assets"]) == {"pv", "battery"}
        assert runtime.config.battery.enabled is True
        adapter = next(item for item in runtime.config.adapters if item.id == data["adapter_id"])
        assert adapter.type == "deye"
        assert adapter.options["profile"] == "deye-sun-12k-sg05lp3-eu-sm2"
        assert adapter.options["inverter_grid_limit_a"] == 15
        assert adapter.options["inverter_load_fuse_a"] == 20


def test_deye_ct_meter_uses_three_phase_values() -> None:
    profile = profile_for("deye-sun-12k-sg05lp3-eu-sm2")
    assert profile is not None
    config = AdapterConfig(
        id="deye", type="deye", enabled=True,
        options={"host": "192.0.2.10", "profile": profile.id, "transport": "modbus_tcp", "ct_as_grid_meter": True},
    )
    grid = AssetConfig(id="grid_deye", name="Deye CT", kind=AssetKind.GRID_METER, adapter="deye", limits=AssetLimits(phases=3))
    adapter = DeyeAdapter(config, [grid])
    adapter._values = {
        "grid_power": 1500,
        "grid_l1_power": 500, "grid_l2_power": 600, "grid_l3_power": 400,
        "grid_l1_voltage": 230.0, "grid_l2_voltage": 231.0, "grid_l3_voltage": 229.0,
    }
    import asyncio
    from datetime import datetime

    from hems.core.timeutil import UTC

    adapter._last_ok = datetime.now(UTC)
    snapshot = asyncio.run(adapter.read())
    assert snapshot.meter is not None
    assert snapshot.meter.power_import_w == 1500
    assert snapshot.meter.phases == 3
    assert snapshot.meter.current_l1_a > 2
    assert any(state.kind is AssetKind.GRID_METER for state in snapshot.states)


def test_setup_complete_deye_ct_adds_grid_asset(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'deye-ct.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    runtime = HemsRuntime(settings, config, store)
    client = TestClient(create_app(runtime, settings, store, start_runtime=False))
    with client:
        response = client.post(
            "/api/setup/complete",
            json={
                "plugin_id": "deye",
                "model": "deye-sun-12k-sg05lp3-eu-sm2",
                "profile": "deye-sun-12k-sg05lp3-eu-sm2",
                "transport": "modbus_tcp",
                "host": "127.0.0.1",
                "port": 1,
                "ct_as_grid_meter": True,
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert "grid_deye" in data["assets"]
        adapter = next(item for item in runtime.config.adapters if item.id == data["adapter_id"])
        assert adapter.options["ct_as_grid_meter"] is True
        assert runtime.config.asset("grid_deye") is not None


def test_deye_ct_has_priority_over_p1() -> None:
    from hems.plugins.homewizard_p1.adapter import HomeWizardP1Adapter

    assert DeyeAdapter.meter_priority > HomeWizardP1Adapter.meter_priority
    assert HomeWizardP1Adapter.meter_priority > 0


def test_homewizard_diagnostics_redacts_token() -> None:
    adapter_config = AdapterConfig(
        id="hw", type="homewizard_p1", enabled=True,
        options={"host": "192.0.2.10", "token": "super-secret", "serial": "ABC"},
    )
    asset = AssetConfig(id="grid", name="P1", kind=AssetKind.GRID_METER, adapter="hw", limits=AssetLimits(phases=3))
    adapter = HomeWizardP1Adapter(adapter_config, [asset])
    adapter._last_raw = {"power_w": 123, "energy_import_kwh": 4.5}
    diagnostics = adapter.diagnostics()
    assert diagnostics["options"]["token"] == "***"
    assert diagnostics["raw"]["power_w"] == 123


def test_diagnostics_api_redacts_and_returns_404(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'diag.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    runtime = HemsRuntime(settings, APP_DEFAULT_CONFIG.model_copy(deep=True), store)
    client = TestClient(create_app(runtime, settings, store, start_runtime=False))
    with client:
        response = client.get("/api/diagnostics")
        assert response.status_code == 200
        assert response.json()["adapters"] == {}
        assert client.get("/api/diagnostics/onbekend").status_code == 404


def test_setup_update_changes_ip_and_ct(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'deye-update.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    runtime = HemsRuntime(settings, config, store)
    client = TestClient(create_app(runtime, settings, store, start_runtime=False))
    with client:
        added = client.post(
            "/api/setup/complete",
            json={
                "plugin_id": "deye",
                "model": "deye-sun-12k-sg05lp3-eu-sm2",
                "profile": "deye-sun-12k-sg05lp3-eu-sm2",
                "transport": "modbus_tcp",
                "host": "127.0.0.1",
                "port": 1,
                "ct_as_grid_meter": True,
            },
        ).json()
        adapter_id = added["adapter_id"]
        updated = client.put(
            f"/api/setup/devices/{adapter_id}",
            json={
                "plugin_id": "deye",
                "model": "deye-sun-12k-sg05lp3-eu-sm2",
                "profile": "deye-sun-12k-sg05lp3-eu-sm2",
                "transport": "modbus_tcp",
                "host": "192.0.2.20",
                "port": 502,
                "ct_as_grid_meter": False,
            },
        )
        assert updated.status_code == 200
        adapter = next(item for item in runtime.config.adapters if item.id == adapter_id)
        assert adapter.options["host"] == "192.0.2.20"
        assert adapter.options["ct_as_grid_meter"] is False
        assert not any(asset.adapter == adapter_id and asset.kind is AssetKind.GRID_METER for asset in runtime.config.assets)


def test_raedian_state_mapping() -> None:
    config = AdapterConfig(
        id="ev", type="raedian", enabled=True,
        options={"transport": "tcpip", "host": "192.0.2.20", "port": 502},
    )
    asset = AssetConfig(id="ev_charger", name="Auto", kind=AssetKind.EV_CHARGER, adapter="ev", limits=AssetLimits(phases=3))
    adapter = RaedianAdapter(config, [asset])
    adapter._values = {
        "status_code": 4, "power_w": 7200.0, "currents": [10.4, 10.4, 10.4],
        "voltages": [230.0, 231.0, 229.0], "phases": 3, "energy_kwh": 12.5,
    }
    import asyncio
    from datetime import datetime

    from hems.core.timeutil import UTC

    adapter._last_ok = datetime.now(UTC)
    snapshot = asyncio.run(adapter.read())
    state = snapshot.states[0]
    assert state.power_w == 7200.0
    assert state.extra["connected"] is True
    assert state.extra["charging"] is True
    assert state.phases == 3


def test_setup_categories_include_ev_charger(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'ev.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    runtime = HemsRuntime(settings, APP_DEFAULT_CONFIG.model_copy(deep=True), store)
    client = TestClient(create_app(runtime, settings, store, start_runtime=False))
    with client:
        categories = client.get("/api/setup/categories").json()["categories"]
        assert any(item["id"] == "ev_charger" for item in categories)
        plugins = client.get("/api/setup/plugins?category=ev_charger").json()["plugins"]
        assert {item["id"] for item in plugins} == {"alfen", "raedian"}


def test_raedian_writes_current_and_phase_mode() -> None:
    config = AdapterConfig(
        id="ev", type="raedian", enabled=True,
        options={"transport": "tcpip", "host": "192.0.2.20", "port": 502},
    )
    asset = AssetConfig(id="ev_charger", name="Auto", kind=AssetKind.EV_CHARGER, adapter="ev", limits=AssetLimits(phases=3))
    adapter = RaedianAdapter(config, [asset])

    class FakeTransport:
        def __init__(self) -> None:
            self.writes: list[tuple[int, list[int]]] = []

        async def write(self, address: int, values: list[int]) -> None:
            self.writes.append((address, values))

        async def write_single(self, address: int, value: int) -> None:
            self.writes.append((address, [value]))

    transport = FakeTransport()
    adapter._transport = transport  # type: ignore[assignment]
    adapter._last_ok = datetime.now(UTC)
    adapter._set_health(DeviceHealth.ONLINE)

    import asyncio

    from hems.core.domain import CommandAction, ControlCommand

    result = asyncio.run(adapter.apply(ControlCommand(asset_id="ev_charger", action=CommandAction.SET_CURRENT, value=10.0)))
    assert result.ok is True
    assert transport.writes[-1] == (0x8100, [0x0000, 0x2710])
    asyncio.run(adapter.apply(ControlCommand(asset_id="ev_charger", action=CommandAction.SET_PHASE_MODE, value=3)))
    assert transport.writes[-1] == (0x8102, [2])


def test_setup_complete_raedian_creates_ev_asset(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'raedian.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    runtime = HemsRuntime(settings, config, store)
    client = TestClient(create_app(runtime, settings, store, start_runtime=False))
    with client:
        response = client.post(
            "/api/setup/complete",
            json={
                "plugin_id": "raedian",
                "model": "raedian-neo",
                "transport": "tcpip",
                "host": "127.0.0.1",
                "port": 1,
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["assets"] == ["ev_charger"]
        assert runtime.config.ev.enabled is True
        adapter = next(item for item in runtime.config.adapters if item.id == data["adapter_id"])
        assert adapter.type == "raedian"


def test_raedian_rtu_over_tcp_transport() -> None:
    config = AdapterConfig(
        id="ev", type="raedian", enabled=True,
        options={"transport": "rtu_tcp", "host": "192.0.2.20", "port": 502},
    )
    asset = AssetConfig(id="ev_charger", name="Auto", kind=AssetKind.EV_CHARGER, adapter="ev", limits=AssetLimits(phases=3))
    adapter = RaedianAdapter(config, [asset])
    assert adapter._transport.rtu is True
    assert adapter.transport_name == "rtu_tcp"


def test_alfen_state_mapping() -> None:
    config = AdapterConfig(
        id="ev", type="alfen", enabled=True,
        options={"host": "192.0.2.30", "port": 502, "unit_id": 1},
    )
    asset = AssetConfig(id="ev_charger", name="Auto", kind=AssetKind.EV_CHARGER, adapter="ev", limits=AssetLimits(phases=3))
    adapter = AlfenAdapter(config, [asset])
    import asyncio
    from datetime import datetime

    from hems.core.timeutil import UTC

    adapter._values = {
        "voltages": [230.0, 231.0, 229.0],
        "currents": [10.0, 10.0, 10.0],
        "power_w": 6900.0,
        "energy_kwh": 20.0,
        "status": "C1",
        "max_current_a": 10.0,
        "phases": 3,
    }
    adapter._last_ok = datetime.now(UTC)
    snapshot = asyncio.run(adapter.read())
    state = snapshot.states[0]
    assert state.power_w == 6900.0
    assert state.extra["connected"] is True
    assert state.extra["charging"] is True
    assert state.phases == 3


def test_deye_register_block_read() -> None:
    config = AdapterConfig(
        id="deye", type="deye", enabled=True,
        options={"host": "192.0.2.10", "profile": "deye-sun-12k-sg05lp3-eu-sm2", "transport": "modbus_tcp"},
    )
    adapter = DeyeAdapter(config, [])
    class FakeTransport:
        async def read_holding(self, address: int, count: int) -> list[int]:
            assert address == 1100
            assert count == 4
            return [1, 2, 3, 4]
    adapter._transport = FakeTransport()
    import asyncio
    assert asyncio.run(adapter.read_register_block(1100, 4)) == [1, 2, 3, 4]




@pytest.mark.asyncio
async def test_deye_stop_remote_mode_reports_disabled() -> None:
    config = AdapterConfig(
        id="deye", type="deye", enabled=True,
        options={"host": "192.0.2.10", "profile": "deye-sun-12k-sg05lp3-eu-sm2", "transport": "modbus_tcp"},
    )
    adapter = DeyeAdapter(config, [])

    class FakeTransport:
        def __init__(self) -> None:
            self.registers = {1100: 1, 1101: 60, 1104: 1, 1109: 0, 172: 3}

        async def read_holding(self, address: int, count: int = 1) -> list[int]:
            return [self.registers.get(address, 0)]

        async def write_holding(self, address: int, value: int) -> None:
            self.registers[address] = value

    adapter._transport = FakeTransport()
    result = await adapter.stop_remote_mode()
    assert result["ok"] is True
    assert result["enabled"] == 0
    assert adapter._transport.registers[1101] == 65535
    assert adapter._transport.registers[1104] == 0
    assert adapter._transport.registers[172] == 0








def test_deye_inverter_limits_in_diagnostics() -> None:
    config = AdapterConfig(
        id="deye", type="deye", enabled=True,
        options={
            "profile": "deye-sun-12k-sg05lp3-eu-sm2",
            "inverter_grid_fuse_a": 16,
            "inverter_grid_limit_a": 15,
            "inverter_load_fuse_a": 20,
            "inverter_load_limit_a": 18,
            "inverter_load_phases": 3,
        },
    )
    adapter = DeyeAdapter(config, [])
    limits = adapter.diagnostics()["inverter_limits"]
    assert limits["grid_limit_a"] == 15
    assert limits["load_limit_a"] == 18
    assert limits["grid_fuse_a"] == 16
    assert limits["load_fuse_a"] == 20


def test_deye_load_phase_registers_in_profile() -> None:
    profile = profile_for("deye-sun-12k-sg05lp3-eu-sm2")
    assert profile is not None
    expected = {
        "load_l1_power": 650,
        "load_l2_power": 651,
        "load_l3_power": 652,
        "load_l1_voltage": 644,
        "load_l2_voltage": 645,
        "load_l3_voltage": 646,
    }
    for key, address in expected.items():
        point = profile.point(key)
        assert point is not None
        assert point.address == address


def test_deye_native_modes_snapshot_hold_charge_restore() -> None:
    import asyncio

    config = AdapterConfig(
        id="deye", type="deye", enabled=True,
        options={
            "host": "192.0.2.10",
            "profile": "deye-sun-12k-sg05lp3-eu-sm2",
            "transport": "modbus_tcp",
            "native_control_enabled": True,
            "native_grid_charge_current_a": 60,
        },
    )
    adapter = DeyeAdapter(config, [])

    class FakeTransport:
        def __init__(self) -> None:
            self.registers = {109: 100, 127: 20, 128: 30, 130: 0, 146: 255}

        async def read_holding(self, address: int, count: int = 1) -> list[int]:
            return [self.registers.get(address, 0)]

        async def write_holding(self, address: int, value: int) -> None:
            self.registers[address] = value

    adapter._transport = FakeTransport()
    adapter._values = {"battery_soc": 50.0, "battery_voltage": 50.0}

    hold = asyncio.run(adapter.set_native_mode("hold_discharge"))
    assert hold["ok"] is True
    assert adapter._transport.registers[109] == 0
    assert adapter.native_control_enabled is True

    normal = asyncio.run(adapter.set_native_mode("normal"))
    assert normal["ok"] is True
    assert adapter._transport.registers[109] == 100

    charge = asyncio.run(adapter.set_native_mode("charge", target_soc=80, charge_power_w=1000))
    assert charge["ok"] is True
    assert adapter._transport.registers[127] == 80
    assert adapter._transport.registers[128] == 20
    assert adapter._transport.registers[130] == 1
    assert adapter._transport.registers[146] == 0

    restored = asyncio.run(adapter.restore_native())
    assert restored["ok"] is True
    assert adapter._transport.registers == {
        108: 0, 109: 100, 127: 20, 128: 30, 130: 0, 141: 0, 142: 0, 145: 0, 146: 255, 172: 0,
    }


def test_deye_set_battery_mode_command() -> None:
    import asyncio

    config = AdapterConfig(
        id="deye", type="deye", enabled=True,
        options={
            "host": "192.0.2.10",
            "profile": "deye-sun-12k-sg05lp3-eu-sm2",
            "transport": "modbus_tcp",
            "native_control_enabled": True,
        },
    )
    adapter = DeyeAdapter(config, [])

    class FakeTransport:
        def __init__(self) -> None:
            self.registers = {109: 100, 127: 20, 128: 30, 130: 0, 146: 0}

        async def read_holding(self, address: int, count: int = 1) -> list[int]:
            return [self.registers.get(address, 0)]

        async def write_holding(self, address: int, value: int) -> None:
            self.registers[address] = value

    adapter._transport = FakeTransport()
    adapter._values = {"battery_soc": 50.0, "battery_voltage": 50.0}
    result = asyncio.run(adapter.apply(ControlCommand(asset_id="battery", action=CommandAction.SET_BATTERY_MODE, value=2)))
    assert result.ok is True
    assert adapter._transport.registers[109] == 0


def test_deye_remote_discharge_test_setpoint() -> None:
    import asyncio

    config = AdapterConfig(
        id="deye", type="deye", enabled=True,
        options={
            "host": "192.0.2.10",
            "profile": "deye-sun-12k-sg05lp3-eu-sm2",
            "transport": "modbus_tcp",
            "native_control_enabled": True,
            "native_max_discharge_current_a": 100,
        },
    )
    adapter = DeyeAdapter(config, [])

    class FakeTransport:
        def __init__(self) -> None:
            self.registers = {109: 100, 1100: 0, 1105: 2, 1109: 0}

        async def read_holding(self, address: int, count: int = 1) -> list[int]:
            return [self.registers.get(address, 0)]

        async def write_holding(self, address: int, value: int) -> None:
            self.registers[address] = value

    adapter._transport = FakeTransport()
    adapter._values = {"battery_soc": 60.0, "battery_voltage": 50.0}
    asyncio.run(adapter._start_remote_discharge())
    # 100 A x 50 V = 5 kW; 0,1% van 12 kW = 120 W per eenheid -> 416.
    assert adapter._transport.registers[1109] == 417
    assert adapter._transport.registers[1101] == 3600
    assert adapter._transport.registers[1104] == 1
    assert adapter._transport.registers[1105] == 2
    assert adapter._transport.registers[1100] == 1


def test_deye_tou_discharge_and_restore() -> None:
    import asyncio
    from datetime import datetime

    from hems.core.timeutil import UTC

    config = AdapterConfig(
        id="deye", type="deye", enabled=True,
        options={
            "host": "192.0.2.10",
            "profile": "deye-sun-12k-sg05lp3-eu-sm2",
            "transport": "modbus_tcp",
            "native_control_enabled": True,
        },
    )
    adapter = DeyeAdapter(config, [])

    class FakeTransport:
        def __init__(self) -> None:
            self.registers = {142: 1, 146: 0}
            for address in range(148, 178):
                self.registers[address] = 0
            self.registers[166] = 50

        async def read_holding(self, address: int, count: int = 1) -> list[int]:
            return [self.registers.get(address, 0)]

        async def write_holding(self, address: int, value: int) -> None:
            self.registers[address] = value

    adapter._transport = FakeTransport()
    start = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    end = datetime(2026, 12, 1, 12, 30, tzinfo=UTC)
    result = asyncio.run(adapter.set_tou_discharge(start, end, 2000, 15))
    assert result["ok"] is True
    assert adapter._transport.registers[142] == 0
    assert adapter._transport.registers[146] == 255
    assert adapter._transport.registers[148] == 1300
    assert adapter._transport.registers[149] == 1330
    assert adapter._transport.registers[154] == 2000
    assert adapter._transport.registers[166] == 15
    assert adapter._transport.registers[172] == 0
    restored = asyncio.run(adapter.restore_native())
    assert restored["ok"] is True
    assert adapter._transport.registers[142] == 1
    assert adapter._transport.registers[146] == 0
    assert adapter._transport.registers[166] == 50
