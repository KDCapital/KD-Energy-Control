"""Tests voor de hardware-adapters — geen echte hardware of netwerk.

Alles wat normaal via TCP, serieel of HTTP gaat, is hier vervangen door
in-memory fakes. De OCPP-test gebruikt een ``FakeConnection`` die frames
opvangt en automatisch een CallResult terugstuurt; de HA-test injecteert een
nep-``httpx``-client.
"""

from __future__ import annotations

import json
import struct
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from hems.adapters.base import AdapterEvent, AdapterSnapshot
from hems.adapters.dsmr import (
    DsmrCrcError,
    DsmrIncompleteError,
    DsmrP1Adapter,
    crc16_ibm,
    parse_telegram,
)
from hems.adapters.ha_bridge import HABridgeAdapter
from hems.adapters.modbus import (
    ModbusAdapter,
    ModbusPoint,
    build_read_points,
    build_write_points,
    decode_registers,
    encode_value,
    parse_points,
    sunspec_header_valid,
)
from hems.adapters.ocpp import OcppAdapter, OCPPHandler
from hems.adapters.registry import build_adapters
from hems.adapters.sg_ready import SgReadyAdapter
from hems.adapters.simulator import SimulatorAdapter, solar_elevation_deg
from hems.adapters.write_guard import WriteGuard
from hems.config import AdapterConfig, HemsConfig, SiteConfig
from hems.core.domain import (
    AssetConfig,
    AssetKind,
    AssetLimits,
    Capability,
    CommandAction,
    CommandResult,
    ControlCommand,
    DeviceHealth,
)
from hems.core.timeutil import UTC

TZ = ZoneInfo("Europe/Amsterdam")


# ---------------------------------------------------------------------------
# Hulpfuncties en fixtures
# ---------------------------------------------------------------------------
def make_assets(adapter: str = "sim", *, extra_ev_options: dict[str, Any] | None = None) -> list[AssetConfig]:
    """Vijf standaardassets die op één adapter zijn aangesloten."""
    return [
        AssetConfig(
            id="grid",
            name="Slimme meter",
            kind=AssetKind.GRID_METER,
            adapter=adapter,
            capabilities=[
                Capability.MEASURE_POWER,
                Capability.MEASURE_ENERGY,
                Capability.MEASURE_PHASES,
            ],
            limits=AssetLimits(phases=3, voltage_v=230.0, max_current_a=25.0),
        ),
        AssetConfig(
            id="pv",
            name="Zonnepanelen",
            kind=AssetKind.PV_INVERTER,
            adapter=adapter,
            capabilities=[Capability.MEASURE_POWER, Capability.CURTAIL],
            limits=AssetLimits(phases=3, max_power_w=5000.0),
        ),
        AssetConfig(
            id="battery",
            name="Thuisbatterij",
            kind=AssetKind.BATTERY,
            adapter=adapter,
            capabilities=[
                Capability.MEASURE_POWER,
                Capability.READ_SOC,
                Capability.SET_POWER,
                Capability.SET_SOC_TARGET,
            ],
            limits=AssetLimits(
                phases=3,
                capacity_kwh=10.0,
                max_charge_w=5000.0,
                max_discharge_w=5000.0,
                efficiency=0.95,
                min_soc_pct=5.0,
                max_soc_pct=100.0,
            ),
        ),
        AssetConfig(
            id="ev_charger",
            name="EV-laadpaal",
            kind=AssetKind.EV_CHARGER,
            adapter=adapter,
            capabilities=[
                Capability.MEASURE_POWER,
                Capability.MEASURE_ENERGY,
                Capability.SET_CURRENT,
                Capability.SET_CHARGING_PROFILE,
                Capability.SET_ON_OFF,
                Capability.RFID,
                Capability.MID_METER,
            ],
            limits=AssetLimits(
                phases=3,
                min_current_a=6.0,
                max_current_a=16.0,
                max_power_w=11040.0,
            ),
            options=dict(extra_ev_options or {}),
        ),
        AssetConfig(
            id="heat_pump",
            name="Warmtepomp",
            kind=AssetKind.HEAT_PUMP,
            adapter=adapter,
            capabilities=[
                Capability.MEASURE_POWER,
                Capability.SET_ON_OFF,
                Capability.SG_READY,
                Capability.READ_TEMPERATURE,
            ],
            limits=AssetLimits(phases=1, max_power_w=3000.0, min_power_w=800.0),
        ),
    ]


def make_sim(
    *,
    assets: list[AssetConfig] | None = None,
    adapter_id: str = "sim",
    **options: Any,
) -> SimulatorAdapter:
    base_options: dict[str, Any] = {
        "seed": 42,
        "speed": 1.0,
        "pv_kwp": 4.0,
        "cloud_cover": 0.1,
        "ev_connected_hours": list(range(24)),
        "ev_initial_soc_pct": 40.0,
        "ev_target_soc_pct": 80.0,
        "battery_kwh": 10.0,
        "initial_soc_pct": 50.0,
        "household_base_w": 350.0,
    }
    base_options.update(options)
    config = AdapterConfig(id=adapter_id, type="simulator", enabled=True, options=base_options)
    return SimulatorAdapter(adapter_id, config, assets or make_assets(adapter_id), TZ)


def state_by_id(snapshot: AdapterSnapshot, asset_id: str) -> Any:
    return next(state for state in snapshot.states if state.asset_id == asset_id)


# ---------------------------------------------------------------------------
# Simulator
# ---------------------------------------------------------------------------
async def test_simulator_read_heeft_grid_pv_batterij_ev_en_balans() -> None:
    sim = make_sim()
    await sim.start()
    snapshot = await sim.read()
    assert snapshot.meter is not None
    assert {state.kind for state in snapshot.states} == {
        AssetKind.GRID_METER,
        AssetKind.PV_INVERTER,
        AssetKind.BATTERY,
        AssetKind.EV_CHARGER,
        AssetKind.HEAT_PUMP,
    }
    meter = snapshot.meter
    assert meter.current_l1_a >= 0
    assert meter.current_l2_a >= 0
    assert meter.current_l3_a >= 0
    assert meter.phases == 3
    pv = state_by_id(snapshot, "pv")
    battery = state_by_id(snapshot, "battery")
    ev = state_by_id(snapshot, "ev_charger")
    hp = state_by_id(snapshot, "heat_pump")
    assert pv.power_w >= 0
    assert ev.power_w >= 0
    expected_net = (
        meter.extra["household_power_w"]
        + hp.power_w
        + ev.power_w
        + battery.power_w
        - pv.power_w
    )
    assert meter.net_power_w == pytest.approx(expected_net, abs=1.0)
    assert meter.power_import_w >= 0 and meter.power_export_w >= 0
    assert (meter.power_import_w == 0) or (meter.power_export_w == 0)
    await sim.stop()


async def test_simulator_set_power_laadt_en_ontlaadt_binnen_grenzen() -> None:
    sim = make_sim()
    await sim.start()
    result = await sim.apply(
        ControlCommand(asset_id="battery", action=CommandAction.SET_POWER, value=3000)
    )
    assert result.ok and result.applied
    snapshot = await sim.read()
    assert state_by_id(snapshot, "battery").power_w == pytest.approx(3000)
    start_soc = state_by_id(snapshot, "battery").soc_pct
    sim.advance(1800)
    snapshot = await sim.read()
    battery = state_by_id(snapshot, "battery")
    assert battery.soc_pct is not None and battery.soc_pct > start_soc
    assert battery.soc_pct <= 100.0

    result = await sim.apply(
        ControlCommand(asset_id="battery", action=CommandAction.SET_POWER, value=-3000)
    )
    assert result.ok and result.applied
    sim.advance(1800)
    snapshot = await sim.read()
    battery = state_by_id(snapshot, "battery")
    assert battery.soc_pct >= 5.0
    assert battery.power_w == pytest.approx(-3000, abs=1.0)

    result = await sim.apply(
        ControlCommand(asset_id="battery", action=CommandAction.SET_POWER, value=99999)
    )
    assert result.ok and result.applied
    snapshot = await sim.read()
    assert state_by_id(snapshot, "battery").power_w <= 5000.0


async def test_simulator_batterij_stopt_bij_volle_soc() -> None:
    sim = make_sim(initial_soc_pct=99.0)
    await sim.start()
    await sim.apply(ControlCommand(asset_id="battery", action=CommandAction.SET_POWER, value=5000))
    sim.advance(3600)
    snapshot = await sim.read()
    battery = state_by_id(snapshot, "battery")
    assert battery.soc_pct == pytest.approx(100.0)
    assert battery.power_w == 0.0


async def test_simulator_set_current_begrenst_en_genereert_sessie_events() -> None:
    sim = make_sim()
    await sim.start()
    snapshot = await sim.read()
    events = sim.drain_events()
    assert any(event.kind == "ev_session_started" for event in events)

    result = await sim.apply(
        ControlCommand(asset_id="ev_charger", action=CommandAction.SET_CURRENT, value=99)
    )
    assert result.ok and result.applied
    snapshot = await sim.read()
    ev = state_by_id(snapshot, "ev_charger")
    assert ev.current_a == pytest.approx(16.0)
    assert ev.power_w <= 11040.0
    assert ev.extra["connected"] is True
    assert ev.extra["charging"] is True
    assert ev.power_w > 0

    result = await sim.apply(
        ControlCommand(asset_id="ev_charger", action=CommandAction.SET_CURRENT, value=0)
    )
    assert result.ok and result.applied
    snapshot = await sim.read()
    assert state_by_id(snapshot, "ev_charger").power_w == 0.0

    sim.ev_connected_hours = set()
    sim.advance(1)
    snapshot = await sim.read()
    assert state_by_id(snapshot, "ev_charger").extra["connected"] is False
    kinds = [event.kind for event in sim.drain_events()]
    assert "ev_session_stopped" in kinds


async def test_simulator_curtail_en_sg_ready() -> None:
    sim = make_sim()
    await sim.start()
    result = await sim.apply(
        ControlCommand(asset_id="pv", action=CommandAction.CURTAIL, value=0.0)
    )
    assert result.ok and result.applied
    snapshot = await sim.read()
    assert state_by_id(snapshot, "pv").power_w == 0.0

    result = await sim.apply(
        ControlCommand(asset_id="heat_pump", action=CommandAction.SG_READY, value=1)
    )
    assert result.ok and result.applied
    snapshot = await sim.read()
    hp = state_by_id(snapshot, "heat_pump")
    assert hp.extra["sg_ready_state"] == 1
    assert hp.power_w == 0.0

    result = await sim.apply(
        ControlCommand(asset_id="heat_pump", action=CommandAction.SG_READY, value=3)
    )
    assert result.ok and result.applied
    snapshot = await sim.read()
    hp = state_by_id(snapshot, "heat_pump")
    assert hp.extra["sg_ready_state"] == 3
    assert hp.power_w >= 800.0


async def test_simulator_events_en_geen_negatieve_waarden() -> None:
    sim = make_sim(cloud_cover=1.0)
    await sim.start()
    await sim.apply(
        ControlCommand(asset_id="battery", action=CommandAction.SET_POWER, value=-5000)
    )
    for _ in range(5):
        sim.advance(300)
        snapshot = await sim.read()
        for state in snapshot.states:
            if state.kind in (AssetKind.PV_INVERTER, AssetKind.EV_CHARGER):
                assert state.power_w >= 0.0
            if state.kind is AssetKind.BATTERY:
                assert 5.0 <= (state.soc_pct or 0.0) <= 100.0
    assert snapshot.meter is not None
    assert snapshot.meter.current_l1_a >= 0.0
    assert all(event.ts.tzinfo is not None for event in sim.drain_events())


def test_solar_elevation_is_s_nachts_negatief() -> None:
    midnight = datetime(2026, 6, 21, 0, 0, tzinfo=UTC)
    noon = datetime(2026, 6, 21, 12, 0, tzinfo=UTC)
    assert solar_elevation_deg(midnight, 52.37, 4.90) < 0.0
    assert solar_elevation_deg(noon, 52.37, 4.90) > 40.0


# ---------------------------------------------------------------------------
# DSMR P1
# ---------------------------------------------------------------------------
TELEGRAM_LINES = [
    "/ISk5\\2M550T-1012",
    "",
    "1-3:0.2.8(50.0.1)",
    "0-0:1.0.0(251128111500W)",
    "0-0:96.1.1(1234567890123456789012345678901234)",
    "1-0:1.8.1(001234.567*kWh)",
    "1-0:1.8.2(002345.678*kWh)",
    "1-0:2.8.1(000123.456*kWh)",
    "1-0:2.8.2(000234.567*kWh)",
    "0-0:96.14.0(0001)",
    "1-0:1.7.0(01.234*kW)",
    "1-0:2.7.0(00.567*kW)",
    "1-0:31.7.0(005.36*A)",
    "1-0:51.7.0(001.20*A)",
    "1-0:71.7.0(000.00*A)",
    "1-0:32.7.0(230.1*V)",
    "1-0:52.7.0(229.8*V)",
    "1-0:72.7.0(231.2*V)",
    "0-1:24.2.1(251128111500W)(00123.456*m3)",
]


def make_telegram(crc: str | None = None) -> str:
    body = "\n".join(TELEGRAM_LINES) + "\n!"
    checksum = crc if crc is not None else f"{crc16_ibm(body):04X}"
    return body + f"{checksum}\n"


def test_dsmr_parse_telegram_met_correcte_crc() -> None:
    telegram = parse_telegram(make_telegram(), tz=TZ)
    assert telegram.version == "50.0.1"
    assert telegram.import_energy_low_kwh == pytest.approx(1234.567)
    assert telegram.import_energy_high_kwh == pytest.approx(2345.678)
    assert telegram.import_energy_kwh == pytest.approx(3580.245)
    assert telegram.export_energy_low_kwh == pytest.approx(123.456)
    assert telegram.export_energy_high_kwh == pytest.approx(234.567)
    assert telegram.export_energy_kwh == pytest.approx(358.023)
    assert telegram.power_import_w == pytest.approx(1234.0)
    assert telegram.power_export_w == pytest.approx(567.0)
    assert telegram.net_power_w == pytest.approx(667.0)
    assert telegram.current_l1_a == pytest.approx(5.36)
    assert telegram.current_l2_a == pytest.approx(1.20)
    assert telegram.current_l3_a == pytest.approx(0.0)
    assert telegram.voltage_l1_v == pytest.approx(230.1)
    assert telegram.gas_m3 == pytest.approx(123.456)
    assert telegram.tariff_indicator == 1
    assert telegram.timestamp is not None
    assert telegram.timestamp.tzinfo is not None
    meter = telegram.to_meter_reading()
    assert meter.net_power_w == pytest.approx(667.0)
    assert meter.source == "dsmr_p1"


def test_dsmr_crc_fout_strikt_en_niet_strikt() -> None:
    bad = make_telegram(crc="0000")
    with pytest.raises(DsmrCrcError):
        parse_telegram(bad, tz=TZ)
    parsed = parse_telegram(bad, strict_crc=False, tz=TZ)
    assert parsed.warnings
    assert parsed.import_energy_kwh == pytest.approx(3580.245)


def test_dsmr_onvolledig_telegram() -> None:
    with pytest.raises(DsmrIncompleteError):
        parse_telegram("geen P1-telegram", tz=TZ)
    with pytest.raises(DsmrIncompleteError):
        parse_telegram("/ISk5\n1-0:1.8.1(001.000*kWh)\n", tz=TZ)


def test_dsmr_crc16_ibm_bekende_waarde() -> None:
    # CRC-16/IBM van "123456789" is 0xBB3D (CRC-16/ARC).
    assert crc16_ibm("123456789") == 0xBB3D


def make_dsmr_adapter(**options: Any) -> DsmrP1Adapter:
    config = AdapterConfig(
        id="dsmr",
        type="dsmr_p1",
        enabled=True,
        options={"mode": "tcp", "host": "127.0.0.1", "port": 1, "strict_crc": True, **options},
    )
    assets = [asset for asset in make_assets("dsmr") if asset.kind is AssetKind.GRID_METER]
    return DsmrP1Adapter("dsmr", config, assets, TZ)


async def test_dsmr_adapter_zonder_telegram_geeft_warning_en_offline() -> None:
    adapter = make_dsmr_adapter()
    snapshot = await adapter.read()
    assert snapshot.meter is None
    assert snapshot.warnings
    assert adapter.health() is DeviceHealth.OFFLINE
    await adapter.stop()


async def test_dsmr_adapter_verouderde_meting_wordt_offline() -> None:
    adapter = make_dsmr_adapter(stale_after_s=30)
    adapter._telegram = parse_telegram(make_telegram(), tz=TZ)
    adapter._last_received = datetime.now(UTC) - timedelta(seconds=31)
    snapshot = await adapter.read()
    assert snapshot.meter is not None
    assert adapter.health() is DeviceHealth.OFFLINE
    assert any("oud" in warning for warning in snapshot.warnings)

    adapter._last_received = datetime.now(UTC)
    snapshot = await adapter.read()
    assert adapter.health() is DeviceHealth.ONLINE
    assert snapshot.meter is not None
    assert snapshot.meter.import_energy_kwh == pytest.approx(3580.245)


# ---------------------------------------------------------------------------
# OCPP 1.6J
# ---------------------------------------------------------------------------
class FakeConnection:
    """Minimale WebSocket-vervanger die Calls automatisch beantwoordt."""

    def __init__(self, handler: OCPPHandler, charge_point_id: str = "CP1") -> None:
        self.handler = handler
        self.charge_point_id = charge_point_id
        self.sent: list[list[Any]] = []

    async def send(self, raw: str) -> None:
        frame = json.loads(raw)
        self.sent.append(frame)
        if frame[0] == 2:
            action = frame[2]
            if action in {"SetChargingProfile", "ClearChargingProfile"} or action in {"RemoteStartTransaction", "RemoteStopTransaction"}:
                payload = {"status": "Accepted"}
            else:
                payload = {}
            await self.handler.process_frame(
                self.charge_point_id, json.dumps([3, frame[1], payload])
            )


def make_ocpp_adapter(**options: Any) -> OcppAdapter:
    config = AdapterConfig(
        id="ocpp",
        type="ocpp",
        enabled=True,
        options={
            "host": "127.0.0.1",
            "port": 0,
            "charge_point_id": "CP1",
            "default_profile_a": 6,
            "max_current_a": 16,
            "min_current_a": 6,
            "phases": 3,
            **options,
        },
    )
    assets = [asset for asset in make_assets("ocpp") if asset.kind is AssetKind.EV_CHARGER]
    return OcppAdapter("ocpp", config, assets, TZ)


async def test_ocpp_handler_boot_authorize_start_meter_stop() -> None:
    handler = OCPPHandler()
    events: list[tuple[str, str, dict[str, Any], datetime]] = []
    handler.emit = lambda kind, asset, data, ts: events.append((kind, asset, data, ts))

    response = await handler.process_frame(
        "CP1",
        json.dumps([2, "1", "BootNotification", {"chargePointVendor": "Test", "chargePointModel": "X"}]),
    )
    assert response is not None
    boot = json.loads(response)
    assert boot[0] == 3
    assert boot[2]["status"] == "Accepted"
    assert boot[2]["interval"] == 60
    queued = handler.states["CP1"].queued
    assert queued and queued[0][0] == "SetChargingProfile"
    profile = queued[0][1]["csChargingProfiles"]
    assert profile["chargingProfilePurpose"] == "TxDefaultProfile"
    assert profile["chargingSchedule"]["chargingRateUnit"] == "A"
    assert profile["chargingSchedule"]["chargingSchedulePeriod"][0]["limit"] == pytest.approx(6.0)
    assert profile["chargingSchedule"]["chargingSchedulePeriod"][0]["numberPhases"] == 3

    response = await handler.process_frame("CP1", json.dumps([2, "2", "Authorize", {"idTag": "TAG"}]))
    assert response is not None
    assert json.loads(response)[2]["idTagInfo"]["status"] == "Accepted"

    response = await handler.process_frame(
        "CP1",
        json.dumps(
            [
                2,
                "3",
                "StartTransaction",
                {
                    "connectorId": 1,
                    "idTag": "TAG",
                    "meterStart": 100_000,
                    "timestamp": "2026-11-28T10:00:00Z",
                },
            ]
        ),
    )
    assert response is not None
    assert json.loads(response)[2]["transactionId"] == 1
    assert handler.states["CP1"].transaction_id == 1

    response = await handler.process_frame(
        "CP1",
        json.dumps(
            [
                2,
                "4",
                "MeterValues",
                {
                    "connectorId": 1,
                    "transactionId": 1,
                    "meterValue": [
                        {
                            "timestamp": "2026-11-28T10:05:00Z",
                            "sampledValue": [
                                {
                                    "value": "101500",
                                    "measurand": "Energy.Active.Import.Register",
                                    "unit": "Wh",
                                },
                                {"value": "7000", "measurand": "Power.Active.Import", "unit": "W"},
                                {"value": "55", "measurand": "SoC", "unit": "Percent"},
                            ],
                        }
                    ],
                },
            ]
        ),
    )
    assert response is not None
    state = handler.states["CP1"]
    assert state.last_meter_wh == pytest.approx(101_500)
    assert state.last_power_w == pytest.approx(7000)
    assert state.last_soc_pct == pytest.approx(55)

    response = await handler.process_frame(
        "CP1",
        json.dumps(
            [
                2,
                "5",
                "StopTransaction",
                {
                    "transactionId": 1,
                    "meterStop": 102_000,
                    "timestamp": "2026-11-28T10:10:00Z",
                    "reason": "EVDisconnected",
                },
            ]
        ),
    )
    assert response is not None
    assert handler.states["CP1"].transaction_id is None
    kinds = [event[0] for event in events]
    assert "ev_session_started" in kinds
    assert "ev_meter" in kinds
    assert "ev_session_stopped" in kinds
    stopped = next(event for event in events if event[0] == "ev_session_stopped")
    assert stopped[2]["energy_kwh"] == pytest.approx(2.0)
    assert stopped[2]["meter_start_kwh"] == pytest.approx(100.0)
    assert stopped[2]["meter_stop_kwh"] == pytest.approx(102.0)


async def test_ocpp_set_charging_profile_json_en_txprofile() -> None:
    adapter = make_ocpp_adapter()
    fake = FakeConnection(adapter.handler)
    adapter.handler.attach("CP1", fake)

    result = await adapter.apply(
        ControlCommand(asset_id="ev_charger", action=CommandAction.SET_CURRENT, value=10)
    )
    assert result.ok and result.applied
    sent = [frame for frame in fake.sent if frame[2] == "SetChargingProfile"]
    assert len(sent) == 1
    payload = sent[0][3]
    assert payload["connectorId"] == 1
    profile = payload["csChargingProfiles"]
    schedule = profile["chargingSchedule"]
    assert schedule["chargingRateUnit"] == "A"
    assert schedule["chargingSchedulePeriod"][0]["limit"] == pytest.approx(10.0)
    assert schedule["chargingSchedulePeriod"][0]["numberPhases"] == 3
    assert profile["chargingProfilePurpose"] == "TxDefaultProfile"

    await adapter.handler.process_frame(
        "CP1",
        json.dumps(
            [
                2,
                "tx-1",
                "StartTransaction",
                {"connectorId": 1, "idTag": "TAG", "meterStart": 1000, "timestamp": "2026-11-28T10:00:00Z"},
            ]
        ),
    )
    result = await adapter.apply(
        ControlCommand(asset_id="ev_charger", action=CommandAction.SET_CURRENT, value=8)
    )
    assert result.ok and result.applied
    profiles = [frame[3]["csChargingProfiles"] for frame in fake.sent if frame[2] == "SetChargingProfile"]
    purposes = [profile["chargingProfilePurpose"] for profile in profiles]
    assert "TxProfile" in purposes
    tx_profile = next(profile for profile in profiles if profile["chargingProfilePurpose"] == "TxProfile")
    assert tx_profile["transactionId"] == 1
    assert tx_profile["chargingSchedule"]["chargingSchedulePeriod"][0]["limit"] == pytest.approx(8.0)


async def test_ocpp_set_power_naar_ampere_en_remote_on_off() -> None:
    adapter = make_ocpp_adapter()
    fake = FakeConnection(adapter.handler)
    adapter.handler.attach("CP1", fake)

    result = await adapter.apply(
        ControlCommand(asset_id="ev_charger", action=CommandAction.SET_POWER, value=6900)
    )
    assert result.ok and result.applied
    payload = [frame for frame in fake.sent if frame[2] == "SetChargingProfile"][-1][3]
    assert payload["csChargingProfiles"]["chargingSchedule"]["chargingSchedulePeriod"][0]["limit"] == pytest.approx(
        10.0
    )

    result = await adapter.apply(
        ControlCommand(asset_id="ev_charger", action=CommandAction.SET_ON_OFF, value=1)
    )
    assert result.ok and result.applied
    assert any(frame[2] == "RemoteStartTransaction" for frame in fake.sent)

    await adapter.handler.process_frame(
        "CP1",
        json.dumps(
            [
                2,
                "tx-2",
                "StartTransaction",
                {"connectorId": 1, "idTag": "TAG", "meterStart": 1000, "timestamp": "2026-11-28T10:00:00Z"},
            ]
        ),
    )
    result = await adapter.apply(
        ControlCommand(asset_id="ev_charger", action=CommandAction.SET_ON_OFF, value=0)
    )
    assert result.ok and result.applied
    remote_stop = [frame for frame in fake.sent if frame[2] == "RemoteStopTransaction"]
    assert remote_stop and remote_stop[-1][3]["transactionId"] == 1


async def test_ocpp_zonder_laadpaal_geeft_nette_afwijzing() -> None:
    adapter = make_ocpp_adapter()
    result = await adapter.apply(
        ControlCommand(asset_id="ev_charger", action=CommandAction.SET_CURRENT, value=10)
    )
    assert isinstance(result, CommandResult)
    assert result.ok is False
    assert result.applied is False
    assert "niet verbonden" in result.message
    assert adapter._desired_current_a["ev_charger"] == pytest.approx(10.0)


async def test_ocpp_read_met_meterwaarden_en_extra_velden() -> None:
    adapter = make_ocpp_adapter()
    fake = FakeConnection(adapter.handler)
    adapter.handler.attach("CP1", fake)
    await adapter.handler.process_frame(
        "CP1",
        json.dumps(
            [
                2,
                "tx-3",
                "StartTransaction",
                {"connectorId": 1, "idTag": "TAG", "meterStart": 10_000, "timestamp": "2026-11-28T10:00:00Z"},
            ]
        ),
    )
    await adapter.handler.process_frame(
        "CP1",
        json.dumps(
            [
                2,
                "mv-3",
                "MeterValues",
                {
                    "connectorId": 1,
                    "transactionId": 1,
                    "meterValue": [
                        {
                            "timestamp": "2026-11-28T10:05:00Z",
                            "sampledValue": [
                                {"value": "12500", "measurand": "Energy.Active.Import.Register", "unit": "Wh"},
                                {"value": "11000", "measurand": "Power.Active.Import", "unit": "W"},
                                {"value": "64", "measurand": "SoC", "unit": "Percent"},
                            ],
                        }
                    ],
                },
            ]
        ),
    )
    snapshot = await adapter.read()
    ev = state_by_id(snapshot, "ev_charger")
    assert ev.extra["connected"] is True
    assert ev.extra["charging"] is True
    assert ev.extra["transaction_id"] == 1
    assert ev.extra["session_id"] == "CP1-1"
    assert ev.extra["meter_start_kwh"] == pytest.approx(10.0)
    assert ev.extra["energy_kwh"] == pytest.approx(2.5)
    assert ev.soc_pct == pytest.approx(64.0)
    assert ev.extra["last_meter_ts"] is not None
    events = [event.kind for event in adapter.drain_events()]
    assert "ev_session_started" in events and "ev_meter" in events


async def test_ocpp_onbekende_actie_geeft_call_error() -> None:
    handler = OCPPHandler()
    response = await handler.process_frame("CP1", json.dumps([2, "1", "Onbekend", {}]))
    assert response is not None
    frame = json.loads(response)
    assert frame[0] == 4
    assert frame[2] == "NotImplemented"


# ---------------------------------------------------------------------------
# WriteGuard
# ---------------------------------------------------------------------------
def test_write_guard_throttling_hysteresis_en_wijziging() -> None:
    guard = WriteGuard(min_interval_s=30, hysteresis=25, max_per_hour=10)
    assert guard.should_write("battery", 1000, now=0.0) is True
    guard.record("battery", 1000, now=0.0)

    assert guard.should_write("battery", 1000, now=1.0) is False  # ongewijzigd
    assert guard.should_write("battery", 1500, now=1.0) is False  # binnen interval
    assert guard.should_write("battery", 1010, now=31.0) is False  # binnen hysteresis
    assert guard.should_write("battery", 1200, now=31.0) is True  # grote wijziging
    guard.record("battery", 1200, now=31.0)

    allowed = sum(1 for moment in (62.0, 63.0, 64.0) if guard.should_write("battery", 2000 + moment, now=moment))
    assert allowed == 3


def test_write_guard_max_per_uur() -> None:
    guard = WriteGuard(min_interval_s=0, hysteresis=0, max_per_hour=2)
    assert guard.should_write("ev", 6, now=0)
    guard.record("ev", 6, now=0)
    assert guard.should_write("ev", 7, now=1)
    guard.record("ev", 7, now=1)
    assert guard.should_write("ev", 8, now=2) is False
    assert guard.should_write("ev", 8, now=3601) is True
    assert guard.audit


def test_write_guard_audit_en_reset() -> None:
    guard = WriteGuard(min_interval_s=0, hysteresis=0)
    guard.should_write("x", 1, now=0)
    guard.record("x", 1, now=0)
    assert guard.last_value("x") == 1
    assert guard.snapshot()
    guard.reset()
    assert guard.last_value("x") is None


# ---------------------------------------------------------------------------
# Home Assistant
# ---------------------------------------------------------------------------
def fake_ha_response(payload: Any, status: int = 200) -> SimpleNamespace:
    return SimpleNamespace(status_code=status, json=lambda: payload)


def make_ha_adapter(**options: Any) -> HABridgeAdapter:
    config = AdapterConfig(
        id="ha",
        type="ha_bridge",
        enabled=True,
        options={
            "url": "http://ha.local:8123",
            "token": "test-token",
            "min_interval_s": 0,
            "entities": {
                "grid_power": "sensor.grid_power",
                "grid_import_energy": "sensor.grid_import",
                "grid_export_energy": "sensor.grid_export",
                "pv_power": "sensor.pv_power",
                "battery_power": "sensor.battery_power",
                "battery_soc": "sensor.battery_soc",
                "ev_power": "sensor.ev_power",
                "ev_connected": "binary_sensor.ev_connected",
                "ev_soc": "sensor.ev_soc",
                "hp_power": "sensor.hp_power",
                "hp_on": "switch.hp",
                "temperature": "sensor.temperature",
            },
            **options,
        },
    )
    return HABridgeAdapter("ha", config, make_assets("ha"), TZ)


HA_STATES = {
    "sensor.grid_power": "1500",
    "sensor.grid_import": "5000.5",
    "sensor.grid_export": "1200.25",
    "sensor.pv_power": "800",
    "sensor.battery_power": "-500",
    "sensor.battery_soc": "62.5",
    "sensor.ev_power": "7400",
    "binary_sensor.ev_connected": "on",
    "sensor.ev_soc": "55",
    "sensor.hp_power": "1200",
    "switch.hp": "on",
    "sensor.temperature": "20.4",
}


def ha_state_rows(states: dict[str, str] | None = None) -> list[dict[str, Any]]:
    rows = states or HA_STATES
    return [
        {"entity_id": entity_id, "state": value, "last_updated": "2026-11-28T10:00:00Z"}
        for entity_id, value in rows.items()
    ]


async def test_ha_bridge_read_mapping() -> None:
    adapter = make_ha_adapter()
    calls: list[str] = []

    async def fake_get(path: str) -> SimpleNamespace:
        if path == "/api/states":
            calls.append(path)
            return fake_ha_response(ha_state_rows())
        entity_id = path.rsplit("/", 1)[-1]
        calls.append(entity_id)
        return fake_ha_response(
            {
                "entity_id": entity_id,
                "state": HA_STATES[entity_id],
                "last_updated": "2026-11-28T10:00:00Z",
            }
        )

    adapter._client = SimpleNamespace(get=fake_get, post=AsyncMock(), aclose=AsyncMock())
    snapshot = await adapter.read()
    assert snapshot.meter is not None
    assert snapshot.meter.power_import_w == pytest.approx(1500)
    assert snapshot.meter.import_energy_kwh == pytest.approx(5000.5)
    assert snapshot.meter.export_energy_kwh == pytest.approx(1200.25)
    battery = state_by_id(snapshot, "battery")
    assert battery.soc_pct == pytest.approx(62.5)
    assert battery.power_w == pytest.approx(-500)
    ev = state_by_id(snapshot, "ev_charger")
    assert ev.extra["connected"] is True
    assert ev.extra["charging"] is True
    hp = state_by_id(snapshot, "heat_pump")
    assert hp.temperature_c == pytest.approx(20.4)
    assert hp.extra["on"] is True
    assert adapter.health() is DeviceHealth.ONLINE
    assert calls == ["/api/states"]


async def test_ha_bridge_heat_pump_full_mapping() -> None:
    hp_entities = {
        "hp_power_in": "sensor.weheat_power_input",
        "hp_power_out": "sensor.weheat_power_output",
        "hp_cop": "sensor.weheat_cop",
        "hp_water_in": "sensor.weheat_water_inlet",
        "hp_water_out": "sensor.weheat_water_outlet",
        "hp_water_house_in": "sensor.weheat_ch_inlet",
        "hp_air_in": "sensor.weheat_outside",
        "hp_air_out": "sensor.weheat_air_outlet",
        "hp_room": "sensor.weheat_room",
        "hp_room_target": "sensor.weheat_room_target",
        "hp_thermostat_setpoint": "sensor.weheat_water_setpoint",
        "hp_dhw_top": "sensor.weheat_dhw_top",
        "hp_dhw_bottom": "sensor.weheat_dhw_bottom",
        "hp_dhw_target": "sensor.weheat_dhw_target",
        "hp_rpm": "sensor.weheat_rpm",
        "hp_compressor": "sensor.weheat_compressor",
        "hp_ch_flow": "sensor.weheat_ch_flow",
        "hp_state": "sensor.weheat_state",
        "hp_energy_electric": "sensor.weheat_electricity",
        "hp_energy_heat": "sensor.weheat_heat",
    }
    states = {
        hp_entities["hp_power_in"]: "1240",
        hp_entities["hp_power_out"]: "4100",
        hp_entities["hp_cop"]: "3.31",
        hp_entities["hp_water_in"]: "34.2",
        hp_entities["hp_water_out"]: "38.1",
        hp_entities["hp_water_house_in"]: "37.9",
        hp_entities["hp_air_in"]: "3.4",
        hp_entities["hp_air_out"]: "1.2",
        hp_entities["hp_room"]: "20.8",
        hp_entities["hp_room_target"]: "21",
        hp_entities["hp_thermostat_setpoint"]: "38.5",
        hp_entities["hp_dhw_top"]: "52.4",
        hp_entities["hp_dhw_bottom"]: "44.8",
        hp_entities["hp_dhw_target"]: "55",
        hp_entities["hp_rpm"]: "2100",
        hp_entities["hp_compressor"]: "46.7",
        hp_entities["hp_ch_flow"]: "1.11",
        hp_entities["hp_state"]: "heating",
        hp_entities["hp_energy_electric"]: "9874.9",
        hp_entities["hp_energy_heat"]: "28421.8",
    }
    adapter = make_ha_adapter(entities=hp_entities)

    async def fake_get(path: str) -> SimpleNamespace:
        assert path == "/api/states"
        return fake_ha_response(
            [{"entity_id": entity_id, "state": value, "last_updated": "2026-12-03T11:55:00Z"} for entity_id, value in states.items()]
        )

    adapter._client = SimpleNamespace(get=fake_get, post=AsyncMock(), aclose=AsyncMock())
    snapshot = await adapter.read()
    hp = state_by_id(snapshot, "heat_pump")
    assert hp.power_w == pytest.approx(1240)
    assert hp.temperature_c == pytest.approx(38.1)
    assert hp.energy_kwh == pytest.approx(9874.9)
    assert hp.extra["state"] == "verwarmen"
    assert hp.extra["on"] is True
    assert hp.extra["cop"] == pytest.approx(3.31)
    assert hp.extra["cop_seasonal"] == pytest.approx(2.88, abs=0.01)
    assert hp.extra["indoor_temp_c"] == pytest.approx(20.8)
    assert hp.extra["outdoor_temp_c"] == pytest.approx(3.4)
    assert hp.extra["dhw_temp_c"] == pytest.approx(52.4)
    assert hp.extra["setpoint_c"] == pytest.approx(21)
    assert hp.extra["ch_flow_m3h"] == pytest.approx(1.11)


async def test_ha_bridge_cache_voorkomt_hameren() -> None:
    adapter = make_ha_adapter(min_interval_s=10)
    calls: list[str] = []

    async def fake_get(path: str) -> SimpleNamespace:
        calls.append(path)
        if path == "/api/states":
            return fake_ha_response(ha_state_rows())
        entity_id = path.rsplit("/", 1)[-1]
        return fake_ha_response({"state": HA_STATES[entity_id], "last_updated": "2026-11-28T10:00:00Z"})

    adapter._client = SimpleNamespace(get=fake_get, post=AsyncMock(), aclose=AsyncMock())
    await adapter.read()
    first_count = len(calls)
    assert first_count > 0
    await adapter.read()
    assert len(calls) == first_count


async def test_ha_bridge_commando_naar_service() -> None:
    adapter = make_ha_adapter(
        services={
            "battery_set_power": {
                "domain": "number",
                "service": "set_value",
                "entity_id": "number.battery_power",
            },
            "ev_turn_off": {
                "domain": "switch",
                "service": "turn_off",
                "entity_id": "switch.ev",
            },
        }
    )
    post = AsyncMock(return_value=fake_ha_response([]))
    adapter._client = SimpleNamespace(get=AsyncMock(), post=post, aclose=AsyncMock())

    result = await adapter.apply(
        ControlCommand(asset_id="battery", action=CommandAction.SET_POWER, value=-1200)
    )
    assert result.ok and result.applied
    args, kwargs = post.call_args
    assert args[0] == "/api/services/number/set_value"
    assert kwargs["json"]["value"] == pytest.approx(-1200)
    assert kwargs["json"]["entity_id"] == "number.battery_power"

    result = await adapter.apply(
        ControlCommand(asset_id="ev_charger", action=CommandAction.SET_ON_OFF, value=0)
    )
    assert result.ok and result.applied
    args, kwargs = post.call_args
    assert args[0] == "/api/services/switch/turn_off"
    assert kwargs["json"]["entity_id"] == "switch.ev"


async def test_ha_bridge_zonder_configuratie() -> None:
    config = AdapterConfig(id="ha", type="ha_bridge", enabled=True, options={})
    adapter = HABridgeAdapter("ha", config, make_assets("ha"), TZ)
    await adapter.start()
    assert adapter.health() is DeviceHealth.UNKNOWN
    snapshot = await adapter.read()
    assert snapshot.meter is None
    assert snapshot.warnings
    result = await adapter.apply(
        ControlCommand(asset_id="battery", action=CommandAction.SET_POWER, value=100)
    )
    assert result.ok is False and result.applied is False
    await adapter.stop()


# ---------------------------------------------------------------------------
# Modbus
# ---------------------------------------------------------------------------
def test_modbus_decode_uint16_int16_uint32_en_float32() -> None:
    assert decode_registers([100], "uint16") == pytest.approx(100.0)
    assert decode_registers([0xFFFB], "int16") == pytest.approx(-5.0)
    assert decode_registers([10], "uint16", scale=0.1) == pytest.approx(1.0)
    assert decode_registers([0x0001, 0x86A0], "uint32") == pytest.approx(100_000.0)
    assert decode_registers([0xFFFF, 0xFFFF], "int32") == pytest.approx(-1.0)

    raw = struct.pack(">f", 12.5)
    words = [int.from_bytes(raw[index : index + 2], "big") for index in range(0, 4, 2)]
    assert decode_registers(words, "float32") == pytest.approx(12.5)
    assert decode_registers(list(reversed(words)), "float32", word_order="little") == pytest.approx(12.5)


def test_modbus_encode_roundtrip_en_woordvolgorde() -> None:
    registers = encode_value(1234, "uint16")
    assert registers == [1234]
    assert decode_registers(registers, "uint16") == pytest.approx(1234)

    signed = encode_value(-500, "int16")
    assert decode_registers(signed, "int16") == pytest.approx(-500)

    scaled = encode_value(23.4, "uint16", scale=0.1)
    assert scaled == [234]
    assert decode_registers(scaled, "uint16", scale=0.1) == pytest.approx(23.4)

    words = encode_value(100_000, "uint32")
    assert decode_registers(words, "uint32") == pytest.approx(100_000)
    assert decode_registers(list(reversed(words)), "uint32", word_order="little") == pytest.approx(100_000)


def test_modbus_parse_points_en_sunspec_header() -> None:
    options = {
        "asset_id": "battery",
        "read_points": [
            {
                "name": "battery_power",
                "address": 40084,
                "count": 2,
                "data_type": "int32",
                "scale": 1,
                "asset_id": "battery",
                "kind": "power",
            },
            {"name": "kapot", "address": -1, "data_type": "int32"},
            {"name": "ook_kapot", "address": 5, "data_type": "onbekend"},
        ],
        "write_points": [
            {
                "name": "battery_setpoint",
                "address": 40100,
                "data_type": "int16",
                "asset_id": "battery",
                "kind": "power",
            }
        ],
    }
    assets = make_assets("modbus")
    read_points = build_read_points(options, assets)
    assert len(read_points) == 1
    assert read_points[0].asset_id == "battery"
    assert read_points[0].count == 2
    write_points = build_write_points(options, assets)
    assert len(write_points) == 1 and write_points[0].writable is True

    points = parse_points(
        [{"name": "soc", "address": 1, "kind": "soc"}],
        default_asset_id="battery",
    )
    assert points and points[0].asset_id == "battery"

    assert sunspec_header_valid([0x5375, 0x6E53]) is True
    assert sunspec_header_valid([0, 0]) is False


def test_modbus_sunspec_compacte_vorm() -> None:
    options = {
        "register_map": "sunspec",
        "asset_id": "battery",
        "sunspec": {
            "power": {"address": 40084, "count": 2, "data_type": "int32", "scale": 1},
            "soc": {"address": 40090, "count": 1, "scale": 0.1},
        },
    }
    points = build_read_points(options, make_assets("modbus"))
    assert {point.name for point in points} == {"power", "soc"}
    assert all(point.asset_id == "battery" for point in points)


def test_modbus_snapshot_uit_waarden() -> None:
    adapter = make_modbus_adapter()
    adapter._values = {"grid_power": 1234.0, "battery_power": -500.0, "battery_soc": 55.0}
    adapter._values_by_point = {
        "grid_power": ModbusPoint(
            name="grid_power", address=1, asset_id="grid", kind="grid_power"
        ),
        "battery_power": ModbusPoint(
            name="battery_power", address=2, asset_id="battery", kind="power"
        ),
        "battery_soc": ModbusPoint(name="battery_soc", address=3, asset_id="battery", kind="soc"),
    }
    states, meter = adapter._build_snapshot()
    assert meter is not None
    assert meter.power_import_w == pytest.approx(1234.0)
    battery = next(state for state in states if state.asset_id == "battery")
    assert battery.soc_pct == pytest.approx(55.0)
    assert battery.power_w == pytest.approx(-500.0)


class FakeModbusClient:
    connected = True

    def __init__(self) -> None:
        self.writes: list[tuple[int, Any]] = []

    async def write_register(self, address: int, value: int, **kwargs: Any) -> SimpleNamespace:
        self.writes.append((address, value))
        return SimpleNamespace(isError=lambda: False)

    async def write_registers(self, address: int, values: list[int], **kwargs: Any) -> SimpleNamespace:
        self.writes.append((address, list(values)))
        return SimpleNamespace(isError=lambda: False)

    def close(self) -> None:
        self.connected = False


def make_modbus_adapter(**options: Any) -> ModbusAdapter:
    config = AdapterConfig(
        id="modbus",
        type="modbus",
        enabled=True,
        options={
            "host": "127.0.0.1",
            "port": 502,
            "unit_id": 1,
            "register_map": "generic",
            "interval_s": 5,
            "asset_id": "battery",
            "write_throttle_s": 0,
            "write_hysteresis": 25,
            "write_points": [
                {
                    "name": "battery_setpoint",
                    "address": 40100,
                    "count": 1,
                    "data_type": "int16",
                    "scale": 1,
                    "asset_id": "battery",
                    "kind": "power",
                }
            ],
            **options,
        },
    )
    return ModbusAdapter("modbus", config, make_assets("modbus"), TZ)


async def test_modbus_apply_met_write_guard_en_audit() -> None:
    adapter = make_modbus_adapter()
    client = FakeModbusClient()
    adapter._client = client
    adapter._last_ok = datetime.now(UTC)

    result = await adapter.apply(
        ControlCommand(asset_id="battery", action=CommandAction.SET_POWER, value=1000)
    )
    assert result.ok and result.applied
    assert len(client.writes) == 1

    result = await adapter.apply(
        ControlCommand(asset_id="battery", action=CommandAction.SET_POWER, value=1000)
    )
    assert result.ok and result.applied is False
    assert len(client.writes) == 1

    result = await adapter.apply(
        ControlCommand(asset_id="battery", action=CommandAction.SET_POWER, value=1010)
    )
    assert result.ok and result.applied is False
    assert len(client.writes) == 1

    result = await adapter.apply(
        ControlCommand(asset_id="battery", action=CommandAction.SET_POWER, value=1200)
    )
    assert result.ok and result.applied
    assert len(client.writes) == 2
    assert adapter.write_guard.audit


def test_modbus_zonder_host_geeft_warning() -> None:
    config = AdapterConfig(
        id="modbus",
        type="modbus",
        enabled=True,
        options={"host": "", "register_map": "generic", "read_points": []},
    )
    adapter = ModbusAdapter("modbus", config, make_assets("modbus"), TZ)
    assert adapter.read_points == []
    assert adapter.health() is DeviceHealth.UNKNOWN


# ---------------------------------------------------------------------------
# SG-Ready
# ---------------------------------------------------------------------------
def make_sg_adapter(**options: Any) -> SgReadyAdapter:
    config = AdapterConfig(id="sg", type="sg_ready", enabled=True, options=options)
    assets = [asset for asset in make_assets("sg") if asset.kind is AssetKind.HEAT_PUMP]
    return SgReadyAdapter("sg", config, assets, TZ)


async def test_sg_ready_zonder_configuratie() -> None:
    adapter = make_sg_adapter()
    await adapter.start()
    assert adapter.health() is DeviceHealth.UNKNOWN
    result = await adapter.apply(
        ControlCommand(asset_id="heat_pump", action=CommandAction.SG_READY, value=3)
    )
    assert result.ok is False and result.applied is False
    await adapter.stop()


async def test_sg_ready_met_callables() -> None:
    adapter = make_sg_adapter()
    calls: list[str] = []

    adapter.set_relay_callables(
        relay_1_on=lambda: calls.append("r1_on"),
        relay_1_off=lambda: calls.append("r1_off"),
        relay_2_on=lambda: calls.append("r2_on"),
        relay_2_off=lambda: calls.append("r2_off"),
    )
    result = await adapter.apply(
        ControlCommand(asset_id="heat_pump", action=CommandAction.SG_READY, value=3)
    )
    assert result.ok and result.applied
    assert calls == ["r1_on", "r2_off"]
    assert adapter.health() is DeviceHealth.ONLINE

    result = await adapter.apply(
        ControlCommand(asset_id="heat_pump", action=CommandAction.SG_READY, value=1)
    )
    assert result.ok and result.applied
    assert calls[-2:] == ["r1_off", "r2_off"]
    snapshot = await adapter.read()
    hp = state_by_id(snapshot, "heat_pump")
    assert hp.extra["sg_ready_state"] == 1
    assert hp.extra["relay_1"] is False


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------
def test_registry_bouwt_alleen_ingeschakelde_adapters() -> None:
    assets = make_assets("sim")
    assets.append(
        AssetConfig(
            id="ev_ocpp",
            name="OCPP-lader",
            kind=AssetKind.EV_CHARGER,
            adapter="ocpp",
            capabilities=[Capability.SET_CURRENT],
            limits=AssetLimits(phases=3, min_current_a=6, max_current_a=16),
        )
    )
    assets.append(
        AssetConfig(
            id="pv_uit",
            name="Uitgeschakelde PV",
            kind=AssetKind.PV_INVERTER,
            adapter="sim",
            enabled=False,
        )
    )
    config = HemsConfig(
        site=SiteConfig(timezone="Europe/Amsterdam"),
        adapters=[
            AdapterConfig(
                id="sim",
                type="simulator",
                enabled=True,
                options={"ev_connected_hours": [], "seed": 1},
            ),
            AdapterConfig(id="ocpp", type="ocpp", enabled=True, options={"host": "127.0.0.1"}),
            AdapterConfig(id="ha", type="ha_bridge", enabled=False, options={"url": "http://x"}),
        ],
        assets=assets,
    )
    adapters = build_adapters(config)
    assert set(adapters) == {"sim", "ocpp"}
    assert isinstance(adapters["sim"], SimulatorAdapter)
    assert isinstance(adapters["ocpp"], OcppAdapter)
    sim_asset_ids = {asset.id for asset in adapters["sim"].assets}
    assert "pv_uit" not in sim_asset_ids
    assert "ev_ocpp" not in sim_asset_ids
    assert adapters["sim"].tz.key == "Europe/Amsterdam"
    assert adapters["ocpp"].assets[0].id == "ev_ocpp"


# ---------------------------------------------------------------------------
# Basiscontract
# ---------------------------------------------------------------------------
def test_adapter_event_en_snapshot_zijn_pydantic_modellen() -> None:
    event = AdapterEvent(kind="state", asset_id="battery", data={"soc": 50})
    assert event.ts.tzinfo is not None
    snapshot = AdapterSnapshot()
    assert snapshot.states == []
    assert snapshot.meter is None
    assert snapshot.warnings == []
