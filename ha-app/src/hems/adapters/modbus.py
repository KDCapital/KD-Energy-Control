"""Modbus TCP-adapter met configureerbare registermapping.

Wat deze adapter wél doet: verbinden, cyclisch lezen, waarden decoderen
(``uint16``/``int16``/``uint32``/``int32``/``uint64``/``int64``/``float32``/
``float64``, met schaal en woordvolgorde), batterij-/PV-commando's schrijven en
die schrijfacties begrenzen met :class:`WriteGuard`.

Wat deze adapter **niet** kan: raden welke registers een fabrikant gebruikt.
SunSpec is een standaard, maar leveranciers stoppen hun vermogens- en
SoC-registers in verschillende modellen (101/102/103/124/160/802, soms met eigen
uitbreidingen) en gebruiken afwijkende schalen. Daarom zijn alle adressen
configureerbaar en moet je ze per installatie invullen. Zonder geldige
``read_points``/``write_points`` start de adapter niet met lezen en blijft de
health ``UNKNOWN`` met een duidelijke warning — hij crasht niet.

Configuratie (``options``)::

    host: "192.168.1.50"
    port: 502
    unit_id: 1
    register_map: "sunspec" | "generic"
    interval_s: 5
    timeout_s: 3
    asset_id: "battery"              # default asset voor punten zonder asset_id
    write_throttle_s: 30
    write_hysteresis: 25             # W dode band
    max_writes_per_hour: 120
    read_points:                     # verplicht voor generic
      - name: battery_power
        address: 40084
        count: 2
        data_type: int32
        scale: 1
        unit: W
        asset_id: battery
        kind: power
        register_type: holding
      - name: battery_soc
        address: 40090
        count: 1
        data_type: uint16
        scale: 0.1
        unit: "%"
        asset_id: battery
        kind: soc
    write_points:
      - name: battery_setpoint
        address: 40100
        count: 1
        data_type: int16
        scale: 1
        asset_id: battery
        kind: power
        register_type: holding

Voor SunSpec kun je dezelfde puntdefinities onder ``sunspec_points`` zetten, of
de compacte vorm ``sunspec: {power: {...}, soc: {...}}`` gebruiken. De Common
Model-header (``SunS`` op 40000) wordt bij verbinden gecontroleerd; een
afwijkende header levert alleen een warning op, zodat een leveranciersvariant
met afwijkende adressering toch werkt.

Veiligheid: schrijven gebeurt alleen bij een gewijzigde waarde, met een minimum
interval, een dode band en eenmaximum per uur. Elke beslissing staat in
``adapter.write_guard.audit``.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from hems.config import AdapterConfig
from hems.core.domain import (
    AssetConfig,
    AssetKind,
    AssetState,
    CommandAction,
    CommandResult,
    ControlCommand,
    DeviceHealth,
    MeterReading,
)
from hems.core.timeutil import DEFAULT_TZ, UTC

from .base import Adapter, AdapterSnapshot
from .write_guard import WriteGuard

DATA_TYPES: dict[str, tuple[str, int]] = {
    "uint16": ("H", 1),
    "int16": ("h", 1),
    "uint32": ("I", 2),
    "int32": ("i", 2),
    "uint64": ("Q", 4),
    "int64": ("q", 4),
    "float32": ("f", 2),
    "float64": ("d", 4),
    # Gangbare aliassen in leveranciersdocumentatie.
    "uint": ("H", 1),
    "int": ("h", 1),
    "float": ("f", 2),
    "double": ("d", 4),
}

SUNSPEC_MAGIC = (0x5375, 0x6E53)  # "SunS"


class ModbusDecodeError(ValueError):
    """Registerwaarde kon niet worden gedecodeerd."""


def decode_registers(
    registers: Sequence[int],
    data_type: str = "uint16",
    *,
    scale: float = 1.0,
    word_order: str = "big",
) -> float:
    """Decodeer Modbus-registers naar een (geschaalde) float.

    ``word_order="little"`` wisselt de 16-bit woorden, wat sommige
    omvormers voor 32/64-bitwaarden doen. Binnen een woord is de bytevolgorde
    altijd big-endian (Modbus-standaard).
    """
    fmt_info = DATA_TYPES.get(data_type.lower().strip())
    if fmt_info is None:
        raise ModbusDecodeError(f"onbekend data_type {data_type!r}")
    fmt, count = fmt_info
    if len(registers) != count:
        raise ModbusDecodeError(f"{data_type} verwacht {count} registers, kreeg {len(registers)}")
    words = [int(register) & 0xFFFF for register in registers]
    if word_order.lower() == "little" and count > 1:
        words.reverse()
    raw = b"".join(word.to_bytes(2, "big") for word in words)
    try:
        value = struct.unpack(">" + fmt, raw)[0]
    except struct.error as exc:
        raise ModbusDecodeError(f"kan {data_type} niet decoderen: {exc}") from exc
    factor = scale if scale not in (0.0, None) else 1.0
    return float(value) * factor


def encode_value(
    value: float,
    data_type: str = "uint16",
    *,
    scale: float = 1.0,
    word_order: str = "big",
) -> list[int]:
    """Codeer een float naar Modbus-registers (inverse van :func:`decode_registers`)."""
    fmt_info = DATA_TYPES.get(data_type.lower().strip())
    if fmt_info is None:
        raise ModbusDecodeError(f"onbekend data_type {data_type!r}")
    fmt, count = fmt_info
    factor = scale if scale not in (0.0, None) else 1.0
    raw_value = float(value) / factor
    if fmt not in {"f", "d"}:
        raw_value = round(raw_value)
        if math.isnan(raw_value) or math.isinf(raw_value):
            raise ModbusDecodeError("registerwaarde is NaN of oneindig")
    try:
        raw = struct.pack(">" + fmt, raw_value if fmt in {"f", "d"} else int(raw_value))
    except (struct.error, OverflowError) as exc:
        raise ModbusDecodeError(f"{value} past niet in {data_type}: {exc}") from exc
    words = [int.from_bytes(raw[index : index + 2], "big") for index in range(0, len(raw), 2)]
    if word_order.lower() == "little" and count > 1:
        words.reverse()
    return words


def sunspec_header_valid(registers: Sequence[int]) -> bool:
    """Controleer de SunSpec Common Model-header (``SunS``)."""
    return len(registers) >= 2 and (int(registers[0]), int(registers[1])) == SUNSPEC_MAGIC


@dataclass
class ModbusPoint:
    """Eén lees- of schrijfregister uit de configuratie."""

    name: str
    address: int
    count: int = 1
    data_type: str = "uint16"
    scale: float = 1.0
    unit: str = ""
    asset_id: str = ""
    kind: str = ""
    register_type: str = "holding"
    word_order: str = "big"
    writable: bool = False

    @classmethod
    def from_dict(
        cls,
        raw: dict[str, Any],
        *,
        default_asset_id: str = "",
        register_type: str = "holding",
        writable: bool = False,
    ) -> ModbusPoint | None:
        try:
            name = str(raw["name"]).strip()
            address = int(raw["address"])
        except (KeyError, TypeError, ValueError):
            return None
        if not name or address < 0:
            return None
        data_type = str(raw.get("data_type", "uint16")).lower().strip()
        if data_type not in DATA_TYPES:
            return None
        return cls(
            name=name,
            address=address,
            count=max(1, int(raw.get("count", DATA_TYPES[data_type][1]))),
            data_type=data_type,
            scale=float(raw.get("scale", 1.0)),
            unit=str(raw.get("unit", "")),
            asset_id=str(raw.get("asset_id", default_asset_id) or default_asset_id),
            kind=str(raw.get("kind", "")),
            register_type=str(raw.get("register_type", register_type)).lower(),
            word_order=str(raw.get("word_order", "big")).lower(),
            writable=bool(raw.get("writable", writable)),
        )


def parse_points(
    raw_points: Any,
    *,
    default_asset_id: str = "",
    register_type: str = "holding",
    writable: bool = False,
) -> list[ModbusPoint]:
    """Zet een lijst configuratiedicts om in geldige punten (ongeldige overslaan)."""
    if not isinstance(raw_points, list):
        return []
    points: list[ModbusPoint] = []
    for raw in raw_points:
        if not isinstance(raw, dict):
            continue
        point = ModbusPoint.from_dict(
            raw,
            default_asset_id=default_asset_id,
            register_type=register_type,
            writable=writable,
        )
        if point is not None:
            points.append(point)
    return points


def build_read_points(options: dict[str, Any], assets: list[AssetConfig]) -> list[ModbusPoint]:
    """Bepaal de leesregisters op basis van ``register_map`` en opties.

    Er wordt niets geraden: zonder expliciete adressen is de lijst leeg en geeft
    de adapter een duidelijke warning.
    """
    default_asset = str(options.get("asset_id", "")).strip()
    if not default_asset and assets:
        default_asset = _preferred_asset_id(assets)
    points = parse_points(
        options.get("read_points"),
        default_asset_id=default_asset,
        register_type=str(options.get("register_type", "holding")),
    )
    if points:
        return points
    if str(options.get("register_map", "generic")).lower() == "sunspec":
        sunspec = options.get("sunspec")
        if isinstance(sunspec, dict):
            compact = [
                {"name": name, **value}
                for name, value in sunspec.items()
                if isinstance(value, dict)
            ]
            points.extend(
                parse_points(compact, default_asset_id=default_asset, register_type="holding")
            )
        points.extend(
            parse_points(
                options.get("sunspec_points"),
                default_asset_id=default_asset,
                register_type="holding",
            )
        )
        if not points:
            points.extend(_legacy_sunspec_points(options, default_asset))
    return points


def build_write_points(options: dict[str, Any], assets: list[AssetConfig]) -> list[ModbusPoint]:
    """Bepaal de schrijfregisters; ``write_points`` is leidend."""
    default_asset = str(options.get("asset_id", "")).strip()
    if not default_asset and assets:
        default_asset = _preferred_asset_id(assets)
    return parse_points(
        options.get("write_points"),
        default_asset_id=default_asset,
        register_type=str(options.get("write_register_type", "holding")),
        writable=True,
    )


def _legacy_sunspec_points(options: dict[str, Any], default_asset: str) -> list[ModbusPoint]:
    """Compacte achterwaartse vorm: ``sunspec_power_address`` enzovoort."""
    candidates: list[dict[str, Any]] = []
    power_address = options.get("sunspec_power_address")
    soc_address = options.get("sunspec_soc_address")
    if power_address is not None:
        candidates.append(
            {
                "name": "sunspec_power",
                "address": power_address,
                "count": int(options.get("sunspec_power_count", 2)),
                "data_type": options.get("sunspec_power_type", "int32"),
                "scale": options.get("sunspec_power_scale", 1.0),
                "unit": "W",
                "kind": "power",
            }
        )
    if soc_address is not None:
        candidates.append(
            {
                "name": "sunspec_soc",
                "address": soc_address,
                "count": int(options.get("sunspec_soc_count", 1)),
                "data_type": options.get("sunspec_soc_type", "uint16"),
                "scale": options.get("sunspec_soc_scale", 0.1),
                "unit": "%",
                "kind": "soc",
            }
        )
    return parse_points(candidates, default_asset_id=default_asset)


def _preferred_asset_id(assets: list[AssetConfig]) -> str:
    for kind in (AssetKind.BATTERY, AssetKind.PV_INVERTER, AssetKind.GRID_METER):
        match = next((asset for asset in assets if asset.kind is kind), None)
        if match is not None:
            return match.id
    return assets[0].id if assets else ""


class ModbusAdapter(Adapter):
    """Modbus TCP-client met configureerbare registermap en schrijfguard."""

    type = "modbus"
    _KIND_POWER: ClassVar[tuple[str, ...]] = (
        "power",
        "battery_power",
        "pv_power",
        "grid_power",
        "ev_power",
        "active_power",
    )
    _KIND_ENERGY: ClassVar[tuple[str, ...]] = (
        "energy",
        "energy_kwh",
        "battery_energy",
        "grid_import_energy",
        "grid_export_energy",
        "pv_energy",
    )

    def __init__(
        self,
        adapter_id: str,
        config: AdapterConfig,
        assets: list[AssetConfig],
        tz: ZoneInfo = DEFAULT_TZ,
    ) -> None:
        super().__init__(adapter_id, config, assets, tz)
        opts = self.options
        self.host = str(opts.get("host", "")).strip()
        self.port = self._option_int(opts, "port", 502)
        self.unit_id = self._option_int(opts, "unit_id", 1)
        self.register_map = str(opts.get("register_map", "generic")).strip().lower()
        self.interval_s = max(0.5, self._option_float(opts, "interval_s", 5.0))
        self.timeout_s = max(0.5, self._option_float(opts, "timeout_s", 3.0))
        self.stale_after_s = max(
            self.interval_s * 3, self._option_float(opts, "stale_after_s", 30.0)
        )

        self.read_points = build_read_points(opts, assets)
        self.write_points = build_write_points(opts, assets)
        self.write_guard = WriteGuard(
            min_interval_s=self._option_float(opts, "write_throttle_s", 30.0),
            hysteresis=self._option_float(opts, "write_hysteresis", 25.0),
            max_per_hour=self._option_int(opts, "max_writes_per_hour", 120),
        )

        self._client: Any = None
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._values: dict[str, float] = {}
        self._values_by_point: dict[str, ModbusPoint] = {}
        self._last_ok: datetime | None = None
        self._last_error = ""
        self._states: list[AssetState] = []
        self._meter: MeterReading | None = None
        self._common_model_ok: bool | None = None

    # ------------------------------------------------------------------
    # Levenscyclus
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        if not self.host:
            self._set_health(DeviceHealth.UNKNOWN, "Modbus-host niet geconfigureerd")
            self._warning("Modbus: host ontbreekt; adapter blijft uit")
            return
        if not self.read_points:
            self._set_health(
                DeviceHealth.UNKNOWN,
                "geen Modbus-registers geconfigureerd (vul read_points of sunspec in)",
            )
            self._warning(
                "Modbus: geen leesregisters geconfigureerd; merkregisters moeten per installatie "
                "worden ingevuld"
            )
            return
        self._stop_event = asyncio.Event()
        self._started = True
        self._set_health(DeviceHealth.OFFLINE, "Modbus: verbinden")
        self._task = asyncio.create_task(self._run(), name=f"modbus-{self.adapter_id}")

    async def stop(self) -> None:
        self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5.0)
        client = self._client
        self._client = None
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()
        self._started = False
        self._set_health(DeviceHealth.OFFLINE, "Modbus gestopt")

    async def _run(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                await self._ensure_connected()
                await self._poll_once()
                self._last_ok = datetime.now(UTC)
                self._last_error = ""
                self._set_health(DeviceHealth.ONLINE, "Modbus: online")
                backoff = 1.0
                await self._sleep(self.interval_s)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = str(exc)
                self._set_health(DeviceHealth.OFFLINE, f"Modbus-fout: {exc}")
                self._warning(f"Modbus {self.adapter_id}: {exc}")
                await self._close_client()
                await self._sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)

    async def _sleep(self, seconds: float) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)

    async def _ensure_connected(self) -> None:
        if self._client is None:
            from pymodbus.client import AsyncModbusTcpClient

            self._client = AsyncModbusTcpClient(
                self.host,
                port=self.port,
                timeout=self.timeout_s,
                reconnect_delay=0.5,
                retries=2,
            )
        client = self._client
        if client.connected:
            return
        connected = await client.connect()
        if not connected:
            raise ConnectionError(f"geen Modbus-verbinding met {self.host}:{self.port}")
        if self.register_map == "sunspec" and self._common_model_ok is None:
            await self._check_sunspec_header(client)

    async def _check_sunspec_header(self, client: Any) -> None:
        try:
            result = await client.read_holding_registers(40000, count=2, device_id=self.unit_id)
            if result.isError():
                self._common_model_ok = False
                self._warning("Modbus: SunSpec Common Model op 40000 niet leesbaar")
                return
            self._common_model_ok = sunspec_header_valid(result.registers)
            if not self._common_model_ok:
                self._warning("Modbus: geen 'SunS'-header op 40000; controleer de registermap")
        except Exception as exc:
            self._common_model_ok = False
            self._warning(f"Modbus: SunSpec-detectie faalde: {exc}")

    async def _close_client(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()

    # ------------------------------------------------------------------
    # Lezen
    # ------------------------------------------------------------------
    async def _poll_once(self) -> None:
        client = self._client
        if client is None:
            raise ConnectionError("Modbus-client ontbreekt")
        values: dict[str, float] = {}
        failed = 0
        for point in self.read_points:
            try:
                if point.register_type == "input":
                    result = await client.read_input_registers(
                        point.address, count=point.count, device_id=self.unit_id
                    )
                else:
                    result = await client.read_holding_registers(
                        point.address, count=point.count, device_id=self.unit_id
                    )
                if result.isError():
                    failed += 1
                    self._warning(f"Modbus: punt {point.name} op {point.address} gaf een fout")
                    continue
                values[point.name] = decode_registers(
                    result.registers,
                    point.data_type,
                    scale=point.scale,
                    word_order=point.word_order,
                )
            except Exception as exc:
                failed += 1
                self._warning(f"Modbus: punt {point.name} faalde: {exc}")
        if failed == len(self.read_points) and self.read_points:
            raise ConnectionError("alle Modbus-registers faalden")
        self._values = values
        self._values_by_point = {point.name: point for point in self.read_points}
        self._states, self._meter = self._build_snapshot()
        self._last_ok = datetime.now(UTC)
        self._last_error = ""
        self._set_health(DeviceHealth.ONLINE, "Modbus: online")

    def _build_snapshot(self) -> tuple[list[AssetState], MeterReading | None]:
        now = datetime.now(UTC)
        per_asset: dict[str, dict[str, float]] = {}
        for name, value in self._values.items():
            point = self._values_by_point.get(name)
            if point is None:
                continue
            per_asset.setdefault(point.asset_id, {})[point.kind or name] = value
        states: list[AssetState] = []
        for asset in self.assets:
            data = per_asset.get(asset.id, {})
            power = 0.0
            for kind in self._KIND_POWER:
                if kind in data:
                    power = data[kind]
                    break
            soc = data.get("soc", data.get("soc_pct"))
            energy = next((data[kind] for kind in self._KIND_ENERGY if kind in data), None)
            temperature = data.get("temperature", data.get("temperature_c"))
            current = data.get("current", data.get("current_a"))
            detail = "Modbus" + (" (deels uitgelezen)" if not data else "")
            states.append(
                self._state(
                    asset,
                    power_w=power,
                    soc_pct=soc,
                    energy_kwh=energy,
                    temperature_c=temperature,
                    current_a=current,
                    phases=asset.limits.phases,
                    detail=detail,
                    extra={"points": data},
                    ts=now,
                )
            )
        meter = self._build_meter(now)
        return states, meter

    def _build_meter(self, now: datetime) -> MeterReading | None:
        if not any(asset.kind is AssetKind.GRID_METER for asset in self.assets):
            return None
        grid_power = 0.0
        energy_import: float | None = None
        energy_export: float | None = None
        grid_asset_ids = {
            asset.id for asset in self.assets if asset.kind is AssetKind.GRID_METER
        }
        for name, point in self._values_by_point.items():
            if name not in self._values:
                continue
            value = self._values[name]
            if point.kind == "grid_power" or (
                point.kind == "power" and point.asset_id in grid_asset_ids
            ):
                grid_power = value
            elif point.kind == "grid_import_energy":
                energy_import = value
            elif point.kind == "grid_export_energy":
                energy_export = value
        voltage = 230.0
        phases = 3
        grid_asset = self.first_asset_of_kind(AssetKind.GRID_METER)
        if grid_asset is not None:
            voltage = grid_asset.limits.voltage_v or voltage
            phases = grid_asset.limits.phases or phases
        per_phase = abs(grid_power) / (max(1, phases) * voltage)
        return MeterReading(
            ts=now,
            power_import_w=max(0.0, grid_power),
            power_export_w=max(0.0, -grid_power),
            current_l1_a=per_phase,
            current_l2_a=per_phase if phases >= 2 else 0.0,
            current_l3_a=per_phase if phases >= 3 else 0.0,
            voltage_l1_v=voltage,
            voltage_l2_v=voltage,
            voltage_l3_v=voltage,
            import_energy_kwh=energy_import,
            export_energy_kwh=energy_export,
            phases=phases,
            source="modbus",
            extra={"grid_power_w": grid_power},
        )

    async def read(self) -> AdapterSnapshot:
        try:
            if self._last_ok is None:
                warning = self._last_error or "Modbus: nog geen meting"
                return self._snapshot(
                    [
                        self._state(asset, online=False, detail=warning, health=DeviceHealth.OFFLINE)
                        for asset in self.assets
                    ],
                    None,
                    [f"Modbus {self.adapter_id}: {warning}"],
                )
            age = (datetime.now(UTC) - self._last_ok).total_seconds()
            if age > self.stale_after_s:
                self._set_health(DeviceHealth.OFFLINE, f"Modbus: meting {age:.0f} s oud")
                return self._snapshot(
                    self._states,
                    self._meter,
                    [f"Modbus {self.adapter_id}: meting is {age:.0f} s oud"],
                )
            return self._snapshot(self._states, self._meter)
        except Exception as exc:  # pragma: no cover - defensieve grens
            self._set_health(DeviceHealth.OFFLINE, f"Modbus-leesfout: {exc}")
            return self._snapshot([], None, [f"Modbus {self.adapter_id}: leesfout {exc}"])

    # ------------------------------------------------------------------
    # Schrijven
    # ------------------------------------------------------------------
    async def apply(self, command: ControlCommand) -> CommandResult:
        try:
            return await self._apply(command)
        except Exception as exc:  # pragma: no cover - defensieve grens
            return self._failure(command, f"Modbus kon commando niet uitvoeren: {exc}")

    async def _apply(self, command: ControlCommand) -> CommandResult:
        asset = self.asset(command.asset_id)
        if asset is None:
            return self._failure(command, f"onbekend asset {command.asset_id!r}")
        if command.action is CommandAction.SET_POWER and asset.kind is AssetKind.BATTERY:
            raw = command.value if command.value is not None else command.payload.get("power_w")
            if raw is None:
                return self._failure(command, "SET_POWER zonder waarde")
            battery_value = self._clamp_battery_power(float(raw), asset)
            point = self._find_write_point(asset.id, ("power", "battery_power", "setpoint"))
            if point is None:
                return self._result(
                    command,
                    ok=False,
                    applied=False,
                    message="geen schrijfregister voor batterijvermogen geconfigureerd (write_points)",
                )
            return await self._write_point(command, point, battery_value)
        if command.action is CommandAction.CURTAIL and asset.kind is AssetKind.PV_INVERTER:
            value = command.value if command.value is not None else command.payload.get("limit_w")
            if value is None:
                return self._failure(command, "CURTAIL zonder vermogenslimiet")
            point = self._find_write_point(asset.id, ("curtail", "power_limit", "power"))
            if point is None:
                return self._result(
                    command,
                    ok=False,
                    applied=False,
                    message="geen schrijfregister voor PV-curtailment geconfigureerd",
                )
            return await self._write_point(command, point, max(0.0, float(value)))
        if command.action is CommandAction.SET_ON_OFF and asset.kind is AssetKind.BATTERY:
            return self._result(
                command,
                ok=False,
                applied=False,
                message="Modbus-batterij gebruikt SET_POWER (0 W = stoppen), niet SET_ON_OFF",
            )
        return self._failure(command, f"Modbus ondersteunt actie {command.action.value!r} niet voor dit asset")

    def _clamp_battery_power(self, value: float, asset: AssetConfig) -> float:
        limits = asset.limits
        maximum_charge = limits.max_charge_w if limits.max_charge_w else 5000.0
        maximum_discharge = limits.max_discharge_w if limits.max_discharge_w else 5000.0
        return max(-maximum_discharge, min(value, maximum_charge))

    def _find_write_point(self, asset_id: str, kinds: tuple[str, ...]) -> ModbusPoint | None:
        for point in self.write_points:
            if point.asset_id and point.asset_id != asset_id:
                continue
            if point.kind in kinds or point.name in kinds:
                return point
        return None

    async def _write_point(
        self, command: ControlCommand, point: ModbusPoint, value: float
    ) -> CommandResult:
        if self._client is None or not getattr(self._client, "connected", False):
            try:
                await self._ensure_connected()
            except Exception as exc:
                return self._result(
                    command, ok=False, applied=False, message=f"geen Modbus-verbinding: {exc}"
                )
        key = f"{point.asset_id}:{point.kind or point.name}"
        now = datetime.now(UTC)
        if not self.write_guard.should_write(key, value, now):
            reason = self.write_guard.audit[-1].reason if self.write_guard.audit else "geblokkeerd"
            return self._result(
                command,
                ok=True,
                applied=False,
                message=f"schrijfactie overgeslagen ({reason})",
            )
        try:
            registers = encode_value(
                value,
                point.data_type,
                scale=point.scale,
                word_order=point.word_order,
            )
        except ModbusDecodeError as exc:
            return self._failure(command, f"waarde {value} kon niet worden gecodeerd: {exc}")
        client = self._client
        try:
            if point.register_type == "coil":
                result = await client.write_coil(point.address, bool(value), device_id=self.unit_id)
            elif len(registers) == 1:
                result = await client.write_register(
                    point.address, registers[0], device_id=self.unit_id
                )
            else:
                result = await client.write_registers(
                    point.address, registers, device_id=self.unit_id
                )
        except Exception as exc:
            return self._result(command, ok=False, applied=False, message=f"Modbus-write faalde: {exc}")
        if result.isError():
            self._warning(f"Modbus: schrijven naar {point.name} gaf een fout")
            return self._result(command, ok=False, applied=False, message="Modbus gaf een fout bij schrijven")
        self.write_guard.record(key, value, datetime.now(UTC))
        return self._result(
            command,
            ok=True,
            applied=True,
            message=f"{point.name} = {value:g} geschreven ({len(registers)} register(s))",
        )


#: Alternatieve klassenaam voor embedders.
ModbusTCPAdapter = ModbusAdapter


#: Korte aliassen voor de decodeer-/codeerfuncties.
decode_register = decode_registers
encode_registers = encode_value
