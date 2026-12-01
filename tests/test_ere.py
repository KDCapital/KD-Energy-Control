from __future__ import annotations

import asyncio

import httpx
from fastapi.testclient import TestClient

from hems.api.app import create_app
from hems.config import APP_DEFAULT_CONFIG, Settings
from hems.core.ere import JouloClient, JouloError, fetch_ere_price
from hems.core.ledger import LedgerStore
from hems.runtime.engine import HemsRuntime
from hems.storage.database import Database


def test_joulo_ere_position_and_auth() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization", ""))
        assert request.url.path == "/functions/v1/api/ere-position"
        assert request.url.params.get("year") == "2026"
        return httpx.Response(200, json={"compliance_year": 2026, "year_ere": 12.5})

    client = JouloClient("Bearer jpt_test", transport=httpx.MockTransport(handler))
    data = asyncio.run(client.ere_position(2026))
    assert data["year_ere"] == 12.5
    assert seen == ["Bearer jpt_test"]


def test_joulo_rejects_invalid_token() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "Missing or invalid API token"})

    client = JouloClient("jpt_bad", transport=httpx.MockTransport(handler))
    try:
        asyncio.run(client.ere_position(2026))
    except JouloError as exc:
        assert "ongeldig" in str(exc)
    else:
        raise AssertionError("verwachte JouloError")


def test_joulo_price_feed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/api/ere-price")
        return httpx.Response(200, json={"ok": True, "current": {"mid_eur": 0.42}})

    data = asyncio.run(fetch_ere_price(transport=httpx.MockTransport(handler)))
    assert data["current"]["mid_eur"] == 0.42


def test_config_redacts_and_preserves_joulo_token(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'ere.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    config.ere.provider = "joulo"
    config.ere.api_token = "jpt_secret"
    config.compensation.rate_eur_kwh = 0.05
    runtime = HemsRuntime(settings, config, store)
    client = TestClient(create_app(runtime, settings, store, start_runtime=False))
    with client:
        public = client.get("/api/config")
        assert public.status_code == 200
        assert public.json()["config"]["ere"]["api_token"] == ""
        assert public.json()["config"]["ere"]["api_token_set"] is True

        body = public.json()["config"]
        body["ere"].pop("api_token_set", None)
        body["ere"]["api_token"] = ""
        saved = client.put("/api/config", json=body)
        assert saved.status_code == 200
        assert runtime.config.ere.api_token == "jpt_secret"
        assert runtime.config.compensation.rate_eur_kwh == 0.05


def test_compensation_preview_is_separate_from_joulo(tmp_path) -> None:
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'preview.db'}")
    store = LedgerStore(Database(settings.resolved_database_url))
    config = APP_DEFAULT_CONFIG.model_copy(deep=True)
    config.setup_completed = True
    runtime = HemsRuntime(settings, config, store)
    client = TestClient(create_app(runtime, settings, store, start_runtime=False))
    with client:
        response = client.post("/api/compensation/preview", json={"mode": "fixed", "rate_eur_kwh": 0.12})
        assert response.status_code == 200
        payload = response.json()
        assert payload["rate_eur_kwh"] == 0.12
        assert "ere" not in payload
