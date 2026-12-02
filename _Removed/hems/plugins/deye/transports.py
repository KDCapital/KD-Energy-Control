"""Transporten voor Deye: Solarman V5-dongle en Modbus TCP/RS485-gateway."""

from __future__ import annotations

import asyncio
import contextlib
from abc import ABC, abstractmethod
from typing import Any


def encode_register(value: int) -> int:
    """Codeer een signed register als unsigned two's-complement."""
    return int(value) & 0xFFFF


class DeyeTransportError(RuntimeError):
    pass


class DeyeTransport(ABC):
    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def read_holding(self, address: int, count: int = 1) -> list[int]: ...

    @abstractmethod
    async def write_holding(self, address: int, value: int) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...


class SolarmanV5Transport(DeyeTransport):
    def __init__(
        self,
        host: str,
        port: int = 8899,
        serial: int = 0,
        unit_id: int = 1,
        timeout_s: float = 10.0,
    ) -> None:
        self.host = host
        self.port = port
        self.serial = serial
        self.unit_id = unit_id
        self.timeout_s = timeout_s
        self._client: Any = None

    async def start(self) -> None:
        if not self.serial:
            raise DeyeTransportError(
                "Solarman V5 vereist het serienummer van de logger (staat op de dongle)"
            )
        try:
            from pysolarmanv5 import PySolarmanV5
        except ImportError as exc:
            raise DeyeTransportError("pysolarmanv5 is niet geïnstalleerd") from exc
        self._client = PySolarmanV5(
            self.host,
            self.serial,
            port=self.port,
            mb_slave_id=self.unit_id,
            socket_timeout=self.timeout_s,
            auto_reconnect=True,
        )

    async def read_holding(self, address: int, count: int = 1) -> list[int]:
        if self._client is None:
            raise DeyeTransportError("Solarman-transport is niet gestart")
        try:
            values = await asyncio.to_thread(self._client.read_holding_registers, address, count)
        except Exception as exc:
            raise DeyeTransportError(f"Solarman lezen mislukt: {exc}") from exc
        return [int(value) for value in values]

    async def write_holding(self, address: int, value: int) -> None:
        if self._client is None:
            raise DeyeTransportError("Solarman-transport is niet gestart")
        errors: list[str] = []
        # Deye accepteert op sommige firmware alleen FC16 voor deze registers;
        # andere firmware alleen FC6. Probeer daarom beide, maar alleen als de
        # eerste echt geweigerd is.
        raw = encode_register(value)
        for label, method in (
            ("FC16", self._client.write_multiple_holding_registers),
            ("FC6", self._client.write_holding_register),
        ):
            try:
                if label == "FC16":
                    await asyncio.to_thread(method, address, [raw])
                else:
                    await asyncio.to_thread(method, address, raw)
                return
            except Exception as exc:
                errors.append(f"{label}: {exc}")
        raise DeyeTransportError(f"Solarman schrijven van register {address} mislukt: {'; '.join(errors)}")

    async def close(self) -> None:
        if self._client is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._client.disconnect)
            self._client = None


class ModbusTcpTransport(DeyeTransport):
    def __init__(
        self,
        host: str,
        port: int = 502,
        unit_id: int = 1,
        timeout_s: float = 5.0,
    ) -> None:
        self.host = host
        self.port = port
        self.unit_id = unit_id
        self.timeout_s = timeout_s
        self._client: Any = None

    async def start(self) -> None:
        from pymodbus.client import AsyncModbusTcpClient

        client = AsyncModbusTcpClient(self.host, port=self.port, timeout=self.timeout_s)
        if not await client.connect():
            raise DeyeTransportError(f"Modbus TCP-verbinding met {self.host}:{self.port} mislukt")
        self._client = client

    async def read_holding(self, address: int, count: int = 1) -> list[int]:
        if self._client is None:
            raise DeyeTransportError("Modbus-transport is niet gestart")
        result = await self._client.read_holding_registers(address, count=count, device_id=self.unit_id)
        if result.isError():
            raise DeyeTransportError(f"Modbus lezen mislukt: {result}")
        return [int(value) for value in result.registers]

    async def write_holding(self, address: int, value: int) -> None:
        if self._client is None:
            raise DeyeTransportError("Modbus-transport is niet gestart")
        errors: list[str] = []
        raw = encode_register(value)
        for label, call in (
            ("FC16", lambda: self._client.write_registers(address, [raw], device_id=self.unit_id)),
            ("FC6", lambda: self._client.write_register(address, raw, device_id=self.unit_id)),
        ):
            result = await call()
            if not result.isError():
                return
            errors.append(f"{label}: {result}")
        raise DeyeTransportError(f"Modbus schrijven van register {address} mislukt: {'; '.join(errors)}")

    async def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
