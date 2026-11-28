"""DSMR 5.0 P1-lezer met eigen telegramparser en CRC16/IBM.

Waarom een eigen parser? De ``dsmr-parser``-dependency is niet nodig voor de
velden die een HEMS gebruikt, en een eigen parser maakt de CRC-afhandeling en
foutdiagnose expliciet. Het telegram begint met ``/`` en eindigt met ``!``,
gevolgd door vier hexadecimale CRC-cijfers. De CRC wordt berekend over alle
bytes vanaf ``/`` tot en met ``!`` (dus exclusief de CRC zelf).

Ondersteunde verbindingen:

* **TCP** (P1-over-IP, bijvoorbeeld een SlimmeMeterGateway of Home Assistant
  add-on) via ``asyncio``-streams naar ``host:port`` (default 8089).
* **Serieel** via pyserial in een executor-thread, 8N1, ``serial_port`` en
  ``baudrate`` (DSMR 5: 115200).

Opties::

    mode            "tcp" | "serial"   (default: tcp als host gevuld is)
    host / port     192.168.x.x / 8089
    serial_port     /dev/ttyUSB0
    baudrate        115200
    strict_crc      true      bij false wordt een CRC-fout alleen een warning
    stale_after_s   30        ouder dan dit => health offline
    read_timeout_s  30        timeout per regel; daarna reconnect
    connect_timeout_s 10
    phases          3         alleen voor de AssetState-weergave

De lezer draait één achtergrondtaak met exponentiële backoff (1, 2, 4, ... max
30 s). :meth:`DsmrP1Adapter.read` doet **geen** I/O en geeft altijd de laatst
ontvangen meting terug; de gezondheid gaat naar ``OFFLINE`` zodra die meting
ouder is dan ``stale_after_s``. Bij ``stop()`` wordt de socket of seriële poort
gesloten en de taak geannuleerd, zodat er geen thread blijft hangen.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from hems.config import AdapterConfig
from hems.core.domain import (
    AssetConfig,
    AssetKind,
    CommandResult,
    ControlCommand,
    DeviceHealth,
    MeterReading,
)
from hems.core.timeutil import DEFAULT_TZ, UTC

from .base import Adapter, AdapterSnapshot

_OBIS_LINE = re.compile(r"^([0-9A-Za-z][0-9A-Za-z:\-.]*)(?:\((.*)\))?$")
_GROUP = re.compile(r"\(([^()]*)\)")
_HEX = re.compile(r"^[0-9A-Fa-f]{4}$")

MAX_BACKOFF_S = 30.0


class DsmrError(ValueError):
    """Basisfout voor onleesbare of afgekeurde P1-telegrammen."""


class DsmrCrcError(DsmrError):
    """De CRC16 van het telegram klopt niet."""


class DsmrIncompleteError(DsmrError):
    """Het telegram mist een begin-, eind- of CRC-veld."""


def crc16_ibm(data: bytes | str) -> int:
    """CRC16/IBM (reflected poly 0xA001, init 0) zoals DSMR voorschrijft."""
    payload = data.encode("ascii") if isinstance(data, str) else data
    crc = 0
    for byte in payload:
        crc ^= byte
        for _ in range(8):
            if crc & 0x0001:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def _as_float(raw: str) -> float | None:
    if raw is None:
        return None
    value = raw.strip()
    if not value:
        return None
    # Eenheden staan achter '*' (kWh, kW, m3, A, V); decimalen zijn punten,
    # sommige meters gebruiken een komma.
    value = value.split("*", 1)[0].strip().replace(",", ".")
    try:
        return float(value)
    except ValueError:
        return None


def _unit(raw: str) -> str:
    if "*" not in raw:
        return ""
    return raw.split("*", 1)[1].strip()


def _power_w(raw: str) -> float | None:
    value = _as_float(raw)
    if value is None:
        return None
    unit = _unit(raw).lower()
    return value * 1000.0 if unit == "kw" else value


def _energy_kwh(raw: str) -> float | None:
    return _as_float(raw)


def _parse_timestamp(raw: str, tz: ZoneInfo) -> datetime | None:
    """Parse ``YYMMDDhhmmss`` (optioneel met S/W-suffix) naar aware datetime."""
    digits = re.sub(r"[^0-9]", "", raw)
    if len(digits) < 12:
        return None
    try:
        local = datetime.strptime(digits[:12], "%y%m%d%H%M%S").replace(tzinfo=tz)
    except ValueError:
        return None
    return local.astimezone(UTC)


@dataclass
class DsmrTelegram:
    """Geparseerde P1-meting; alle energiewaarden in kWh, vermogens in W."""

    version: str = ""
    timestamp: datetime | None = None
    import_energy_low_kwh: float | None = None
    import_energy_high_kwh: float | None = None
    export_energy_low_kwh: float | None = None
    export_energy_high_kwh: float | None = None
    power_import_w: float = 0.0
    power_export_w: float = 0.0
    current_l1_a: float | None = None
    current_l2_a: float | None = None
    current_l3_a: float | None = None
    voltage_l1_v: float | None = None
    voltage_l2_v: float | None = None
    voltage_l3_v: float | None = None
    gas_m3: float | None = None
    gas_ts: datetime | None = None
    tariff_indicator: int | None = None
    raw: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def import_energy_kwh(self) -> float | None:
        low, high = self.import_energy_low_kwh, self.import_energy_high_kwh
        if low is None and high is None:
            return None
        return round((low or 0.0) + (high or 0.0), 6)

    @property
    def export_energy_kwh(self) -> float | None:
        low, high = self.export_energy_low_kwh, self.export_energy_high_kwh
        if low is None and high is None:
            return None
        return round((low or 0.0) + (high or 0.0), 6)

    @property
    def net_power_w(self) -> float:
        return self.power_import_w - self.power_export_w

    def to_meter_reading(
        self,
        *,
        phases: int = 3,
        received_at: datetime | None = None,
        source: str = "dsmr_p1",
    ) -> MeterReading:
        """Vertaal het telegram naar het canonieke :class:`MeterReading`."""
        ts = self.timestamp or received_at or datetime.now(UTC)
        return MeterReading(
            ts=ts,
            power_import_w=max(0.0, self.power_import_w),
            power_export_w=max(0.0, self.power_export_w),
            current_l1_a=abs(self.current_l1_a or 0.0),
            current_l2_a=abs(self.current_l2_a or 0.0),
            current_l3_a=abs(self.current_l3_a or 0.0),
            voltage_l1_v=self.voltage_l1_v or 230.0,
            voltage_l2_v=self.voltage_l2_v or 230.0,
            voltage_l3_v=self.voltage_l3_v or 230.0,
            import_energy_kwh=self.import_energy_kwh,
            export_energy_kwh=self.export_energy_kwh,
            gas_m3=self.gas_m3,
            tariff_indicator=self.tariff_indicator,
            phases=phases,
            source=source,
            extra={
                "import_low_kwh": self.import_energy_low_kwh,
                "import_high_kwh": self.import_energy_high_kwh,
                "export_low_kwh": self.export_energy_low_kwh,
                "export_high_kwh": self.export_energy_high_kwh,
                "gas_ts": self.gas_ts.isoformat() if self.gas_ts else None,
                "version": self.version,
            },
        )


def parse_telegram(
    text: str,
    *,
    strict_crc: bool = True,
    tz: ZoneInfo = DEFAULT_TZ,
) -> DsmrTelegram:
    """Parse één compleet P1-telegram.

    Raises
    ------
    DsmrIncompleteError
        Als ``/``, ``!`` of de CRC-veld ontbreekt.
    DsmrCrcError
        Als de CRC niet klopt en ``strict_crc`` waar is.
    """
    if not text:
        raise DsmrIncompleteError("leeg telegram")
    end = text.rfind("!")
    if end < 0:
        raise DsmrIncompleteError("telegram zonder '!'-einde")
    start = text.rfind("/", 0, end)
    if start < 0:
        raise DsmrIncompleteError("telegram zonder '/'-begin")
    crc_field = text[end + 1 :].strip().split()[0] if text[end + 1 :].strip() else ""
    if len(crc_field) < 4 or not _HEX.match(crc_field[:4]):
        raise DsmrIncompleteError("telegram zonder geldige CRC")
    body = text[start : end + 1]
    expected = int(crc_field[:4], 16)
    actual = crc16_ibm(body)
    warnings: list[str] = []
    if expected != actual:
        message = f"CRC-fout: verwacht {expected:04X}, berekend {actual:04X}"
        if strict_crc:
            raise DsmrCrcError(message)
        warnings.append(message)

    result = DsmrTelegram(warnings=warnings)
    for raw_line in body[1:].replace("\r", "").split("\n"):
        line = raw_line.strip()
        if not line or line.endswith("!"):
            continue
        match = _OBIS_LINE.match(line)
        if match is None:
            continue
        obis = match.group(1)
        groups = _GROUP.findall(line)
        if not groups:
            continue
        result.raw[obis] = groups[-1]
        value = groups[-1]
        if obis == "1-3:0.2.8":
            result.version = value.strip()
        elif obis == "0-0:1.0.0":
            result.timestamp = _parse_timestamp(value, tz)
        elif obis == "1-0:1.8.1":
            result.import_energy_low_kwh = _energy_kwh(value)
        elif obis == "1-0:1.8.2":
            result.import_energy_high_kwh = _energy_kwh(value)
        elif obis == "1-0:2.8.1":
            result.export_energy_low_kwh = _energy_kwh(value)
        elif obis == "1-0:2.8.2":
            result.export_energy_high_kwh = _energy_kwh(value)
        elif obis == "1-0:1.7.0":
            result.power_import_w = _power_w(value) or 0.0
        elif obis == "1-0:2.7.0":
            result.power_export_w = _power_w(value) or 0.0
        elif obis == "1-0:31.7.0":
            result.current_l1_a = _as_float(value)
        elif obis == "1-0:51.7.0":
            result.current_l2_a = _as_float(value)
        elif obis == "1-0:71.7.0":
            result.current_l3_a = _as_float(value)
        elif obis == "1-0:32.7.0":
            result.voltage_l1_v = _as_float(value)
        elif obis == "1-0:52.7.0":
            result.voltage_l2_v = _as_float(value)
        elif obis == "1-0:72.7.0":
            result.voltage_l3_v = _as_float(value)
        elif obis == "0-1:24.2.1":
            if len(groups) >= 2:
                result.gas_ts = _parse_timestamp(groups[0], tz)
                result.gas_m3 = _as_float(groups[1])
            else:
                result.gas_m3 = _as_float(value)
        elif obis == "0-0:96.14.0":
            tariff = _as_float(value)
            result.tariff_indicator = int(tariff) if tariff is not None else None
    return result


class _TelegramBuffer:
    """Verzamelregels tot een compleet telegram (voor TCP en serieel)."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def feed(self, line: str) -> str | None:
        cleaned = line.strip("\r\n")
        if cleaned.startswith("/"):
            self.lines = [cleaned]
        elif self.lines:
            self.lines.append(cleaned)
        else:
            return None
        if cleaned.startswith("!") or cleaned.endswith("!"):
            text = "\n".join(self.lines)
            self.lines = []
            return text
        return None


class DsmrP1Adapter(Adapter):
    """Leest een DSMR 5.0 P1-telegram via TCP of een seriële poort."""

    type = "dsmr_p1"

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
        self.port = self._option_int(opts, "port", 8089)
        self.serial_port = str(opts.get("serial_port", "/dev/ttyUSB0")).strip()
        self.baudrate = self._option_int(opts, "baudrate", 115200)
        self.mode = str(opts.get("mode", "tcp" if self.host else "serial")).strip().lower()
        self.strict_crc = self._option_bool(opts, "strict_crc", True)
        self.stale_after_s = max(1.0, self._option_float(opts, "stale_after_s", 30.0))
        self.read_timeout_s = max(0.5, self._option_float(opts, "read_timeout_s", 30.0))
        self.connect_timeout_s = max(0.5, self._option_float(opts, "connect_timeout_s", 10.0))

        grid = self.first_asset_of_kind(AssetKind.GRID_METER)
        self.phases = self._option_int(opts, "phases", grid.limits.phases if grid and grid.limits.phases else 3)
        self.phases = max(1, self.phases)

        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._writer: asyncio.StreamWriter | None = None
        self._serial: Any = None
        self._telegram: DsmrTelegram | None = None
        self._last_received: datetime | None = None
        self._last_error = ""

    # ------------------------------------------------------------------
    # Levenscyclus
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        if self.mode not in {"tcp", "serial"}:
            self._set_health(DeviceHealth.OFFLINE, f"onbekende DSMR-modus {self.mode!r}")
            self._warning(f"DSMR: onbekende modus {self.mode!r}")
            return
        if self.mode == "tcp" and not self.host:
            self._set_health(DeviceHealth.UNKNOWN, "TCP-host niet geconfigureerd")
            self._warning("DSMR: host ontbreekt; adapter blijft uit")
            return
        self._stop_event = asyncio.Event()
        self._started = True
        self._set_health(DeviceHealth.OFFLINE, "DSMR: verbinden")
        self._task = asyncio.create_task(self._run(), name=f"dsmr-{self.adapter_id}")

    async def stop(self) -> None:
        self._stop_event.set()
        writer = self._writer
        self._writer = None
        if writer is not None:
            with contextlib.suppress(Exception):
                writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        serial_port = self._serial
        self._serial = None
        if serial_port is not None:
            with contextlib.suppress(Exception):
                serial_port.close()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5.0)
        self._started = False
        self._set_health(DeviceHealth.OFFLINE, "DSMR gestopt")

    async def _run(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                if self.mode == "tcp":
                    await self._tcp_session()
                else:
                    await self._serial_session()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = str(exc)
                self._set_health(DeviceHealth.OFFLINE, f"DSMR-fout: {exc}")
                self._warning(f"DSMR {self.adapter_id}: {exc}")
            if self._stop_event.is_set():
                break
            if self._last_received is not None and (datetime.now(UTC) - self._last_received).total_seconds() < 1.0:
                backoff = 1.0
            await self._sleep(backoff)
            backoff = min(backoff * 2.0, MAX_BACKOFF_S)

    async def _sleep(self, seconds: float) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)

    async def _tcp_session(self) -> None:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port), timeout=self.connect_timeout_s
        )
        self._writer = writer
        self._set_health(DeviceHealth.OFFLINE, "DSMR: verbonden, wacht op telegram")
        buffer = _TelegramBuffer()
        try:
            while not self._stop_event.is_set():
                raw = await asyncio.wait_for(reader.readline(), timeout=self.read_timeout_s)
                if not raw:
                    raise ConnectionError("verbinding door meter gesloten")
                line = raw.decode("ascii", errors="replace")
                telegram = buffer.feed(line)
                if telegram is not None:
                    self._handle_telegram(telegram)
        finally:
            with contextlib.suppress(Exception):
                writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            if self._writer is writer:
                self._writer = None

    async def _serial_session(self) -> None:
        try:
            import serial  # pyserial; alleen nodig voor seriële modus
        except ImportError as exc:  # pragma: no cover - dependency is aanwezig
            raise RuntimeError("pyserial is niet geïnstalleerd") from exc
        baudrate = self.baudrate
        port = self.serial_port

        def _open() -> Any:
            return serial.Serial(
                port=port,
                baudrate=baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=1.0,
            )

        serial_device = await asyncio.to_thread(_open)
        self._serial = serial_device
        self._set_health(DeviceHealth.OFFLINE, "DSMR: seriële poort open, wacht op telegram")
        last_data = datetime.now(UTC)
        buffer = _TelegramBuffer()
        try:
            while not self._stop_event.is_set():
                raw = await asyncio.to_thread(serial_device.readline)
                if self._stop_event.is_set():
                    break
                if raw:
                    last_data = datetime.now(UTC)
                    telegram = buffer.feed(raw.decode("ascii", errors="replace"))
                    if telegram is not None:
                        self._handle_telegram(telegram)
                elif (datetime.now(UTC) - last_data).total_seconds() > self.read_timeout_s:
                    raise TimeoutError("geen P1-data binnen read_timeout_s")
        finally:
            with contextlib.suppress(Exception):
                serial_device.close()
            if self._serial is serial_device:
                self._serial = None

    # ------------------------------------------------------------------
    # Verwerken
    # ------------------------------------------------------------------
    def _handle_telegram(self, text: str) -> None:
        try:
            telegram = parse_telegram(text, strict_crc=self.strict_crc, tz=self.tz)
        except DsmrError as exc:
            self._last_error = str(exc)
            self._set_health(DeviceHealth.DEGRADED, f"DSMR: {exc}")
            self._warning(f"DSMR {self.adapter_id}: {exc}")
            return
        for warning in telegram.warnings:
            self._warning(f"DSMR {self.adapter_id}: {warning}")
        self._telegram = telegram
        self._last_received = datetime.now(UTC)
        self._last_error = ""
        self._set_health(DeviceHealth.ONLINE, "DSMR: telegram ontvangen")

    async def read(self) -> AdapterSnapshot:
        try:
            now = datetime.now(UTC)
            if self._telegram is None:
                self._set_health(DeviceHealth.OFFLINE, self._last_error or "DSMR: nog geen telegram")
                warning = self._last_error or "nog geen DSMR-telegram ontvangen"
                states = [
                    self._state(asset, online=False, health=DeviceHealth.OFFLINE, detail=warning)
                    for asset in self.assets
                    if asset.kind is AssetKind.GRID_METER
                ]
                return self._snapshot(states, None, [f"DSMR {self.adapter_id}: {warning}"])
            age = (now - self._last_received).total_seconds() if self._last_received else float("inf")
            stale = age > self.stale_after_s
            if stale:
                self._set_health(DeviceHealth.OFFLINE, f"DSMR: meting {age:.0f} s oud")
            elif self._health is not DeviceHealth.ONLINE:
                self._set_health(DeviceHealth.ONLINE, "DSMR: online")
            meter = self._telegram.to_meter_reading(
                phases=self.phases,
                received_at=self._last_received,
            )
            states = [
                self._state(
                    asset,
                    power_w=meter.net_power_w,
                    energy_kwh=(meter.import_energy_kwh or 0.0) + (meter.export_energy_kwh or 0.0),
                    phases=self.phases,
                    online=not stale,
                    detail="DSMR P1" + (" (verouderd)" if stale else ""),
                    extra={"tariff_indicator": meter.tariff_indicator, "signal_age_s": round(age, 1)},
                    ts=meter.ts,
                    health=DeviceHealth.OFFLINE if stale else DeviceHealth.ONLINE,
                )
                for asset in self.assets
                if asset.kind is AssetKind.GRID_METER
            ]
            warnings = [f"DSMR {self.adapter_id}: meting is {age:.0f} s oud"] if stale else []
            return self._snapshot(states, meter, warnings)
        except Exception as exc:  # pragma: no cover - defensieve grens
            self._set_health(DeviceHealth.OFFLINE, f"DSMR-leesfout: {exc}")
            return self._snapshot([], None, [f"DSMR {self.adapter_id}: leesfout {exc}"])

    async def apply(self, command: ControlCommand) -> CommandResult:
        return self._result(
            command,
            ok=False,
            applied=False,
            message="DSMR P1 is alleen-lezen; gebruik een andere adapter voor sturing",
        )


#: Alternatieve klassenaam voor embedders.
DsmrAdapter = DsmrP1Adapter


#: Korte alias voor de CRC-functie.
crc16 = crc16_ibm
