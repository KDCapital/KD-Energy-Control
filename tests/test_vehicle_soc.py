from __future__ import annotations

import httpx
import pytest

from hems.config import DEFAULT_CONFIG, AdapterConfig
from hems.runtime.vehicle_soc import VehicleSocService


def _config():
    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.ev.soc_source = "home_assistant"
    config.ev.soc_entity = "sensor.auto_battery_level"
    config.ev.range_entity = "sensor.auto_range"
    config.ev.target_soc_entity = "sensor.auto_target_soc"
    config.adapters = [
        AdapterConfig(
            id="weheat",
            type="weheat",
            enabled=True,
            options={"url": "http://ha.local:8123", "token": "geheim"},
        )
    ]
    return config


@pytest.mark.asyncio
async def test_vehicle_soc_reads_ha_entity() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer geheim"
        values = {
            "/api/states/sensor.auto_battery_level": "62",
            "/api/states/sensor.auto_range": "173.0",
            "/api/states/sensor.auto_target_soc": "80",
        }
        return httpx.Response(200, json={"state": values[request.url.path], "attributes": {}})

    service = VehicleSocService(transport=httpx.MockTransport(handler))
    state = await service.refresh(_config(), force=True)
    assert state.soc_pct == 62.0
    assert state.range_km == 173.0
    assert state.target_soc_pct == 80.0
    assert state.source == "home_assistant"
    assert state.stale is False


@pytest.mark.asyncio
async def test_vehicle_soc_marks_invalid_entity_stale() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "not found"})

    service = VehicleSocService(transport=httpx.MockTransport(handler))
    state = await service.refresh(_config(), force=True)
    assert state.soc_pct is None
    assert state.stale is True
    assert "bestaat niet" in state.error
