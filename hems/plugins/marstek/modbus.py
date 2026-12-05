"""Modbus TCP/RTU-transport voor Marstek Venus-accu's.

De Venus E 3.0 luistert op poort 502 van de RJ45-poort (niet op WiFi) en
accepteert één TCP-verbinding. Tussen requests hoort circa 150 ms te zitten.
Gen2-units gebruiken andere SOC-/vermogensregisters; de controleregisters zijn
gelijk. Dit bestand bevat zowel de transportlaag als de client die de
registers naar :class:`MarstekStatus` vertaalt.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from .client import MarstekError
from .models import MarstekStatus, detect_model
from .profiles import (
    CONTROL_BLOCKS,
    CONTROL_MODE_OFF,
    CONTROL_MODE_ON,
    GEN2,
    GEN3,
    Block,
    Profile,
    decode_block,
    profile_by_id,
)

logger = logging.getLogger(__name__)

REQUEST_GAP_S = 0.15
CONNECT_TIMEOUT_S = 5.0


class ModbusTransport:
    """Minimale Modbus-client met één verbinding en vaste pacing."""

    def __init__(
        self,
        *,
        host: str = "",
        port: int = 502,
        device: str = "",
        unit_id: int = 1,
        baudrate: int = 115200,
        parity: str = "N",
        stopbits: int = 1,
        timeout_s: float = 4.0,
        request_gap_s: float = REQUEST_GAP_S,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.device = device
        self.unit_id = int(unit_id)
        self.baudrate = int(baudrate)
        self.parity = parity.upper()[:1] or "N"
        self.stopbits = int(stopbits)
        self.timeout_s = max(0.5, float(timeout_s))
        self.request_gap_s = max(0.0, float(request_gap_s))
        self._client: Any = None
        self._lock = asyncio.Lock()
        self._last_request = 0.0

    @property
    def serial(self) -> bool:
        return bool(self.device)

    async def start(self) -> None:
        if self._client is not None:
            return
        client: Any
        if self.serial:
            from pymodbus.client import AsyncModbusSerialClient

            client = AsyncModbusSerialClient(
                port=self.device,
                baudrate=self.baudrate,
                parity=self.parity,
                stopbits=self.stopbits,
                bytesize=8,
                timeout=self.timeout_s,
            )
            label = self.device
        else:
            if not self.host:
                raise MarstekError("Modbus: host of seriële poort ontbreekt")
            from pymodbus.client import AsyncModbusTcpClient

            client = AsyncModbusTcpClient(
                self.host,
                port=self.port,
                timeout=self.timeout_s,
            )
            label = f"{self.host}:{self.port}"
        try:
            connected = await asyncio.wait_for(client.connect(), timeout=CONNECT_TIMEOUT_S)
        except TimeoutError as exc:
            with contextlib.suppress(Exception):
                client.close()
            raise MarstekError(f"Modbus verbinden met {label} time-out") from exc
        except Exception as exc:
            with contextlib.suppress(Exception):
                client.close()
            raise MarstekError(f"Modbus verbinden met {label} mislukt: {exc}") from exc
        if not connected:
            with contextlib.suppress(Exception):
                client.close()
            raise MarstekError(f"Modbus verbinden met {label} mislukt")
        self._client = client

    async def _pace(self) -> None:
        if not self.request_gap_s or not self._last_request:
            return
        remaining = self.request_gap_s - (time.monotonic() - self._last_request)
        if remaining > 0:
            await asyncio.sleep(remaining)

    async def read_holding(self, address: int, count: int) -> list[int]:
        if self._client is None:
            raise MarstekError("Modbus-transport is niet gestart")
        if count < 1 or count > 125:
            raise MarstekError(f"ongeldig registerbereik {address}+{count}")
        async with self._lock:
            await self._pace()
            try:
                result = await asyncio.wait_for(
                    self._client.read_holding_registers(
                        address, count=count, device_id=self.unit_id
                    ),
                    timeout=self.timeout_s,
                )
            except TimeoutError as exc:
                raise MarstekError(f"Modbus lezen van {address} time-out") from exc
            except Exception as exc:
                raise MarstekError(f"Modbus lezen van {address} mislukt: {exc}") from exc
            finally:
                self._last_request = time.monotonic()
        if result.isError():
            raise MarstekError(f"Modbus lezen van {address} mislukt: {result}")
        return [int(value) for value in result.registers]

    async def write_register(self, address: int, value: int) -> None:
        if self._client is None:
            raise MarstekError("Modbus-transport is niet gestart")
        raw = int(value) & 0xFFFF
        async with self._lock:
            await self._pace()
            try:
                result = await asyncio.wait_for(
                    self._client.write_register(
                        address, raw, device_id=self.unit_id
                    ),
                    timeout=self.timeout_s,
                )
            except TimeoutError as exc:
                raise MarstekError(f"Modbus schrijven van {address} time-out") from exc
            except Exception as exc:
                raise MarstekError(f"Modbus schrijven van {address} mislukt: {exc}") from exc
            finally:
                self._last_request = time.monotonic()
        if result.isError():
            raise MarstekError(f"Modbus schrijven van {address} mislukt: {result}")

    async def close(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()


class ModbusMarstekClient:
    """Modbus-implementatie van de Marstek-clientinterface."""

    def __init__(
        self,
        *,
        host: str = "",
        port: int = 502,
        device: str = "",
        unit_id: int = 1,
        baudrate: int = 115200,
        parity: str = "N",
        stopbits: int = 1,
        timeout_s: float = 4.0,
        generation: str = "auto",
    ) -> None:
        self.host = host
        self.port = int(port)
        self.device = device
        self._transport = ModbusTransport(
            host=host,
            port=port,
            device=device,
            unit_id=unit_id,
            baudrate=baudrate,
            parity=parity,
            stopbits=stopbits,
            timeout_s=timeout_s,
        )
        self._generation = str(generation or "auto")
        self._profile = GEN3
        self._status = MarstekStatus()
        self._work_mode = 1
        self._control_on = False
        self._last_values: dict[str, Any] = {}

    @property
    def transport_name(self) -> str:
        return "modbus_rtu" if self.device else "modbus_tcp"

    @property
    def profile(self) -> Profile:
        return self._profile

    async def start(self) -> None:
        await self._transport.start()
        self._profile = await self._probe_profile()
        await self._read_identity()
        await self.read_status()
        forced = self._last_values.get("forced_action")
        if self._control_on and forced in (1, 2):
            # Na een crash kan een forced setpoint zijn blijven staan; eerst
            # veilig terug naar Auto voordat de HEMS een nieuw plan stuurt.
            await self.release(idle=False)

    async def _probe_profile(self) -> Profile:
        requested = profile_by_id(self._generation)
        if requested is not None:
            return requested
        # Gen3 heeft BMS-SOC op 34002 en een BMS-spanning op 34000. Gen2
        # heeft daar andere/geen registers. Beide signalen gebruiken zodat een
        # lege accu (SOC 0) niet als Gen2 wordt gezien.
        try:
            values = await self._transport.read_holding(34000, 3)
            voltage = float(values[0])
            soc = float(values[2])
            if voltage > 1000 or 0 < soc <= 1000:
                return GEN3
        except MarstekError:
            pass
        return GEN2

    async def _read_identity(self) -> None:
        block = next(
            (item for item in self._profile.blocks if any(f.name == "model_name" for f in item.fields.values())),
            None,
        )
        if block is None:
            return
        with contextlib.suppress(MarstekError):
            registers = await self._transport.read_holding(block.address, block.count)
            values = decode_block(block, registers)
            name = str(values.get("model_name") or "")
            if name:
                self._status.model = name
                model = detect_model(name)
                self._status.model_label = model.label

    async def close(self) -> None:
        await self._transport.close()

    async def read_register_block(self, address: int, count: int) -> list[int]:
        return await self._transport.read_holding(address, count)

    async def _read_blocks(self, blocks: tuple[Block, ...]) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for block in blocks:
            try:
                registers = await self._transport.read_holding(block.address, block.count)
            except MarstekError:
                if block.optional:
                    continue
                raise
            values.update(decode_block(block, registers))
        return values

    async def read_status(self) -> MarstekStatus:
        values = await self._read_blocks(self._profile.blocks)
        control = await self._read_blocks(CONTROL_BLOCKS)
        values.update(control)
        self._last_values = dict(values)

        status = self._status
        if self._profile.generation >= 3:
            soc = values.get("bms_soc_pct")
            if soc is None:
                soc = values.get("soc_pct")
            power = values.get("battery_power_w")
            if power is None and values.get("ac_power_w") is not None:
                # AC-vermogen is positief bij leveren (ontladen).
                power = -float(values["ac_power_w"])
        else:
            soc = values.get("soc_pct")
            power = values.get("ac_power_w")
            if power is not None:
                power = -float(power)
        if soc is not None:
            status.soc_pct = max(0.0, min(100.0, float(soc)))
        if power is not None:
            status.power_w = float(power)
        temperature = values.get("internal_temperature_c")
        if temperature is None:
            temperature = values.get("battery_temperature_c")
        if temperature is not None:
            status.temperature_c = float(temperature)
        if values.get("total_charge_kwh") is not None:
            status.energy_charge_kwh = float(values["total_charge_kwh"])
        if values.get("total_discharge_kwh") is not None:
            status.energy_discharge_kwh = float(values["total_discharge_kwh"])
        if values.get("max_charge_w") is not None:
            status.max_charge_w = float(values["max_charge_w"])
        if values.get("max_discharge_w") is not None:
            status.max_discharge_w = float(values["max_discharge_w"])
        if values.get("inverter_state") is not None:
            status.inverter_state = int(values["inverter_state"])
        if values.get("work_mode") is not None:
            self._work_mode = int(values["work_mode"])
        if values.get("control_mode") is not None:
            self._control_on = int(values["control_mode"]) == CONTROL_MODE_ON
        status.mode = "Passive" if self._control_on else "Auto"
        status.raw["modbus"] = values
        if self._profile.id == "venus_gen3":
            status.model_label = status.model_label or "Venus E 3.0"
        else:
            status.model_label = status.model_label or "Venus E (Gen2)"
        return status

    async def set_power(self, power_w: float, duration_s: float) -> None:
        value = round(power_w)
        if value > 0:
            await self._write_control(42010, 1)
            await self._write_control(42020, value)
        elif value < 0:
            await self._write_control(42010, 2)
            await self._write_control(42021, abs(value))
        else:
            await self._write_control(42010, 0)
        self._control_on = True

    async def release(self, *, idle: bool) -> None:
        with contextlib.suppress(MarstekError):
            await self._write_control(42010, 0)
        if idle:
            with contextlib.suppress(MarstekError):
                await self._write_control(42020, 0)
            with contextlib.suppress(MarstekError):
                await self._write_control(42021, 0)
            # Control mode blijft aan: de unit blijft op 0 W staan.
            return
        with contextlib.suppress(MarstekError):
            await self._write_control(42000, CONTROL_MODE_OFF)
        with contextlib.suppress(MarstekError):
            await self._write_control(43000, self._work_mode)
        self._control_on = False

    async def _write_control(self, address: int, value: int) -> None:
        if address == 42000 and value == CONTROL_MODE_ON:
            await self._transport.write_register(42000, CONTROL_MODE_ON)
            return
        if not self._control_on and address != 42000:
            await self._transport.write_register(42000, CONTROL_MODE_ON)
            self._control_on = True
        await self._transport.write_register(address, value)
