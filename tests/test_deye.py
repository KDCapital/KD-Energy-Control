"""Tests voor de Deye-plugin — geen echte hardware.

De transporten zijn vervangen door een in-memory fake. Zo testen we de
identiteit, profielselectie, 32-bit-decodering, Remote Mode-volgorde,
watchdog, zero-export-limiter en de read-only grens.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

import pytest

from hems.config import AdapterConfig, HemsConfig
from hems.core.domain import (
    AssetConfig,
    AssetKind,
    AssetLimits,
    Capability,
    CommandAction,
    ControlCommand,
    ControlSource,
)
from hems.core.timeutil import UTC
from hems.plugins.deye.adapter import DeyeAdapter
from hems.plugins.deye.control import DeyeRemoteController
from hems.plugins.deye.identity import (
    FAMILY_3PH_LV,
    DeyeIdentity,
    read_identity,
    read_identity_auto,
)
from hems.plugins.deye.plugin import PLUGIN
from hems.plugins.deye.profiles import (
    ProfilePoint,
    build_read_blocks,
    decode_point,
    filtered_points,
    profile_for_device_type,
    profile_for_id,
)
from hems.plugins.deye.transports import (
    ByteSwapTransport,
    DeyeTransport,
    DeyeTransportError,
    swap_word,
)


class FakeTransport(DeyeTransport):
    def __init__(self, registers: dict[int, int] | None = None) -> None:
        self.registers = dict(registers or {})
        self.writes: list[tuple[int, list[int]]] = []
        self.fail_writes = False
        self.fail_read_addresses: set[int] = set()
        self.started = False

    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.started = False

    async def read_holding(self, address: int, count: int = 1) -> list[int]:
        if address in self.fail_read_addresses:
            raise DeyeTransportError(f"fake read failure at {address}")
        return [self.registers.get(address + offset, 0) for offset in range(count)]

    async def write_registers(self, address: int, values: list[int]) -> None:
        if self.fail_writes:
            raise DeyeTransportError("fake write failure")
        encoded = [value & 0xFFFF for value in values]
        for offset, value in enumerate(encoded):
            self.registers[address + offset] = value
        self.writes.append((address, encoded))

    def written(self, address: int) -> list[int]:
        return [values[0] for start, values in self.writes if start == address]

    def written_signed(self, address: int) -> list[int]:
        return [
            value - 0x10000 if value >= 0x8000 else value
            for value in self.written(address)
        ]


def base_registers(*, device_type: int = 0x0500, generation: int = 5) -> dict[int, int]:
    registers = {
        0: device_type,
        2: 0x0504,
        3: 0x4148,  # AH
        4: 0x3132,  # 12
        5: 0x3334,  # 34
        6: 0x3536,  # 56
        7: 0x3738,  # 78
        20: 120000 & 0xFFFF,
        21: 120000 >> 16,
        22: 0x0203,  # 2 MPPT, 3 phases
        24: 1,
        26: 0,
        28: generation,
        29: 0,
        228: 0xC000,  # Allow_Remote = 11
        552: 0x04,  # grid relay closed
        540: 350,
        586: 250,
        587: 4800,
        588: 50,
        590: 0,
        591: 0,
        598: 2300,
        599: 2300,
        600: 2300,
        622: 0, 687: 0,
        623: 0, 688: 0,
        624: 0, 689: 0,
        625: 0, 690: 0,
        636: 0, 694: 0,
        644: 2300, 645: 2300, 646: 2300,
        650: 0, 696: 0,
        651: 0, 697: 0,
        652: 0, 698: 0,
        653: 0, 699: 0,
        672: 0, 673: 0,
    }
    return registers


@pytest.mark.asyncio
async def test_identity_reads_model_and_firmware_from_registers() -> None:
    transport = FakeTransport(base_registers())
    identity = await read_identity(transport)
    assert identity.device_type == 0x0500
    assert identity.family == FAMILY_3PH_LV
    assert identity.rated_power_w == 12000.0
    assert identity.mppt_count == 2
    assert identity.phases == 3
    assert identity.generation == 5
    assert identity.serial == "AH12345678"
    assert identity.allow_remote is True
    assert identity.grid_relay_closed is True
    assert identity.control_ready is True
    assert "SUN-12K-SG05LP3" in identity.model_label
    assert identity.firmware["15"] == 0


def test_profile_filters_pv3_and_battery2() -> None:
    profile = profile_for_device_type(0x0500)
    assert profile is not None
    identity = DeyeIdentity(
        device_type=0x0500,
        protocol_version=0x0504,
        serial="AH12345678",
        rated_power_w=12000,
        mppt_count=2,
        phases=3,
        battery_inputs=1,
        generation=5,
        family=FAMILY_3PH_LV,
        model_label="SUN-12K-SG05LP3",
    )
    keys = {point.key for point in filtered_points(profile, identity)}
    assert "pv1_power" in keys and "pv2_power" in keys
    assert "pv3_power" not in keys
    assert "battery2_soc" not in keys
    blocks = build_read_blocks(filtered_points(profile, identity))
    assert max(block.count for block in blocks) <= 16


def test_32bit_grid_power_and_battery_sign() -> None:
    grid = ProfilePoint(
        key="grid_power",
        address=625,
        high_address=690,
        data_type="int32",
    )
    raw = {625: 0xFC18, 690: 0xFFFF}  # -1000 W als 32-bit little word order
    assert decode_point(grid, raw) == -1000.0
    # Oudere firmware zonder high word: low word als 16-bit fallback.
    assert decode_point(grid, {625: 0xFC18}) == -1000.0
    profile = profile_for_device_type(0x0500)
    assert profile is not None
    battery = next(point for point in profile.points if point.key == "battery_power")
    raw = {590: 0xF448}  # -3000 W Deye = +3000 W EMS (laden)
    assert decode_point(battery, raw) == 3000.0


def test_hv_profile_uses_10w_battery_scale() -> None:
    profile = profile_for_device_type(0x0600)
    assert profile is not None
    identity = DeyeIdentity(
        device_type=0x0600,
        protocol_version=0x0504,
        serial="",
        rated_power_w=50000,
        mppt_count=4,
        phases=3,
        battery_inputs=2,
        generation=1,
        family="deye_3ph_hv",
        model_label="SUN-50K-SG01HP3",
    )
    keys = {point.key for point in filtered_points(profile, identity)}
    assert "pv4_power" in keys and "battery2_soc" in keys
    point = next(point for point in profile.points if point.key == "battery_power")
    assert decode_point(point, {590: 100}) == -1000.0  # 100 x 10 W, ontladen


def _controller(
    *,
    allow_remote: bool | None = True,
    grid_relay: bool = True,
    control_enabled: bool = True,
) -> tuple[DeyeRemoteController, FakeTransport, dict[str, float]]:
    identity = DeyeIdentity(
        device_type=0x0500,
        protocol_version=0x0504,
        serial="AH12345678",
        rated_power_w=12000,
        mppt_count=2,
        phases=3,
        battery_inputs=1,
        generation=5,
        family=FAMILY_3PH_LV,
        model_label="SUN-12K-SG05LP3",
        allow_remote=allow_remote,
        grid_relay_closed=grid_relay,
    )
    profile = profile_for_id(FAMILY_3PH_LV)
    assert profile is not None
    transport = FakeTransport({1100: 0, 1101: 0, 1104: 0, 1105: 0, 1109: 0, 1110: 0})
    values = {
        "battery_soc": 50.0,
        "battery_power": 0.0,
        "grid_power": 0.0,
        "grid_relay": 4.0,
        "remote_mode_raw": 1.0,
    }
    controller = DeyeRemoteController(
        transport=transport,
        lock=asyncio.Lock(),
        identity=identity,
        profile=profile,
        options={
            "battery_capacity_kwh": 10.0,
            "battery_max_charge_w": 5000.0,
            "battery_max_discharge_w": 5000.0,
            "battery_min_soc_pct": 10.0,
            "battery_max_soc_pct": 100.0,
            "battery_reserve_soc_pct": 10.0,
        },
        values=lambda: values,
        control_enabled=control_enabled,
    )
    return controller, transport, values


@pytest.mark.asyncio
async def test_controller_arm_and_charge_mapping() -> None:
    controller, transport, _ = _controller()
    await controller.start()
    outcome = await controller.set_power(3600, source=ControlSource.OPTIMIZER, reason="test")
    assert outcome.ok is True
    assert transport.written(1101) == [120, 120]
    assert set(transport.written(1104)) == {1}
    assert 1105 in [start for start, _ in transport.writes]
    assert transport.written(1110)[-1] == 1000
    # Eerste laadstap is conservatief 300 W: -25 (0,1% van 12 kW).
    assert transport.written_signed(1109)[-1] == -25
    await controller.stop(release=True)
    assert transport.written(1109)[-1] == 0
    assert transport.written(1100)[-1] == 0


@pytest.mark.asyncio
async def test_controller_hold_and_discharge() -> None:
    controller, transport, _ = _controller()
    await controller.start()
    await controller._set_charge(3600, "test")  # directe mapping zonder limiter
    assert transport.written_signed(1109)[-1] == -300
    await controller._set_hold("test")
    assert transport.written(1109)[-1] == 0
    assert transport.written(1105)[-1] == 2
    await controller._set_discharge(-2400, "test")
    assert transport.written_signed(1109)[-1] == 200


def test_control_ready_when_allow_remote_is_unreadable() -> None:
    identity = DeyeIdentity(
        device_type=0x0500,
        protocol_version=0x0504,
        serial="AH12345678",
        rated_power_w=12000,
        mppt_count=2,
        phases=3,
        battery_inputs=1,
        generation=5,
        family=FAMILY_3PH_LV,
        model_label="SUN-12K-SG05LP3",
        allow_remote=None,
        grid_relay_closed=True,
    )
    assert identity.control_ready is True
    disabled = DeyeIdentity(
        device_type=0x0500,
        protocol_version=0x0504,
        serial="AH12345678",
        rated_power_w=12000,
        mppt_count=2,
        phases=3,
        battery_inputs=1,
        generation=5,
        family=FAMILY_3PH_LV,
        model_label="SUN-12K-SG05LP3",
        allow_remote=False,
        grid_relay_closed=True,
    )
    assert disabled.control_ready is True


@pytest.mark.asyncio
async def test_controller_allows_unknown_allow_remote() -> None:
    controller, transport, _ = _controller(allow_remote=None)
    await controller.start()
    outcome = await controller.set_power(0)
    assert outcome.ok is True
    assert transport.written(1100)[-1] == 1
    await controller.release()


@pytest.mark.asyncio
async def test_controller_attempts_without_allow_remote() -> None:
    controller, transport, _ = _controller(allow_remote=False)
    await controller.start()
    outcome = await controller.set_power(0)
    assert outcome.ok is True
    assert transport.written(1100)[-1] == 1
    await controller.release()


@pytest.mark.asyncio
async def test_controller_soc_limit_holds() -> None:
    controller, transport, values = _controller()
    await controller.start()
    values["battery_soc"] = 99.5
    outcome = await controller.set_power(1000)
    assert outcome.ok is True
    assert transport.written(1109)[-1] == 0


@pytest.mark.asyncio
async def test_zero_export_limiter_reduces_on_import() -> None:
    controller, transport, values = _controller()
    await controller.start()
    await controller.set_power(3600)
    values["grid_power"] = 500.0
    values["remote_mode_raw"] = 1.0
    await controller.observe(values)
    await controller.observe(values)
    assert controller.status()["charge_limit_w"] == 0.0
    assert transport.written(1109)[-1] == 0


@pytest.mark.asyncio
async def test_grid_charge_bypasses_zero_export_limiter() -> None:
    controller, transport, values = _controller()
    await controller.start()
    await controller.set_power(3600, allow_grid_charge=True)
    assert transport.written_signed(1109)[-1] == -300
    values["grid_power"] = 500.0
    values["remote_mode_raw"] = 1.0
    await controller.observe(values)
    await controller.observe(values)
    assert controller.status()["allow_grid_charge"] is True
    assert controller.status()["charge_limit_w"] == 3600.0
    assert transport.written_signed(1109)[-1] == -300
    await controller.release()


@pytest.mark.asyncio
async def test_read_only_adapter_does_not_write() -> None:
    registers = base_registers()
    registers.update({588: 55, 590: 0x0000, 672: 1200, 625: 0, 690: 0})
    transport = FakeTransport(registers)
    adapter_config = AdapterConfig(
        id="deye",
        type="deye",
        enabled=True,
        options={
            "host": "192.0.2.10",
            "transport": "modbus_tcp",
            "port": 502,
            "control_enabled": False,
        },
    )
    assets = PLUGIN.default_assets(type("Device", (), {"product": "SUN-12K-SG05LP3"})())
    adapter = DeyeAdapter(adapter_config, assets)
    adapter._transport = transport
    adapter._transport_started = True
    await adapter.start()
    try:
        for _ in range(20):
            if adapter._last_ok is not None:
                break
            await asyncio.sleep(0.05)
        snapshot = await adapter.read()
        assert snapshot.states
        battery = next(state for state in snapshot.states if state.kind is AssetKind.BATTERY)
        assert battery.soc_pct == 55
        assert transport.writes == []
        result = await adapter.apply(
            ControlCommand(
                asset_id=battery.asset_id,
                action=CommandAction.SET_POWER,
                value=1000,
            )
        )
        assert result.ok is False
        assert transport.writes == []
    finally:
        await adapter.stop()


@pytest.mark.asyncio
async def test_adapter_apply_requires_controller_ready() -> None:
    registers = base_registers()
    transport = FakeTransport(registers)
    adapter_config = AdapterConfig(
        id="deye",
        type="deye",
        enabled=True,
        options={
            "host": "192.0.2.10",
            "transport": "modbus_tcp",
            "port": 502,
            "control_enabled": True,
            "battery_capacity_kwh": 10,
            "battery_max_charge_w": 5000,
            "battery_max_discharge_w": 5000,
            "battery_min_soc_pct": 10,
            "battery_max_soc_pct": 100,
            "battery_reserve_soc_pct": 10,
        },
    )
    assets = PLUGIN.default_assets(type("Device", (), {"product": "SUN-12K-SG05LP3"})())
    adapter = DeyeAdapter(adapter_config, assets)
    adapter._transport = transport
    adapter._transport_started = True
    adapter.control_enabled = True
    await adapter.start()
    try:
        for _ in range(20):
            if adapter._controller is not None:
                break
            await asyncio.sleep(0.05)
        assert adapter._controller is not None
        result = await adapter.apply(
            ControlCommand(
                asset_id="battery",
                action=CommandAction.SET_POWER,
                value=600,
            )
        )
        assert result.ok is True
        assert transport.written(1100)[-1] == 1
    finally:
        await adapter.stop()


def test_plugin_configure_config_sets_battery_and_ct() -> None:
    config = HemsConfig(
        adapters=[AdapterConfig(id="deye", type="deye", enabled=True, options={})],
        assets=[
            AssetConfig(
                id="battery",
                name="Batterij",
                kind=AssetKind.BATTERY,
                adapter="deye",
                limits=AssetLimits(),
            )
        ],
    )
    options = {
        "battery_capacity_kwh": 20,
        "battery_max_charge_w": 6000,
        "battery_max_discharge_w": 6000,
        "battery_min_soc_pct": 15,
        "battery_max_soc_pct": 95,
        "battery_reserve_soc_pct": 20,
        "control_enabled": True,
        "ct_as_grid_meter": True,
    }
    config.battery.allow_grid_charge = True
    config.battery.grid_charge_tax_ack = True
    PLUGIN.configure_config(config, options, "deye")
    assert config.battery.allow_grid_charge is True
    assert config.battery.grid_charge_tax_ack is True
    battery = next(asset for asset in config.assets if asset.kind is AssetKind.BATTERY)
    assert battery.limits.capacity_kwh == 20
    assert Capability.SET_POWER in battery.capabilities
    assert config.battery.capacity_kwh == 20
    assert config.battery.max_charge_w == 6000
    assert config.battery.min_soc_pct == 15
    grid = next(asset for asset in config.assets if asset.kind is AssetKind.GRID_METER)
    assert grid.id == "grid_deye"
    PLUGIN.configure_config(config, {**options, "ct_as_grid_meter": False}, "deye")
    assert not any(asset.kind is AssetKind.GRID_METER for asset in config.assets)


def _byte_swapped(registers: dict[int, int]) -> dict[int, int]:
    return {address: swap_word(value) for address, value in registers.items()}


@pytest.mark.asyncio
async def test_identity_auto_detects_byte_swapping_gateway() -> None:
    transport = FakeTransport(_byte_swapped(base_registers()))
    identity = await read_identity_auto(transport)
    assert identity.family == FAMILY_3PH_LV
    assert identity.byte_swap is True
    assert identity.rated_power_w == 12000.0
    assert identity.allow_remote is True
    assert identity.grid_relay_closed is True
    wrapped = ByteSwapTransport(transport)
    assert (await wrapped.read_holding(0, 1))[0] == 0x0500


@pytest.mark.asyncio
async def test_identity_auto_fixes_only_device_type_when_rest_is_normal() -> None:
    registers = base_registers()
    registers[0] = 0x0005  # alleen device type byte-swapped
    identity = await read_identity_auto(FakeTransport(registers))
    assert identity.family == FAMILY_3PH_LV
    assert identity.byte_swap is False
    assert identity.rated_power_w == 12000.0
    assert "SUN-12K-SG05LP3" in identity.model_label


@pytest.mark.asyncio
async def test_read_only_adapter_handles_byte_swapped_gateway() -> None:
    registers = base_registers()
    registers.update({588: 55, 590: 0, 672: 1200})
    transport = FakeTransport(_byte_swapped(registers))
    adapter_config = AdapterConfig(
        id="deye",
        type="deye",
        enabled=True,
        options={
            "host": "192.0.2.10",
            "transport": "modbus_tcp",
            "port": 502,
            "control_enabled": False,
        },
    )
    assets = PLUGIN.default_assets(type("Device", (), {"product": "SUN-12K-SG05LP3"})())
    adapter = DeyeAdapter(adapter_config, assets)
    adapter._transport = transport
    adapter._transport_started = True
    await adapter.start()
    try:
        for _ in range(30):
            if adapter._last_ok is not None:
                break
            await asyncio.sleep(0.05)
        snapshot = await adapter.read()
        battery = next(state for state in snapshot.states if state.kind is AssetKind.BATTERY)
        assert battery.soc_pct == 55
        assert adapter._byte_swap is True
        assert transport.writes == []
    finally:
        await adapter.stop()


def test_temperature_registers_use_1000_offset() -> None:
    profile = profile_for_device_type(0x0500)
    assert profile is not None
    inverter = next(point for point in profile.points if point.key == "inverter_temperature")
    battery = next(point for point in profile.points if point.key == "battery_temperature")
    assert decode_point(inverter, {540: 1250}) == 25.0
    assert decode_point(battery, {586: 1190}) == 19.0
    assert decode_point(battery, {586: 950}) == -5.0


def _test_adapter(registers: dict[int, int], *, control: bool = False) -> tuple[DeyeAdapter, FakeTransport]:
    transport = FakeTransport(registers)
    adapter = DeyeAdapter(
        AdapterConfig(
            id="deye",
            type="deye",
            enabled=True,
            options={
                "host": "192.0.2.10",
                "transport": "modbus_tcp",
                "port": 502,
                "control_enabled": control,
                "battery_capacity_kwh": 10,
                "battery_max_charge_w": 5000,
                "battery_max_discharge_w": 5000,
                "battery_min_soc_pct": 10,
                "battery_max_soc_pct": 100,
                "battery_reserve_soc_pct": 10,
            },
        ),
        PLUGIN.default_assets(type("Device", (), {"product": "SUN-12K-SG05LP3"})()),
    )
    adapter._transport = transport
    adapter._transport_started = True
    profile = profile_for_id(FAMILY_3PH_LV)
    assert profile is not None
    adapter._profile = profile
    adapter._identity = DeyeIdentity(
        device_type=0x0500,
        protocol_version=0x0504,
        serial="AH12345678",
        rated_power_w=12000,
        mppt_count=2,
        phases=3,
        battery_inputs=1,
        generation=5,
        family=FAMILY_3PH_LV,
        allow_remote=False,
        grid_relay_closed=True,
    )
    adapter._values = {
        "battery_soc": 50.0,
        "battery_power": 0.0,
        "grid_power": 0.0,
        "grid_relay": 4.0,
    }
    adapter._last_ok = datetime.now(UTC)
    return adapter, transport


@pytest.mark.asyncio
async def test_set_allow_remote_writes_and_reads_back() -> None:
    registers = base_registers()
    registers[228] = 0x0EEB  # 3819, bits 14-15 = 00
    adapter, transport = _test_adapter(registers)
    result = await adapter.set_allow_remote()
    assert result["ok"] is True
    assert transport.registers[228] == 0xCEEB
    assert ((transport.registers[228] >> 14) & 0x3) == 0x3


@pytest.mark.asyncio
async def test_control_test_arms_and_releases_even_without_effect() -> None:
    adapter, transport = _test_adapter(base_registers())
    result = await adapter.run_control_test(300, duration_s=2, settle_s=0.01)
    assert result["ok"] is False
    assert result["charge"] is not None
    assert transport.written(1100)[0] == 1
    assert transport.written(1100)[-1] == 0


@pytest.mark.asyncio
async def test_control_step_hold_is_independent() -> None:
    adapter, transport = _test_adapter(base_registers())
    result = await adapter.run_control_step("hold", duration_s=2, settle_s=0.01)
    assert result["action"] == "hold"
    assert result["ok"] is True
    assert transport.written(1100)[0] == 1
    assert transport.written(1100)[-1] == 0


@pytest.mark.asyncio
async def test_absent_second_battery_does_not_halve_soc() -> None:
    registers = base_registers()
    registers[24] = 2  # twee inputs gerapporteerd
    registers[588] = 65
    registers[589] = 0
    registers[593] = 0
    registers[595] = 0
    transport = FakeTransport(registers)
    adapter = DeyeAdapter(
        AdapterConfig(
            id="deye",
            type="deye",
            enabled=True,
            options={"host": "192.0.2.10", "transport": "modbus_tcp", "port": 502},
        ),
        PLUGIN.default_assets(type("Device", (), {"product": "SUN-12K-SG05LP3"})()),
    )
    adapter._transport = transport
    adapter._transport_started = True
    await adapter.start()
    try:
        for _ in range(30):
            if adapter._last_ok is not None:
                break
            await asyncio.sleep(0.05)
        snapshot = await adapter.read()
        battery = next(state for state in snapshot.states if state.kind is AssetKind.BATTERY)
        assert battery.soc_pct == 65
    finally:
        await adapter.stop()


@pytest.mark.asyncio
async def test_ramp_test_reports_steps() -> None:
    adapter, transport = _test_adapter(base_registers())
    result = await adapter.run_ramp_test(
        "charge", max_power_w=600, duration_s=2, settle_s=0.01, steps=2
    )
    assert result["action"] == "ramp_charge"
    assert len(result["steps"]) == 2
    assert result["steps"][0]["target_w"] == 300.0
    assert result["steps"][1]["target_w"] == 600.0
    assert transport.written(1100)[-1] == 0


@pytest.mark.asyncio
async def test_control_step_allows_soc_up_to_95() -> None:
    registers = base_registers()
    registers[588] = 90
    adapter, _ = _test_adapter(registers)
    profile = profile_for_id(FAMILY_3PH_LV)
    assert profile is not None
    adapter._points = filtered_points(profile, adapter._identity)
    adapter._blocks = build_read_blocks(adapter._points)
    result = await adapter.run_control_step("hold", duration_s=2, settle_s=0.01)
    assert result["ok"] is True
    assert result["soc_pct"] == 90.0
    assert result["sample_count"] >= 1
    assert "measured_min_w" in result



@pytest.mark.asyncio
async def test_adapter_self_consumption_releases_remote_mode() -> None:
    registers = base_registers()
    transport = FakeTransport(registers)
    adapter_config = AdapterConfig(
        id="deye",
        type="deye",
        enabled=True,
        options={
            "host": "192.0.2.10",
            "transport": "modbus_tcp",
            "port": 502,
            "control_enabled": True,
            "battery_capacity_kwh": 10,
            "battery_max_charge_w": 5000,
            "battery_max_discharge_w": 5000,
            "battery_min_soc_pct": 10,
            "battery_max_soc_pct": 100,
            "battery_reserve_soc_pct": 10,
        },
    )
    assets = PLUGIN.default_assets(type("Device", (), {"product": "SUN-12K-SG05LP3"})())
    adapter = DeyeAdapter(adapter_config, assets)
    adapter._transport = transport
    adapter._transport_started = True
    adapter.control_enabled = True
    await adapter.start()
    try:
        for _ in range(20):
            if adapter._controller is not None:
                break
            await asyncio.sleep(0.05)
        assert adapter._controller is not None
        armed = await adapter.apply(
            ControlCommand(
                asset_id="battery",
                action=CommandAction.SET_POWER,
                value=-300,
            )
        )
        assert armed.ok is True
        assert transport.written(1100)[-1] == 1
        released = await adapter.apply(
            ControlCommand(
                asset_id="battery",
                action=CommandAction.SET_POWER,
                value=-300,
                mode="self_consumption",
            )
        )
        assert released.ok is True
        assert transport.written(1100)[-1] == 0
    finally:
        await adapter.stop()
