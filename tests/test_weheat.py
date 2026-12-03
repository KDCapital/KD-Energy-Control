from __future__ import annotations

import asyncio
import json
import stat
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from hems.api.app import create_app
from hems.config import APP_DEFAULT_CONFIG, AdapterConfig, Settings
from hems.core.domain import (
    AssetConfig,
    AssetKind,
    AssetLimits,
    AssetState,
    Capability,
    DeviceHealth,
    HouseState,
)
from hems.core.ledger import LedgerStore
from hems.core.timeutil import UTC
from hems.plugins._common.tokens import TokenBundle, TokenStore
from hems.plugins.registry import builtin_plugin_modules, get_plugins
from hems.plugins.weheat.adapter import WeheatAdapter
from hems.plugins.weheat.auth import TokenManager
from hems.plugins.weheat.client import WeheatClient
from hems.plugins.weheat.errors import WeheatRateLimited
from hems.plugins.weheat.models import (
    build_extra,
    parse_energy_totals,
    parse_latest_log,
    parse_pumps,
)
from hems.plugins.weheat.plugin import WeheatPlugin
from hems.runtime.engine import HemsRuntime
from hems.storage.database import Database

FIXTURES = Path(__file__).parent / "fixtures" / "weheat"
PUMP_ID = "00000000-0000-4000-8000-000000000001"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def make_adapter(tmp_path: Path) -> tuple[WeheatAdapter, AssetConfig]:
    config = AdapterConfig(
        id="weheat_0001",
        type="weheat",
        enabled=True,
        options={
            "heat_pump_id": PUMP_ID,
            "serial": "SN-0000-0001",
            "account": "gebruiker@example.com",
            "data_dir": str(tmp_path),
            "poll_interval_s": 120,
            "energy_interval_s": 1800,
        },
    )
    asset = AssetConfig(
        id="heat_pump",
        name="Weheat Blackbird",
        kind=AssetKind.HEAT_PUMP,
        adapter=config.id,
        capabilities=[Capability.MEASURE_POWER, Capability.MEASURE_ENERGY],
        limits=AssetLimits(phases=1),
    )
    return WeheatAdapter(config, [asset]), asset


# ---------------------------------------------------------------------------
# Parsing en mapping
# ---------------------------------------------------------------------------


def test_parse_pumps_labels_models_and_unknown_entries() -> None:
    pumps = parse_pumps(fixture("pumps.json"))
    assert len(pumps) == 1
    assert pumps[0].model == "Blackbird P60"
    assert pumps[0].has_dhw is True
    assert pumps[0].display_name == "Warmtepomp"

    unknown = parse_pumps(
        {
            "data": [
                {"id": "abc", "model": 6, "state": 3, "dhwType": 0, "serialNumber": "X"},
                {"model": 1},
                "geen object",
            ]
        }
    )
    assert len(unknown) == 1
    assert unknown[0].model == "Weheat warmtepomp (model 6)"
    assert unknown[0].has_dhw is False


def test_parse_latest_log_maps_power_cop_temperatures_and_flow() -> None:
    log = parse_latest_log(fixture("log_latest.json"))
    assert log.power_in_w == 1240
    assert log.power_out_w == 4100
    assert log.state_label == "verwarmen"
    assert log.is_online is True
    assert log.cop == pytest.approx(4100 / 1240, abs=0.001)
    assert log.ch_flow_m3h == pytest.approx(((42 - 5) / 70) * 2.1, abs=0.01)
    assert log.dhw_flow_m3h == 0.0
    assert log.timestamp == datetime(2026, 12, 3, 11, 55, tzinfo=UTC)


def test_energy_totals_sum_modes_and_seasonal_cop() -> None:
    totals = parse_energy_totals(fixture("energy_total.json"))
    assert totals.electric_kwh == pytest.approx(9874.911, rel=1e-5)
    assert totals.heat_kwh == pytest.approx(28421.819, rel=1e-5)
    assert totals.seasonal_cop == pytest.approx(2.88, abs=0.01)


def test_unknown_state_and_missing_fields_degrade_without_error() -> None:
    log = parse_latest_log(fixture("log_latest_unknown_model.json"))
    assert log.state_label == "onbekend (999)"
    assert log.ch_flow_m3h is None  # PWM 255 = uit
    extra = build_extra(log, summary=None, totals=None)
    assert extra["power_out_w"] == 2100
    assert extra["cop"] == pytest.approx(2100 / 850, abs=0.01)
    assert "dhw_setpoint_c" not in extra
    assert "indoor_temp_c" not in extra
    assert extra["state"] == "onbekend (999)"


# ---------------------------------------------------------------------------
# Tokenopslag en authenticatie
# ---------------------------------------------------------------------------


def test_token_file_is_private_and_contains_no_password(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "grant_type=password" in request.content.decode()
        return httpx.Response(
            200,
            json={"access_token": "access-1", "refresh_token": "refresh-1", "expires_in": 300},
        )

    store = TokenStore(tmp_path / "weheat.json")
    tokens = TokenManager(store, transport=httpx.MockTransport(handler))
    bundle = asyncio.run(tokens.login("gebruiker@example.com", "geheim-wachtwoord"))
    assert bundle.access_token == "access-1"
    assert store.exists
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    content = store.path.read_text(encoding="utf-8")
    assert "geheim-wachtwoord" not in content
    assert "refresh-1" in content


def test_token_refreshes_when_expired(tmp_path) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.content.decode())
        return httpx.Response(
            200,
            json={"access_token": "access-2", "refresh_token": "refresh-2", "expires_in": 300},
        )

    store = TokenStore(tmp_path / "weheat.json")
    store.save(
        TokenBundle(
            access_token="access-1",
            refresh_token="refresh-1",
            expires_at=datetime.now(UTC) - timedelta(seconds=5),
            client_id="WeheatCommunityAPI",
            api_base="https://api.weheat.nl",
        )
    )
    tokens = TokenManager(store, transport=httpx.MockTransport(handler))
    assert asyncio.run(tokens.access_token()) == "access-2"
    assert "grant_type=refresh_token" in seen[0]
    assert store.load().refresh_token == "refresh-2"


def test_client_refreshes_once_on_401(tmp_path) -> None:
    api_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            body = request.content.decode()
            if "grant_type=refresh_token" in body:
                return httpx.Response(200, json={"access_token": "access-2", "expires_in": 300})
            return httpx.Response(200, json={"access_token": "access-1", "expires_in": 300})
        api_calls.append(request.headers.get("authorization", ""))
        if request.headers.get("authorization") == "Bearer access-1":
            return httpx.Response(401, json={"error": "expired"})
        return httpx.Response(200, json=fixture("log_latest.json"))

    store = TokenStore(tmp_path / "weheat.json")
    store.save(
        TokenBundle(
            access_token="access-1",
            refresh_token="refresh-1",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            client_id="WeheatCommunityAPI",
            api_base="https://api.weheat.nl",
        )
    )
    tokens = TokenManager(store, transport=httpx.MockTransport(handler))
    client = WeheatClient("https://api.weheat.nl", tokens, transport=httpx.MockTransport(handler))
    log = asyncio.run(client.latest_log(PUMP_ID))
    assert log.power_in_w == 1240
    assert api_calls == ["Bearer access-1", "Bearer access-2"]


def test_client_surfaces_rate_limit_with_retry_after(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "access-1", "expires_in": 300})
        return httpx.Response(429, headers={"Retry-After": "90"}, json={"error": "slow down"})

    store = TokenStore(tmp_path / "weheat.json")
    store.save(
        TokenBundle(
            access_token="access-1",
            refresh_token="refresh-1",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            client_id="WeheatCommunityAPI",
            api_base="https://api.weheat.nl",
        )
    )
    tokens = TokenManager(store, transport=httpx.MockTransport(handler))
    client = WeheatClient("https://api.weheat.nl", tokens, transport=httpx.MockTransport(handler))
    with pytest.raises(WeheatRateLimited) as error:
        asyncio.run(client.latest_log(PUMP_ID))
    assert error.value.retry_after_s == 90


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


def _seed(adapter: WeheatAdapter) -> None:
    pumps = parse_pumps(fixture("pumps.json"))
    adapter._summary = pumps[0]
    adapter._log = parse_latest_log(fixture("log_latest.json"))
    adapter._energy = parse_energy_totals(fixture("energy_total.json"))
    adapter._set_health(DeviceHealth.ONLINE, "Weheat: online")


def test_adapter_read_maps_state_and_extra(tmp_path) -> None:
    adapter, _ = make_adapter(tmp_path)
    _seed(adapter)
    snapshot = asyncio.run(adapter.read())
    assert len(snapshot.states) == 1
    state = snapshot.states[0]
    assert state.power_w == 1240
    assert state.temperature_c == 38.1
    assert state.energy_kwh == pytest.approx(9874.911, rel=1e-5)
    assert state.ts == datetime(2026, 12, 3, 11, 55, tzinfo=UTC)
    assert state.extra["cop"] == pytest.approx(3.31, abs=0.01)
    assert state.extra["cop_seasonal"] == pytest.approx(2.88, abs=0.01)
    assert state.extra["indoor_temp_c"] == 20.8
    assert state.extra["on"] is True
    assert state.extra["dhw_temp_c"] == 52.4
    assert state.extra["ch_flow_m3h"] == pytest.approx(1.11, abs=0.01)


def test_adapter_read_never_touches_network(tmp_path) -> None:
    adapter, _ = make_adapter(tmp_path)
    _seed(adapter)

    async def explode(*args, **kwargs):
        raise AssertionError("read() mag geen netwerk doen")

    adapter.client.latest_log = explode  # type: ignore[method-assign]
    snapshot = asyncio.run(adapter.read())
    assert snapshot.states[0].power_w == 1240


def test_adapter_marks_stale_measurement_degraded(tmp_path) -> None:
    adapter, _ = make_adapter(tmp_path)
    _seed(adapter)
    assert adapter._log is not None
    adapter._log.timestamp = datetime.now(UTC) - timedelta(hours=2)
    asyncio.run(adapter.read())
    assert adapter.health() is DeviceHealth.DEGRADED
    assert "oud" in adapter.health_message


def test_adapter_offline_pump_reports_zero_power(tmp_path) -> None:
    adapter, _ = make_adapter(tmp_path)
    _seed(adapter)
    assert adapter._log is not None
    adapter._log.is_online = False
    snapshot = asyncio.run(adapter.read())
    assert snapshot.states[0].power_w == 0.0
    assert snapshot.states[0].online is False


def test_adapter_poll_fetches_log_and_energy_with_mocked_http(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "access-1", "expires_in": 300})
        if request.url.path.endswith("/logs/latest"):
            return httpx.Response(200, json=fixture("log_latest.json"))
        if request.url.path.endswith("/total"):
            return httpx.Response(200, json=fixture("energy_total.json"))
        return httpx.Response(200, json=fixture("pumps.json"))

    adapter, _ = make_adapter(tmp_path)
    adapter.client.transport = httpx.MockTransport(handler)
    adapter.tokens.transport = httpx.MockTransport(handler)
    adapter.token_store.save(
        TokenBundle(
            access_token="access-1",
            refresh_token="refresh-1",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            client_id="WeheatCommunityAPI",
            api_base="https://api.weheat.nl",
        )
    )
    asyncio.run(adapter._refresh_once())
    assert adapter._log is not None
    assert adapter._log.power_in_w == 1240
    assert adapter._energy is not None
    assert adapter._summary is not None
    assert adapter._summary.model == "Blackbird P60"
    assert adapter.health() is DeviceHealth.ONLINE


def test_adapter_start_without_token_reports_offline(tmp_path) -> None:
    adapter, _ = make_adapter(tmp_path)
    asyncio.run(adapter.start())
    assert adapter.health() is DeviceHealth.OFFLINE
    assert "niet ingelogd" in adapter.health_message


def test_adapter_diagnostics_redact_tokens_and_email(tmp_path) -> None:
    adapter, _ = make_adapter(tmp_path)
    _seed(adapter)
    adapter.token_store.save(
        TokenBundle(
            access_token="access-secret",
            refresh_token="refresh-secret",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            account="gebruiker@example.com",
            client_id="WeheatCommunityAPI",
        )
    )
    data = adapter.diagnostics()
    blob = json.dumps(data)
    assert "access-secret" not in blob
    assert "refresh-secret" not in blob
    assert "gebruiker@example.com" not in blob
    assert data["raw"]["timestamp"] == "2026-12-03T11:55:00Z"


# ---------------------------------------------------------------------------
# Plugin, preview en setup
# ---------------------------------------------------------------------------


def test_plugin_manifest_is_read_only_and_cloud() -> None:
    manifest = get_plugins()["weheat"].manifest
    assert manifest.connection == "cloud"
    assert manifest.setup["mode"] == "account"
    assert Capability.SET_ON_OFF not in manifest.capabilities
    assert Capability.SET_POWER not in manifest.capabilities
    assert manifest.display["panel"] == "heat_pump"


def test_registry_skips_shared_package() -> None:
    assert "_common" not in builtin_plugin_modules()
    assert "weheat" in builtin_plugin_modules()


def test_preview_logs_in_lists_pumps_and_stores_pending_token(tmp_path) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/token"):
            return httpx.Response(
                200,
                json={"access_token": "access-1", "refresh_token": "refresh-1", "expires_in": 300},
            )
        if request.url.path.endswith("/logs/latest"):
            return httpx.Response(200, json=fixture("log_latest.json"))
        if request.url.path.endswith("/total"):
            return httpx.Response(200, json=fixture("energy_total.json"))
        return httpx.Response(200, json=fixture("pumps.json"))

    plugin = WeheatPlugin(transport=httpx.MockTransport(handler))
    result = asyncio.run(
        plugin.preview(
            {
                "account": "gebruiker@example.com",
                "password": "geheim",
                "data_dir": str(tmp_path),
            }
        )
    )
    assert result["ok"] is True
    assert result["pumps"][0]["id"] == PUMP_ID
    assert result["values"]["COP"] == pytest.approx(3.31, abs=0.01)
    assert "gebruiker@example.com" not in result["message"]

    pending = TokenStore(tmp_path / "weheat-pending.json")
    assert pending.exists
    assert stat.S_IMODE(pending.path.stat().st_mode) == 0o600
    assert "geheim" not in pending.path.read_text(encoding="utf-8")
    assert any(path.endswith("/token") for path in calls)


def test_preview_rejects_missing_credentials() -> None:
    plugin = WeheatPlugin()
    result = asyncio.run(plugin.preview({"account": "", "password": ""}))
    assert result["ok"] is False


def _api_client(tmp_path: Path) -> tuple[TestClient, HemsRuntime]:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'weheat.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    runtime = HemsRuntime(settings, config, store)
    return TestClient(create_app(runtime, settings, store, start_runtime=False)), runtime


def test_setup_complete_cloud_without_host_strips_secrets(tmp_path) -> None:
    client, runtime = _api_client(tmp_path)
    with client:
        response = client.post(
            "/api/setup/complete",
            json={
                "plugin_id": "weheat",
                "model": "auto",
                "host": "",
                "options": {
                    "heat_pump_id": "00000000-0000-4000-8000-000000000001",
                    "serial": "SN-0000-0001",
                    "account": "gebruiker@example.com",
                    "password": "geheim",
                    "poll_interval_s": 120,
                    "pump": {
                        "id": "00000000-0000-4000-8000-000000000001",
                        "model": "Blackbird P60",
                        "name": "Warmtepomp",
                    },
                },
            },
        )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["assets"] == ["heat_pump"]
    adapter = next(item for item in runtime.config.adapters if item.id == data["adapter_id"])
    assert adapter.type == "weheat"
    assert adapter.options["heat_pump_id"] == "00000000-0000-4000-8000-000000000001"
    assert "password" not in adapter.options
    assert runtime.config.heat_pump.enabled is True
    asset = next(item for item in runtime.config.assets if item.kind is AssetKind.HEAT_PUMP)
    assert asset.name == "Warmtepomp"
    assert Capability.SET_ON_OFF not in asset.capabilities


def test_heatpump_endpoint_reports_read_only_and_totals(tmp_path) -> None:
    client, runtime = _api_client(tmp_path)
    asset = AssetConfig(
        id="heat_pump",
        name="Weheat",
        kind=AssetKind.HEAT_PUMP,
        adapter="weheat_x",
        capabilities=[Capability.MEASURE_POWER, Capability.READ_TEMPERATURE],
        limits=AssetLimits(phases=1),
    )
    runtime.config.assets.append(asset)
    runtime.config.heat_pump.enabled = True
    runtime.house = HouseState(
        now=datetime.now(UTC),
        assets=[
            AssetState(
                asset_id="heat_pump",
                kind=AssetKind.HEAT_PUMP,
                power_w=1240,
                temperature_c=38.1,
                extra={
                    "cop": 3.31,
                    "energy_electric_kwh": 9874.911,
                    "energy_heat_kwh": 28421.819,
                    "cop_seasonal": 2.88,
                },
            )
        ],
    )
    with client:
        response = client.get("/api/heatpump")
    assert response.status_code == 200
    data = response.json()
    assert data["asset"]["id"] == "heat_pump"
    assert data["read_only"] is True
    assert data["state"]["power_w"] == 1240
    assert data["season"]["cop"] == 2.88
    assert data["series"] == {"ts": [], "power_w": [], "cop": []}


def test_heatpump_endpoint_without_pump_returns_empty_shape(tmp_path) -> None:
    client, _ = _api_client(tmp_path)
    with client:
        response = client.get("/api/heatpump")
    assert response.status_code == 200
    data = response.json()
    assert data["asset"] is None
    assert data["today"]["electric_kwh"] == 0.0
    assert data["series"]["ts"] == []


def test_setup_end_to_end_with_mocked_weheat_api(tmp_path, monkeypatch) -> None:
    """Wizardpad: login -> pending token -> complete -> adaptertoken op 0600."""
    from hems.plugins.weheat import plugin as weheat_plugin

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return httpx.Response(
                200,
                json={"access_token": "access-1", "refresh_token": "refresh-1", "expires_in": 300},
            )
        if request.url.path.endswith("/logs/latest"):
            return httpx.Response(200, json=fixture("log_latest.json"))
        if request.url.path.endswith("/total"):
            return httpx.Response(200, json=fixture("energy_total.json"))
        return httpx.Response(200, json=fixture("pumps.json"))

    monkeypatch.setattr(weheat_plugin.PLUGIN, "transport", httpx.MockTransport(handler))
    client, runtime = _api_client(tmp_path)
    try:
        with client:
            preview = client.post(
                "/api/setup/preview",
                json={
                    "plugin_id": "weheat",
                    "options": {"account": "gebruiker@example.com", "password": "geheim"},
                },
            )
            assert preview.status_code == 200, preview.text
            payload = preview.json()
            assert payload["ok"] is True
            assert payload["pumps"][0]["id"] == PUMP_ID
            pending = tmp_path / "weheat-pending.json"
            assert pending.exists()
            assert stat.S_IMODE(pending.stat().st_mode) == 0o600

            complete = client.post(
                "/api/setup/complete",
                json={
                    "plugin_id": "weheat",
                    "host": "",
                    "options": {
                        "heat_pump_id": PUMP_ID,
                        "serial": "SN-0000-0001",
                        "account": "gebruiker@example.com",
                        "poll_interval_s": 120,
                        "pump": {"id": PUMP_ID, "model": "Blackbird P60", "name": "Warmtepomp"},
                    },
                },
            )
    finally:
        asyncio.run(runtime.stop())

    assert complete.status_code == 200, complete.text
    adapter_id = complete.json()["adapter_id"]
    token_path = tmp_path / f"weheat-{adapter_id}.json"
    assert token_path.exists()
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    assert not (tmp_path / "weheat-pending.json").exists()
    assert "geheim" not in token_path.read_text(encoding="utf-8")
    adapter = next(item for item in runtime.config.adapters if item.id == adapter_id)
    assert adapter.type == "weheat"
    assert adapter.options["heat_pump_id"] == PUMP_ID
    assert "password" not in adapter.options
    assert any(asset.kind is AssetKind.HEAT_PUMP for asset in runtime.config.assets)
