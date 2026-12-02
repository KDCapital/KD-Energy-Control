"""Transportlaag voor Deye: Solarman V5 en Modbus TCP.

De transportlaag kent geen Deye-registers. Zij levert alleen
``read_holding``/``write_registers`` en vertaalt fouten naar
:class:`DeyeTransportError`. De registerprofielen en de controller zitten in
andere modules.
"""

from __future__ import annotations

import asyncio
import contextlib
from abc import ABC, abstractmethod
from typing import Any


class DeyeTransportError(RuntimeError):
    """Communicatiefout met de Deye-omvormer of logger."""


def encode_register(value: int) -> int:
    """Codeer een signed register als unsigned two's-complement."""
    return int(value) & 0xFFFF


def swap_word(value: int) -> int:
    """Wissel de twee bytes van één 16-bit register."""
    raw = int(value) & 0xFFFF
    return ((raw & 0xFF) << 8) | ((raw >> 8) & 0xFF)


def _is_illegal_function(exc: BaseException | str) -> bool:
    """Alleen bij een echte 'illegal function' mag FC06 als fallback."""
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "illegal function",
            "illegal_function",
            "illegalfunction",
            "function code",
            "function_code",
            "exception code 1",
            "exception_code 1",
            "not supported",
            "unsupported function",
        )
    )


class DeyeTransport(ABC):
    """Minimale, merkloze Modbus-achtige transportinterface."""

    async def start(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    async def close(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    @abstractmethod
    async def read_holding(self, address: int, count: int = 1) -> list[int]: ...

    @abstractmethod
    async def write_registers(self, address: int, values: list[int]) -> None: ...

    async def write_register(self, address: int, value: int) -> None:
        await self.write_registers(address, [value])


class SolarmanV5Transport(DeyeTransport):
    """Solarman V5-dongle (TCP 8899), via ``pysolarmanv5``."""

    def __init__(
        self,
        host: str,
        serial: int,
        *,
        port: int = 8899,
        unit_id: int = 1,
        timeout_s: float = 5.0,
    ) -> None:
        self.host = host
        self.serial = int(serial)
        self.port = port
        self.unit_id = unit_id
        self.timeout_s = max(1.0, float(timeout_s))
        self._client: Any = None

    async def start(self) -> None:
        if self._client is not None:
            return
        if not self.host:
            raise DeyeTransportError("Solarman V5: host ontbreekt")
        if not self.serial:
            raise DeyeTransportError(
                "Solarman V5 vereist het serienummer van de logger (staat op de dongle)"
            )
        try:
            from pysolarmanv5 import PySolarmanV5
        except ImportError as exc:  # pragma: no cover - afhankelijk van installatie
            raise DeyeTransportError("pysolarmanv5 is niet geïnstalleerd") from exc
        try:
            self._client = PySolarmanV5(
                self.host,
                self.serial,
                port=self.port,
                mb_slave_id=self.unit_id,
                socket_timeout=self.timeout_s,
                auto_reconnect=True,
            )
        except Exception as exc:
            raise DeyeTransportError(f"Solarman V5 verbinden mislukt: {exc}") from exc

    async def read_holding(self, address: int, count: int = 1) -> list[int]:
        if self._client is None:
            raise DeyeTransportError("Solarman-transport is niet gestart")
        if not 0 <= address <= 65535 or not 1 <= count <= 125:
            raise DeyeTransportError(f"ongeldig registerbereik {address}+{count}")
        try:
            values = await asyncio.wait_for(
                asyncio.to_thread(self._client.read_holding_registers, address, count),
                timeout=self.timeout_s,
            )
        except TimeoutError as exc:
            raise DeyeTransportError(f"Solarman lezen van {address} time-out") from exc
        except Exception as exc:
            raise DeyeTransportError(f"Solarman lezen van {address} mislukt: {exc}") from exc
        return [int(value) for value in values]

    async def write_registers(self, address: int, values: list[int]) -> None:
        if self._client is None:
            raise DeyeTransportError("Solarman-transport is niet gestart")
        if not 0 <= address <= 65535 or not values:
            raise DeyeTransportError(f"ongeldige schrijfopdracht {address}+{len(values)}")
        raw = [encode_register(value) for value in values]
        try:
            await asyncio.wait_for(
                asyncio.to_thread(
                    self._client.write_multiple_holding_registers, address, raw
                ),
                timeout=self.timeout_s,
            )
            return
        except TimeoutError as exc:
            raise DeyeTransportError(f"Solarman schrijven van {address} time-out") from exc
        except Exception as exc:
            if not _is_illegal_function(exc):
                raise DeyeTransportError(
                    f"Solarman schrijven van {address} mislukt: {exc}"
                ) from exc
            # Alleen bij een echte illegal-function fallback naar FC06.
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(
                        self._client.write_holding_register, address, raw[0]
                    ),
                    timeout=self.timeout_s,
                )
            except Exception as fallback_exc:
                raise DeyeTransportError(
                    f"Solarman schrijven van {address} mislukt (FC16 en FC06): {fallback_exc}"
                ) from fallback_exc

    async def close(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(client.disconnect)


class ModbusTcpTransport(DeyeTransport):
    """Modbus TCP via een RS485-naar-TCP-gateway of LAN-logger."""

    def __init__(
        self,
        host: str,
        *,
        port: int = 502,
        unit_id: int = 1,
        timeout_s: float = 3.0,
    ) -> None:
        self.host = host
        self.port = port
        self.unit_id = unit_id
        self.timeout_s = max(0.5, float(timeout_s))
        self._client: Any = None

    async def start(self) -> None:
        if self._client is not None:
            return
        if not self.host:
            raise DeyeTransportError("Modbus TCP: host ontbreekt")
        try:
            from pymodbus.client import AsyncModbusTcpClient
        except ImportError as exc:  # pragma: no cover
            raise DeyeTransportError("pymodbus is niet geïnstalleerd") from exc
        client = AsyncModbusTcpClient(self.host, port=self.port, timeout=self.timeout_s)
        try:
            connected = await asyncio.wait_for(client.connect(), timeout=self.timeout_s)
        except TimeoutError as exc:
            with contextlib.suppress(Exception):
                client.close()
            raise DeyeTransportError(
                f"Modbus TCP verbinden met {self.host}:{self.port} time-out"
            ) from exc
        if not connected:
            with contextlib.suppress(Exception):
                client.close()
            raise DeyeTransportError(
                f"Modbus TCP verbinden met {self.host}:{self.port} mislukt"
            )
        self._client = client

    async def read_holding(self, address: int, count: int = 1) -> list[int]:
        if self._client is None:
            raise DeyeTransportError("Modbus-transport is niet gestart")
        if not 0 <= address <= 65535 or not 1 <= count <= 125:
            raise DeyeTransportError(f"ongeldig registerbereik {address}+{count}")
        try:
            result = await asyncio.wait_for(
                self._client.read_holding_registers(
                    address, count=count, device_id=self.unit_id
                ),
                timeout=self.timeout_s,
            )
        except TimeoutError as exc:
            raise DeyeTransportError(f"Modbus lezen van {address} time-out") from exc
        except Exception as exc:
            raise DeyeTransportError(f"Modbus lezen van {address} mislukt: {exc}") from exc
        if result.isError():
            raise DeyeTransportError(f"Modbus lezen van {address} mislukt: {result}")
        return [int(value) for value in result.registers]

    async def write_registers(self, address: int, values: list[int]) -> None:
        if self._client is None:
            raise DeyeTransportError("Modbus-transport is niet gestart")
        if not 0 <= address <= 65535 or not values:
            raise DeyeTransportError(f"ongeldige schrijfopdracht {address}+{len(values)}")
        raw = [encode_register(value) for value in values]
        try:
            result = await asyncio.wait_for(
                self._client.write_registers(
                    address, raw, device_id=self.unit_id
                ),
                timeout=self.timeout_s,
            )
        except TimeoutError as exc:
            raise DeyeTransportError(f"Modbus schrijven van {address} time-out") from exc
        except Exception as exc:
            raise DeyeTransportError(f"Modbus schrijven van {address} mislukt: {exc}") from exc
        if not result.isError():
            return
        if not _is_illegal_function(result):
            raise DeyeTransportError(f"Modbus schrijven van {address} mislukt: {result}")
        try:
            fallback = await asyncio.wait_for(
                self._client.write_register(
                    address, raw[0], device_id=self.unit_id
                ),
                timeout=self.timeout_s,
            )
        except Exception as exc:
            raise DeyeTransportError(
                f"Modbus schrijven van {address} mislukt (FC16 en FC06): {exc}"
            ) from exc
        if fallback.isError():
            raise DeyeTransportError(
                f"Modbus schrijven van {address} mislukt (FC16 en FC06): {fallback}"
            )

    async def close(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()


class ByteSwapTransport(DeyeTransport):
    """Wrapper voor gateways die elke 16-bit register byte-swappen.

    Sommige RS485-naar-TCP-adapters staan op "byte swap" of "word swap".
    Daardoor leest register 0 bijvoorbeeld 0x0005 in plaats van 0x0500. Deze
    wrapper draait elke 16-bit waarde terug, zowel bij lezen als schrijven.
    """

    def __init__(self, inner: DeyeTransport) -> None:
        self.inner = inner

    async def start(self) -> None:
        await self.inner.start()

    async def close(self) -> None:
        await self.inner.close()

    async def read_holding(self, address: int, count: int = 1) -> list[int]:
        values = await self.inner.read_holding(address, count)
        return [swap_word(value) for value in values]

    async def write_registers(self, address: int, values: list[int]) -> None:
        await self.inner.write_registers(address, [swap_word(value) for value in values])
