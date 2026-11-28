"""Hardware-adapters voor KD Energy Control.

Elke adapter implementeert dezelfde :class:`~hems.adapters.base.Adapter`
interface. Importeer bij voorkeur vanuit deze module de klassen, zodat de rest
van de app niet weet in welk bestand een protocol leeft.
"""

from __future__ import annotations

from .base import Adapter, AdapterEvent, AdapterSnapshot
from .dsmr import (
    DsmrAdapter,
    DsmrCrcError,
    DsmrError,
    DsmrIncompleteError,
    DsmrP1Adapter,
    DsmrTelegram,
    crc16,
    crc16_ibm,
    parse_telegram,
)
from .ha_bridge import HABridgeAdapter, HABridgeError, HomeAssistantAdapter
from .modbus import (
    ModbusAdapter,
    ModbusDecodeError,
    ModbusPoint,
    ModbusTCPAdapter,
    build_read_points,
    build_write_points,
    decode_register,
    decode_registers,
    encode_registers,
    encode_value,
    parse_points,
    sunspec_header_valid,
)
from .ocpp import (
    ChargePointState,
    OCPPAdapter,
    OcppAdapter,
    OcppCallError,
    OcppError,
    OCPPHandler,
    OCPPSession,
    OcppTimeout,
)
from .registry import ADAPTER_CLASSES, assets_for, build_adapter, build_adapters, resolve_timezone
from .sg_ready import SGReadyAdapter, SgReadyAdapter
from .simulator import Simulator, SimulatorAdapter, solar_elevation_deg
from .write_guard import WriteAuditEntry, WriteGuard

__all__ = [
    "ADAPTER_CLASSES",
    "Adapter",
    "AdapterEvent",
    "AdapterSnapshot",
    "ChargePointState",
    "DsmrAdapter",
    "DsmrCrcError",
    "DsmrError",
    "DsmrIncompleteError",
    "DsmrP1Adapter",
    "DsmrTelegram",
    "HABridgeAdapter",
    "HABridgeError",
    "HomeAssistantAdapter",
    "ModbusAdapter",
    "ModbusDecodeError",
    "ModbusPoint",
    "ModbusTCPAdapter",
    "OCPPAdapter",
    "OCPPHandler",
    "OCPPSession",
    "OcppAdapter",
    "OcppCallError",
    "OcppError",
    "OcppTimeout",
    "SGReadyAdapter",
    "SgReadyAdapter",
    "Simulator",
    "SimulatorAdapter",
    "WriteAuditEntry",
    "WriteGuard",
    "assets_for",
    "build_adapter",
    "build_adapters",
    "build_read_points",
    "build_write_points",
    "crc16",
    "crc16_ibm",
    "decode_register",
    "decode_registers",
    "encode_registers",
    "encode_value",
    "parse_points",
    "parse_telegram",
    "resolve_timezone",
    "solar_elevation_deg",
    "sunspec_header_valid",
]
