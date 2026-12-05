"""Tests voor de Marstek-plugin, batterijgroep en fasebewuste veiligheid."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from hems.config import AdapterConfig, GridConfig, HemsConfig
from hems.core.domain import (
    AssetConfig,
    AssetKind,
    AssetLimits,
    AssetState,
    Capability,
    CommandAction,
    ControlCommand,
    ControlSource,
    DeviceHealth,
    MeterReading,
)
from hems.plugins.marstek.client import MarstekError
from hems.plugins.marstek.control import ControlState, MarstekController
from hems.plugins.marstek.models import (
    MarstekStatus,
    apply_bat_status,
    apply_es_status,
    detect_model,
)
from hems.plugins.marstek.plugin import MarstekPlugin
from hems.plugins.marstek.profiles import GEN2, GEN3, decode_block
from hems.runtime.battery_group import (
    aggregate_battery_state,
    phase_power_limits,
    split_power,
)
from hems.runtime.safety import SafetyController

UTC = UTC


class FakeClient:
    transport_name = "openapi"
    host = "192.0.2.10"
    port = 30000

    def __init__(self, status: MarstekStatus | None = None) -> None:
        self.status = status or MarstekStatus(
            model="VNSE3-0",
            model_label="Venus E 3.0",
            firmware="150",
            soc_pct=55.0,
            power_w=0.0,
            capacity_kwh=5.12,
            temperature_c=24.0,
            mode="Auto",
            max_charge_w=2500.0,
            max_discharge_w=2500.0,
        )
        self.setpoints: list[tuple[float, float]] = []
        self.releases: list[bool] = []
        self.fail = False
        self.started = False

    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.started = False

    async def read_status(self) -> MarstekStatus:
        if self.fail:
            raise MarstekError("testfout")
        return self.status

    async def set_power(self, power_w: float, duration_s: float) -> None:
        if self.fail:
            raise MarstekError("testfout")
        self.setpoints.append((power_w, duration_s))

    async def release(self, *, idle: bool) -> None:
        if self.fail:
            raise MarstekError("testfout")
        self.releases.append(idle)

    async def read_register_block(self, address: int, count: int) -> list[int]:
        return [0] * count


def _battery_asset(
    asset_id: str = "battery",
    *,
    phase: int | None = None,
    capacity: float = 5.12,
    max_charge: float = 2500.0,
    max_discharge: float = 2500.0,
    control: bool = True,
    adapter: str = "mk",
) -> AssetConfig:
    capabilities = [
        Capability.MEASURE_POWER,
        Capability.READ_SOC,
        Capability.READ_TEMPERATURE,
    ]
    if control:
        capabilities.append(Capability.SET_POWER)
    return AssetConfig(
        id=asset_id,
        name=f"Marstek {asset_id}",
        kind=AssetKind.BATTERY,
        adapter=adapter,
        capabilities=capabilities,
        limits=AssetLimits(
            capacity_kwh=capacity,
            max_charge_w=max_charge,
            max_discharge_w=max_discharge,
            min_soc_pct=10.0,
            max_soc_pct=100.0,
            phases=1,
        ),
        phase=phase,
        brand="Marstek",
    )


def _state(
    asset_id: str,
    *,
    power: float = 0.0,
    soc: float = 50.0,
    phase: int | None = None,
    online: bool = True,
) -> AssetState:
    return AssetState(
        asset_id=asset_id,
        kind=AssetKind.BATTERY,
        online=online,
        power_w=power,
        soc_pct=soc,
        phases=1,
        phase=phase,
        health=DeviceHealth.ONLINE if online else DeviceHealth.OFFLINE,
    )


def test_detect_model_prefers_gen3_and_falls_back() -> None:
    assert detect_model("VNSE3-0").id == "venus_e_3_0"
    assert detect_model("VenusE").id == "venus_e"
    assert detect_model("Venus D").id == "venus_d"
    assert detect_model("onbekend", capacity_wh=10240).capacity_kwh == pytest.approx(10.24)
    assert detect_model("").id == "unknown"


def test_es_status_maps_signed_power_and_capacity() -> None:
    status = MarstekStatus()
    apply_es_status(
        status,
        {"bat_soc": 61, "bat_power": -830, "bat_cap": 5120, "pv_power": 0},
    )
    assert status.soc_pct == 61.0
    assert status.power_w == -830.0
    assert status.capacity_kwh == pytest.approx(5.12)

    apply_bat_status(status, {"bat_temp": 24, "battery_total_input_energy": 100})
    assert status.temperature_c == 24.0
    assert status.energy_charge_kwh == pytest.approx(10.0)


def test_gen3_profile_decodes_soc_and_power() -> None:
    block = next(item for item in GEN3.blocks if item.address == 34000)
    values = decode_block(block, [5297, 0xFFF6, 830, 8, 3313, 3309, 0, 0])
    assert values["bms_soc_pct"] == pytest.approx(83.0)
    assert values["bms_current_a"] == pytest.approx(-1.0)

    block = next(item for item in GEN3.blocks if item.address == 30000)
    values = decode_block(block, [527, 0xFFB0, 232, 244, 2411, 18, 47, 0])
    assert values["battery_power_w"] == pytest.approx(-80.0)


def test_gen2_profile_decodes_int32_ac_power() -> None:
    block = next(item for item in GEN2.blocks if item.address == 32200)
    values = decode_block(block, [2412, 2412, 0, 500, 499, 0])
    assert values["ac_power_w"] == pytest.approx(500.0)


class FakeUDPServer:
    def __init__(self) -> None:
        self.transport = None
        self.port = 0
        self.methods: list[str] = []
        self.payloads: list[dict] = []
        self.mode = "Auto"

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(
            lambda: self, local_addr=("127.0.0.1", 0)
        )
        self.port = self.transport.get_extra_info("sockname")[1]

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data, addr) -> None:
        message = json.loads(data.decode())
        method = message.get("method", "")
        self.methods.append(method)
        self.payloads.append(message)
        result: dict[str, Any]
        if method == "Marstek.GetDevice":
            result = {"device_type": "VNSE3-0", "version": "150", "mac": "AA:BB"}
        elif method == "ES.GetStatus":
            result = {"bat_soc": 55, "bat_power": -400, "bat_cap": 5120, "pv_power": 0}
        elif method == "ES.GetMode":
            result = {"mode": self.mode}
        elif method == "Bat.GetStatus":
            result = {"soc": 55, "bat_temp": 24, "battery_total_input_energy": 10}
        elif method == "Sys.GetInfo":
            result = {"max_charge_power": 2500, "dod": 10}
        elif method == "ES.SetMode":
            self.mode = message["params"]["config"]["mode"]
            result = {"set_result": "ture"}
        else:
            result = {}
        self.transport.sendto(
            json.dumps({"id": message["id"], "result": result}).encode(),
            addr,
        )

    async def close(self) -> None:
        if self.transport is not None:
            self.transport.close()
            self.transport = None


async def test_udp_client_reads_and_controls_real_protocol() -> None:
    from hems.plugins.marstek.openapi import UdpMarstekClient

    server = FakeUDPServer()
    await server.start()
    client = UdpMarstekClient(
        "127.0.0.1", port=server.port, request_gap_s=0.0, timeout_s=2.0
    )
    try:
        await client.start()
        status = await client.read_status()
        assert status.soc_pct == pytest.approx(55.0)
        assert status.power_w == pytest.approx(-400.0)
        assert status.model_label == "Venus E 3.0"

        await client.set_power(1200.0, 900.0)
        assert server.payloads[-1]["params"]["config"]["passive_cfg"]["power"] == 1200
        assert server.payloads[-1]["params"]["config"]["passive_cfg"]["cd_time"] == 15

        await client.release(idle=True)
        assert server.payloads[-1]["params"]["config"]["mode"] == "Passive"
        assert server.payloads[-1]["params"]["config"]["passive_cfg"]["power"] == 0
    finally:
        await client.close()
        await server.close()


async def test_discovery_finds_unit_via_unicast_host() -> None:
    from hems.plugins.marstek.openapi import discover_devices

    server = FakeUDPServer()
    await server.start()
    try:
        found = await discover_devices(
            hosts=["127.0.0.1"], port=server.port, timeout_s=1.0
        )
    finally:
        await server.close()
    assert found
    assert found[0].device_type == "VNSE3-0"
    assert found[0].host == "127.0.0.1"


async def test_controller_maps_setpoint_to_lease_and_release() -> None:
    client = FakeClient()
    controller = MarstekController(client, max_charge_w=2500.0, max_discharge_w=2500.0)
    await controller.start()
    now = datetime.now(UTC)

    outcome = await controller.set_power(1200.0, valid_until=now + timedelta(minutes=15))
    assert outcome.ok and outcome.applied
    assert client.setpoints[0][0] == pytest.approx(1200.0)
    assert 800 <= client.setpoints[0][1] <= 900
    assert controller.state is ControlState.ACTIVE

    # Zelfde setpoint binnen de dode band: geen nieuwe schrijfactie.
    await controller.set_power(1210.0, valid_until=now + timedelta(minutes=15))
    assert len(client.setpoints) == 1

    outcome = await controller.set_power(-800.0, valid_until=now + timedelta(minutes=15))
    assert outcome.ok
    assert client.setpoints[-1][0] == pytest.approx(-800.0)

    outcome = await controller.release("test")
    assert outcome.ok and client.releases[-1] is True
    assert controller.state is ControlState.IDLE


async def test_controller_releases_at_soc_limit_and_lease_expiry() -> None:
    client = FakeClient()
    controller = MarstekController(
        client,
        max_charge_w=2500.0,
        max_discharge_w=2500.0,
        max_soc_pct=100.0,
    )
    await controller.start()
    client.status.soc_pct = 100.0
    controller.note_status(client.status)
    outcome = await controller.set_power(500.0)
    assert outcome.ok
    assert client.releases[-1] is True

    client.status.soc_pct = 50.0
    now = datetime.now(UTC)
    await controller.set_power(500.0, valid_until=now + timedelta(minutes=1))
    await controller.tick(now + timedelta(minutes=2))
    assert client.releases


async def test_controller_degrades_after_three_failures() -> None:
    client = FakeClient()
    controller = MarstekController(client)
    await controller.start()
    client.fail = True
    for _ in range(3):
        outcome = await controller.set_power(500.0)
        assert not outcome.ok
    assert controller.state is ControlState.DEGRADED


def test_plugin_configure_config_builds_group_and_phase() -> None:
    plugin = MarstekPlugin()
    config = HemsConfig(
        grid=GridConfig(fuse_a=16.0, phases=3),
        adapters=[
            AdapterConfig(id="mk1", type="marstek", enabled=True, options={}),
            AdapterConfig(id="mk2", type="marstek", enabled=True, options={}),
        ],
        assets=[
            _battery_asset("battery", phase=1, adapter="mk1"),
            _battery_asset("battery_2", phase=2, adapter="mk2"),
        ],
    )
    options = {
        "control_enabled": True,
        "grid_control": "hems",
        "phase": 1,
        "battery_capacity_kwh": 0,
        "battery_max_charge_w": 0,
        "battery_max_discharge_w": 0,
    }
    plugin.configure_config(config, options, "mk1")
    assert config.battery.asset_ids == ["battery", "battery_2"]
    assert config.battery.capacity_kwh == pytest.approx(10.24)
    assert config.battery.max_charge_w == pytest.approx(5000.0)
    assert Capability.SET_POWER in config.assets[0].capabilities
    assert config.assets[0].phase == 1
    assert options["phase"] == 1


def test_plugin_configure_config_without_control_is_read_only() -> None:
    plugin = MarstekPlugin()
    config = HemsConfig(
        adapters=[AdapterConfig(id="mk1", type="marstek", enabled=True, options={})],
        assets=[_battery_asset("battery", phase=1, adapter="mk1")],
    )
    plugin.configure_config(
        config,
        {"control_enabled": False, "grid_control": "hems", "phase": 1},
        "mk1",
    )
    assert Capability.SET_POWER not in config.assets[0].capabilities


async def test_adapter_reads_and_controls_with_fake_client(monkeypatch: pytest.MonkeyPatch) -> None:
    from hems.plugins.marstek import adapter as adapter_module

    client = FakeClient()
    monkeypatch.setattr(adapter_module, "build_client", lambda options: client)
    config = HemsConfig(
        adapters=[
            AdapterConfig(
                id="mk1",
                type="marstek",
                enabled=True,
                options={
                    "transport": "openapi",
                    "host": "192.0.2.10",
                    "control_enabled": True,
                    "phase": 1,
                    "battery_max_charge_w": 2500,
                    "battery_max_discharge_w": 2500,
                    "poll_interval_s": 3600,
                },
            )
        ],
        assets=[_battery_asset("battery", phase=1, adapter="mk1")],
    )
    adapter = adapter_module.MarstekAdapter(config.adapters[0], config.assets)
    await adapter.start()
    snapshot = await adapter.read()
    assert snapshot.states[0].soc_pct == pytest.approx(55.0)
    assert snapshot.states[0].phase == 1

    result = await adapter.apply(
        ControlCommand(
            asset_id="battery",
            action=CommandAction.SET_POWER,
            value=1000.0,
            source=ControlSource.OPTIMIZER,
        )
    )
    assert result.ok and result.applied
    assert client.setpoints[-1][0] == pytest.approx(1000.0)

    result = await adapter.apply(
        ControlCommand(
            asset_id="battery",
            action=CommandAction.SET_POWER,
            value=0.0,
            mode="self_consumption",
            source=ControlSource.OPTIMIZER,
        )
    )
    assert result.ok
    assert client.releases[-1] is True
    await adapter.stop()


async def test_adapter_rejects_when_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from hems.plugins.marstek import adapter as adapter_module

    client = FakeClient()
    monkeypatch.setattr(adapter_module, "build_client", lambda options: client)
    config = HemsConfig(
        adapters=[
            AdapterConfig(
                id="mk1",
                type="marstek",
                enabled=True,
                options={
                    "transport": "openapi",
                    "host": "192.0.2.10",
                    "control_enabled": False,
                    "poll_interval_s": 3600,
                },
            )
        ],
        assets=[_battery_asset("battery", control=False, adapter="mk1")],
    )
    adapter = adapter_module.MarstekAdapter(config.adapters[0], config.assets)
    await adapter.start()
    result = await adapter.apply(
        ControlCommand(
            asset_id="battery",
            action=CommandAction.SET_POWER,
            value=500.0,
            source=ControlSource.USER,
        )
    )
    assert not result.ok
    assert "read-only" in result.message
    await adapter.stop()


def test_aggregate_battery_state_sums_capacity_and_weights_soc() -> None:
    config = HemsConfig(
        adapters=[AdapterConfig(id="mk", type="marstek", enabled=True, options={})],
        assets=[
            _battery_asset("battery", phase=1),
            _battery_asset("battery_2", phase=2),
        ]
    )
    config.battery.asset_ids = ["battery", "battery_2"]
    states = [
        _state("battery", soc=20.0),
        _state("battery_2", soc=80.0),
    ]
    aggregate = aggregate_battery_state(config, states)
    assert aggregate is not None
    assert aggregate.capacity_kwh == pytest.approx(10.24)
    assert aggregate.soc_pct == pytest.approx(50.0)
    assert aggregate.max_charge_w == pytest.approx(5000.0)


def test_split_power_respects_soc_and_phase_limit() -> None:
    config = HemsConfig(grid=GridConfig(fuse_a=16.0, phases=3))
    # Gebruik de echte BatteryUnit via de groep.
    from hems.runtime.battery_group import BatteryUnit

    units = [
        BatteryUnit(_battery_asset("a", phase=1), _state("a", soc=95.0)),
        BatteryUnit(_battery_asset("b", phase=2), _state("b", soc=50.0)),
        BatteryUnit(_battery_asset("c", phase=3), _state("c", soc=50.0)),
    ]
    targets = split_power(config, units, 5000.0)
    assert sum(targets.values()) == pytest.approx(5000.0, abs=0.2)
    assert targets["a"] < 2500.0  # bijna vol: minder laadruimte

    discharge = split_power(config, units, -5000.0)
    assert discharge["a"] < 0.0


def test_phase_cap_uses_the_safety_margin() -> None:
    from hems.config import BatteryConfig

    config = HemsConfig(grid=GridConfig(fuse_a=16.0, phases=3))
    assert BatteryConfig().zero_export_per_phase is False
    assert phase_power_limits(config)[1] == pytest.approx(3450.0)

    from hems.runtime.battery_group import BatteryUnit

    units = [
        BatteryUnit(_battery_asset("a", phase=1), _state("a", soc=50.0)),
        BatteryUnit(_battery_asset("b", phase=1), _state("b", soc=50.0)),
    ]
    targets = split_power(config, units, 5000.0)
    assert sum(targets.values()) == pytest.approx(3450.0, abs=0.5)


def test_safety_throttles_only_the_overloaded_phase() -> None:
    config = HemsConfig(
        grid=GridConfig(fuse_a=16.0, phases=3),
        adapters=[AdapterConfig(id="mk", type="marstek", enabled=True, options={})],
        assets=[
            _battery_asset("battery", phase=1),
            _battery_asset("battery_2", phase=2),
        ],
    )
    controller = SafetyController(config)
    meter = MeterReading(
        current_l1_a=6.0,
        current_l2_a=18.0,
        current_l3_a=4.0,
        phases=3,
    )
    states = [
        _state("battery", power=1500.0, phase=1),
        _state("battery_2", power=1500.0, phase=2),
    ]
    _, commands = controller.evaluate(meter, None, None, states)
    battery_commands = [c for c in commands if c.action is CommandAction.SET_POWER]
    assert battery_commands
    assert {command.asset_id for command in battery_commands} == {"battery_2"}
    assert battery_commands[0].value is not None
    assert battery_commands[0].value < 1500.0


class RecordingAdapters:
    def __init__(self) -> None:
        self.commands: list[ControlCommand] = []

    async def apply(self, command: ControlCommand):
        self.commands.append(command)
        return type(
            "Result",
            (),
            {
                "asset_id": command.asset_id,
                "command_id": "",
                "ok": True,
                "applied": True,
                "message": "",
            },
        )()


async def test_battery_group_splits_and_applies_per_unit() -> None:
    config = HemsConfig(
        grid=GridConfig(fuse_a=16.0, phases=3),
        adapters=[AdapterConfig(id="mk", type="marstek", enabled=True, options={})],
        assets=[
            _battery_asset("a", phase=1),
            _battery_asset("b", phase=2),
            _battery_asset("c", phase=3),
        ],
    )
    config.battery.asset_ids = ["a", "b", "c"]
    adapters = RecordingAdapters()
    from hems.runtime.battery_group import BatteryGroupController

    group = BatteryGroupController(config, adapters)
    states = [
        _state("a", soc=50.0),
        _state("b", soc=50.0),
        _state("c", soc=50.0),
    ]
    results = await group.apply_power(4500.0, states=states)
    assert len(results) == 3
    assert {command.asset_id for command in adapters.commands} == {"a", "b", "c"}
    assert sum(command.value or 0.0 for command in adapters.commands) == pytest.approx(4500.0, abs=0.5)

    adapters.commands.clear()
    await group.apply_power(0.0, states=states)
    assert not adapters.commands


def test_meter_phase_power_uses_p1_extra_and_falls_back_to_current() -> None:
    from hems.runtime.engine import HemsRuntime

    meter = MeterReading(
        current_l1_a=10.0,
        current_l2_a=5.0,
        current_l3_a=1.0,
        phases=3,
        extra={"power_l1_w": 2300.0, "power_l2_w": -1150.0, "power_l3_w": 0.0},
    )
    assert HemsRuntime._meter_phase_power(meter) == {1: 2300.0, 2: -1150.0, 3: 0.0}

    fallback = MeterReading(
        current_l1_a=10.0,
        current_l2_a=5.0,
        current_l3_a=1.0,
        power_import_w=3680.0,
        phases=3,
    )
    values = HemsRuntime._meter_phase_power(fallback)
    assert values[1] == pytest.approx(2300.0)
    assert values[2] == pytest.approx(1150.0)


def test_marstek_ct_mode_removes_set_power_and_uses_local_ct() -> None:
    plugin = MarstekPlugin()
    config = HemsConfig(
        adapters=[AdapterConfig(id="mk1", type="marstek", enabled=True, options={})],
        assets=[_battery_asset("battery", phase=1, adapter="mk1")],
    )
    plugin.configure_config(
        config,
        {"control_enabled": True, "grid_control": "marstek_ct", "phase": 1},
        "mk1",
    )
    assert Capability.SET_POWER not in config.assets[0].capabilities
    assert config.battery.grid_control == "marstek_ct"
    assert config.battery.local_self_consumption is False
