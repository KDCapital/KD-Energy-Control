"""Modbus-transporten voor de Raedian NEO/NEX laadpaal."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class RaedianTransportError(RuntimeError):
    pass


class RaedianTransport(ABC):
    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def read(self, address: int, count: int) -> list[int]: ...

    @abstractmethod
    async def write(self, address: int, values: list[int]) -> None: ...

    async def write_single(self, address: int, value: int) -> None:
        await self.write(address, [value])

    @abstractmethod
    async def close(self) -> None: ...


class TcpTransport(RaedianTransport):
    def __init__(
        self,
        host: str,
        port: int = 502,
        unit_id: int = 1,
        timeout_s: float = 3.0,
        *,
        rtu: bool = False,
    ) -> None:
        self.host = host
        self.port = port
        self.unit_id = unit_id
        self.timeout_s = timeout_s
        self.rtu = rtu
        self._client: Any = None

    async def start(self) -> None:
        from pymodbus import FramerType
        from pymodbus.client import AsyncModbusTcpClient

        client = AsyncModbusTcpClient(
            self.host,
            port=self.port,
            timeout=self.timeout_s,
            framer=FramerType.RTU if self.rtu else FramerType.SOCKET,
        )
        if not await client.connect():
            raise RaedianTransportError(f"Modbus TCP-verbinding met {self.host}:{self.port} mislukt")
        self._client = client

    async def read(self, address: int, count: int) -> list[int]:
        if self._client is None:
            raise RaedianTransportError("Modbus-transport is niet gestart")
        result = await self._client.read_holding_registers(address, count=count, device_id=self.unit_id)
        if result.isError():
            raise RaedianTransportError(f"Raedian lezen mislukt: {result}")
        return [int(value) for value in result.registers]

    async def write(self, address: int, values: list[int]) -> None:
        if self._client is None:
            raise RaedianTransportError("Modbus-transport is niet gestart")
        result = await self._client.write_registers(address, values, device_id=self.unit_id)
        if result.isError():
            raise RaedianTransportError(f"Raedian schrijven mislukt: {result}")

    async def write_single(self, address: int, value: int) -> None:
        if self._client is None:
            raise RaedianTransportError("Modbus-transport is niet gestart")
        result = await self._client.write_register(address, value, device_id=self.unit_id)
        if result.isError():
            raise RaedianTransportError(f"Raedian schrijven mislukt: {result}")

    async def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None


class SerialTransport(RaedianTransport):
    def __init__(
        self,
        device: str,
        baudrate: int = 9600,
        unit_id: int = 1,
        bytesize: int = 8,
        parity: str = "N",
        stopbits: int = 1,
        timeout_s: float = 3.0,
    ) -> None:
        self.device = device
        self.baudrate = baudrate
        self.unit_id = unit_id
        self.bytesize = bytesize
        self.parity = parity
        self.stopbits = stopbits
        self.timeout_s = timeout_s
        self._client: Any = None

    async def start(self) -> None:
        from pymodbus.client import AsyncModbusSerialClient

        client = AsyncModbusSerialClient(
            self.device,
            baudrate=self.baudrate,
            bytesize=self.bytesize,
            parity=self.parity,
            stopbits=self.stopbits,
            timeout=self.timeout_s,
        )
        if not await client.connect():
            raise RaedianTransportError(f"RS485-verbinding met {self.device} mislukt")
        self._client = client

    async def read(self, address: int, count: int) -> list[int]:
        if self._client is None:
            raise RaedianTransportError("RS485-transport is niet gestart")
        result = await self._client.read_holding_registers(address, count=count, device_id=self.unit_id)
        if result.isError():
            raise RaedianTransportError(f"Raedian lezen mislukt: {result}")
        return [int(value) for value in result.registers]

    async def write(self, address: int, values: list[int]) -> None:
        if self._client is None:
            raise RaedianTransportError("RS485-transport is niet gestart")
        result = await self._client.write_registers(address, values, device_id=self.unit_id)
        if result.isError():
            raise RaedianTransportError(f"Raedian schrijven mislukt: {result}")

    async def write_single(self, address: int, value: int) -> None:
        if self._client is None:
            raise RaedianTransportError("RS485-transport is niet gestart")
        result = await self._client.write_register(address, value, device_id=self.unit_id)
        if result.isError():
            raise RaedianTransportError(f"Raedian schrijven mislukt: {result}")

    async def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
