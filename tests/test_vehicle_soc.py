from __future__ import annotations

import httpx
import pytest

from hems.config import DEFAULT_CONFIG, AdapterConfig
from hems.runtime.vehicle_soc import VehicleSocService


def _config():
    config = DEFAULT_CONFIG.model_copy(deep=True)
    config.ev.soc_source = "home_assistant"
    config.ev.soc_entity = "sensor.auto_battery_level"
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
        assert request.url.path == "/api/states/sensor.auto_battery_level"
        assert request.headers["Authorization"] == "Bearer geheim"
        return httpx.Response(200, json={"state": "62", "attributes": {"unit_of_measurement": "%"}})

    service = VehicleSocService(transport=httpx.MockTransport(handler))
    state = await service.refresh(_config(), force=True)
    assert state.soc_pct == 62.0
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
