"""Modbus TCP-transport voor Alfen Eve-laders."""

from __future__ import annotations

from typing import Any


class AlfenTransportError(RuntimeError):
    pass


class AlfenTcpTransport:
    def __init__(self, host: str, port: int = 502, unit_id: int = 1, timeout_s: float = 3.0) -> None:
        self.host = host
        self.port = port
        self.unit_id = unit_id
        self.timeout_s = timeout_s
        self._client: Any = None

    async def start(self) -> None:
        from pymodbus.client import AsyncModbusTcpClient

        client = AsyncModbusTcpClient(self.host, port=self.port, timeout=self.timeout_s)
        if not await client.connect():
            raise AlfenTransportError(f"Modbus TCP-verbinding met {self.host}:{self.port} mislukt")
        self._client = client

    async def read(self, address: int, count: int) -> list[int]:
        if self._client is None:
            raise AlfenTransportError("Alfen-transport is niet gestart")
        result = await self._client.read_holding_registers(address, count=count, device_id=self.unit_id)
        if result.isError():
            raise AlfenTransportError(f"Alfen lezen mislukt: {result}")
        return [int(value) for value in result.registers]

    async def write(self, address: int, values: list[int]) -> None:
        if self._client is None:
            raise AlfenTransportError("Alfen-transport is niet gestart")
        result = await self._client.write_registers(address, values, device_id=self.unit_id)
        if result.isError():
            raise AlfenTransportError(f"Alfen schrijven mislukt: {result}")

    async def write_single(self, address: int, value: int) -> None:
        if self._client is None:
            raise AlfenTransportError("Alfen-transport is niet gestart")
        result = await self._client.write_register(address, value, device_id=self.unit_id)
        if result.isError():
            raise AlfenTransportError(f"Alfen schrijven mislukt: {result}")

    async def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
