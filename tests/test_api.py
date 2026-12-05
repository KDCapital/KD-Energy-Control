from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from hems.api.app import create_app
from hems.config import DEFAULT_CONFIG, VERSION, Settings
from hems.core.ledger import LedgerStore
from hems.runtime.engine import HemsRuntime
from hems.storage.database import Database


def make_client(tmp_path: Path, token: str = "") -> tuple[TestClient, HemsRuntime, LedgerStore]:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'api.db'}", auth_token=token)
    store = LedgerStore(Database(settings.resolved_database_url))
    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.optimizer.dry_run = True
    runtime = HemsRuntime(settings, config, store)
    app = create_app(runtime, settings, store, start_runtime=False)
    return TestClient(app), runtime, store


def test_public_health_and_static_ui(tmp_path) -> None:
    client, _, _ = make_client(tmp_path)
    with client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["version"] == VERSION
        assert health.json()["database"] is True
        index = client.get("/")
        assert index.status_code == 200
        assert "KD Energy" in index.text
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/manifest.webmanifest").status_code == 200


def test_viewers_can_read_but_only_admin_can_write(tmp_path) -> None:
    client, _, _ = make_client(tmp_path, token="geheim")
    with client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/status").status_code == 200
        assert client.get("/api/auth/status").json()["role"] == "viewer"
        config = client.get("/api/config").json()["config"]
        config["grid"]["fuse_a"] = 35
        assert client.put("/api/config", json=config).status_code == 403
        assert client.post("/api/auth/login", json={"token": "fout"}).status_code == 401
        assert client.post("/api/auth/login", json={"token": "geheim"}).status_code == 200
        assert client.get("/api/auth/status").json()["role"] == "admin"
        assert client.get("/api/status").status_code == 200


def test_config_roundtrip_and_meta(tmp_path) -> None:
    client, runtime, _ = make_client(tmp_path)
    with client:
        data = client.get("/api/config").json()
        assert data["config"]["grid"]["fuse_a"] == 25.0
        config = data["config"]
        config["grid"]["fuse_a"] = 35
        config["optimizer"]["strategy"] = "max_self_consumption"
        config["optimizer"]["dry_run"] = False
        response = client.put("/api/config", json=config)
        assert response.status_code == 200
        assert response.json()["config"]["grid"]["fuse_a"] == 35
        assert response.json()["config"]["optimizer"]["dry_run"] is False
        assert runtime.config.grid.fuse_a == 35
        assert runtime.config.optimizer.dry_run is False
        meta = client.get("/api/meta").json()
        assert "tax_tables" in meta
        assert meta["strategies"]
        assert meta["price_sources"] == ["epexprijzen", "manual"]
        assert len(meta["epexprijzen_providers"]) == 34
        assert meta["epexprijzen_verified"] == "2026-11-28"


def test_devices_ledger_and_declaration_exports(tmp_path) -> None:
    client, _, _ = make_client(tmp_path)
    with client:
        devices = client.get("/api/devices").json()["devices"]
        assert len(devices) == 5
        summary = client.get("/api/ledger/summary?period=today").json()
        assert summary["standing_charges_eur"] > 0
        assert summary["grid_import_kwh"] == 0.0
        csv_response = client.get("/api/ev/declaration.csv?period=2026-11")
        assert csv_response.status_code == 200
        assert csv_response.content.startswith(b"\xef\xbb\xbf")
        pdf_response = client.get("/api/ev/declaration.pdf?period=2026-11")
        assert pdf_response.status_code == 200
        assert pdf_response.content.startswith(b"%PDF")
        assert client.get("/api/ev/declaration?period=ongeldig").status_code == 422
        assert client.get("/api/backtest?days=1").status_code == 200


def test_web_dir_resolution_and_env_override(tmp_path, monkeypatch) -> None:
    from hems.api import app as app_module
    from hems.api.app import _resolve_web_dir

    assert (Path(app_module.__file__).resolve().parents[2] / "web" / "index.html").is_file()
    assert (_resolve_web_dir() / "index.html").is_file()
    (tmp_path / "index.html").write_text("<html>custom</html>", encoding="utf-8")
    monkeypatch.setenv("HEMS_WEB_DIR", str(tmp_path))
    assert _resolve_web_dir() == tmp_path


def test_deye_plugin_visible_in_setup(tmp_path) -> None:
    client, _, _ = make_client(tmp_path)
    with client:
        plugins = client.get("/api/setup/plugins").json()["plugins"]
        deye = next(plugin for plugin in plugins if plugin["id"] == "deye")
        assert deye["categories"] == ["hybrid_inverter"]
        assert {model["id"] for model in deye["models"]} >= {"auto", "deye_3ph_lv"}
        models = client.get("/api/setup/plugins/deye/models").json()
        assert len(models["transports"]) == 2


def test_marstek_plugin_visible_in_setup(tmp_path) -> None:
    client, _, _ = make_client(tmp_path)
    with client:
        plugins = client.get("/api/setup/plugins").json()["plugins"]
        marstek = next(plugin for plugin in plugins if plugin["id"] == "marstek")
        assert marstek["categories"] == ["battery"]
        assert {transport["id"] for transport in marstek["transports"]} == {
            "openapi",
            "modbus_tcp",
            "modbus_rtu",
        }
        assert {model["id"] for model in marstek["models"]} >= {"auto", "venus_e_3_0"}

        # De batterijpagina toont zowel thuisbatterijen als hybride omvormers.
        combined = client.get(
            "/api/setup/plugins?category=battery,hybrid_inverter"
        ).json()["plugins"]
        combined_ids = {plugin["id"] for plugin in combined}
        assert {"marstek", "deye"} <= combined_ids


def test_register_read_endpoint_rejects_unsupported_adapter(tmp_path) -> None:
    client, _, _ = make_client(tmp_path)
    with client:
        response = client.post(
            "/api/diagnostics/sim/registers",
            json={"address": 0, "count": 4},
        )
        assert response.status_code == 400


def test_deye_test_endpoint_rejects_non_deye_adapter(tmp_path) -> None:
    client, _, _ = make_client(tmp_path)
    with client:
        response = client.post(
            "/api/diagnostics/sim/deye-test",
            json={"action": "cycle", "confirm": True},
        )
        assert response.status_code == 400


def test_deye_test_request_allows_zero_power_for_watchdog() -> None:
    from hems.api.app import DeyeTestRequest

    request = DeyeTestRequest(action="watchdog", power_w=0, confirm=True)
    assert request.power_w == 0



def test_ev_mode_endpoint_updates_runtime_config(tmp_path) -> None:
    client, runtime, _ = make_client(tmp_path)
    with client:
        response = client.put("/api/ev/mode", json={"mode": "pv"})
        assert response.status_code == 200
        assert response.json()["mode"] == "pv"
        assert runtime.config.ev.mode == "pv"
        invalid = client.put("/api/ev/mode", json={"mode": "turbo"})
        assert invalid.status_code == 422



def test_vehicle_profiles_api(tmp_path) -> None:
    client, runtime, _ = make_client(tmp_path)
    with client:
        response = client.put(
            "/api/vehicles",
            json={
                "vehicles": [
                    {"id": "tesla", "name": "Tesla", "capacity_kwh": 75, "target_soc_pct": 80},
                    {"id": "volvo", "name": "Volvo", "capacity_kwh": 69, "target_soc_pct": 90},
                ],
                "active_vehicle": "volvo",
            },
        )
        assert response.status_code == 200
        assert response.json()["active_vehicle"] == "volvo"
        assert runtime.config.ev.active_vehicle == "volvo"
        assert len(runtime.config.ev.vehicles) == 2

        selected = client.put("/api/ev/vehicle", json={"vehicle_id": "tesla"})
        assert selected.status_code == 200
        assert runtime.config.ev.active_vehicle == "tesla"

        entities = client.get("/api/vehicles/ha-entities")
        assert entities.status_code == 200
        assert entities.json()["entities"] == []
