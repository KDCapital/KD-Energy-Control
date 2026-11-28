"""UTC-first tijdhulpen.

Alle interne tijdstempels zijn timezone-aware UTC. Lokale tijd (Europe/Amsterdam)
wordt uitsluitend gebruikt aan de randen: bij het inlezen van contracttarieven,
het tonen van grafieken en het bepalen van een kalenderdag. Zo blijven
zomer-/wintertijd correct (een etmaal telt 92, 96 of 100 kwartieren).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = UTC
DEFAULT_TZ = ZoneInfo("Europe/Amsterdam")
QUARTER = timedelta(minutes=15)


class NaiveDatetimeError(ValueError):
    """Een intern tijdstempel zonder tijdzone is een programmeerfout."""


def ensure_utc(value: datetime) -> datetime:
    """Valideer dat *value* timezone-aware is en geef hem terug in UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise NaiveDatetimeError(f"tijdstempel mist tijdzone: {value!r}")
    return value.astimezone(UTC)


def parse_datetime(value: str | datetime | None, *, assume_tz: timezone | ZoneInfo = UTC) -> datetime:
    """Parse ISO-8601 en normaliseer naar UTC.

    Een tijdstempel zonder offset wordt als *assume_tz* geïnterpreteerd. Voor
    externe invoer (API, configuratie) is dat bewust; intern gebruiken we
    :func:`ensure_utc` dat naïeve waarden weigert.
    """
    if value is None:
        raise ValueError("leeg tijdstempel")
    if isinstance(value, datetime):
        dt = value
    else:
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None or dt.utcoffset() is None:
        dt = dt.replace(tzinfo=assume_tz)
    return dt.astimezone(UTC)


def utcnow() -> datetime:
    return datetime.now(UTC)


def floor_to(value: datetime, minutes: int = 15) -> datetime:
    """Rond *value* naar beneden af op een UTC-rooster van *minutes*."""
    dt = ensure_utc(value)
    step = minutes * 60
    epoch = int(dt.timestamp())
    return datetime.fromtimestamp(epoch - (epoch % step), UTC)


def ceil_to(value: datetime, minutes: int = 15) -> datetime:
    floored = floor_to(value, minutes)
    if floored == ensure_utc(value):
        return floored
    return floored + timedelta(minutes=minutes)


def quarter_floor(value: datetime) -> datetime:
    return floor_to(value, 15)


def slot_grid(start: datetime, end: datetime, minutes: int = 15) -> list[datetime]:
    """UTC-aligned starttijdstempels in [start, end)."""
    begin = ceil_to(start, minutes) if floor_to(start, minutes) != ensure_utc(start) else floor_to(start, minutes)
    result: list[datetime] = []
    cursor = begin
    step = timedelta(minutes=minutes)
    while cursor < ensure_utc(end):
        result.append(cursor)
        cursor += step
    return result


def local_day_bounds(day: date, tz: ZoneInfo = DEFAULT_TZ) -> tuple[datetime, datetime]:
    """UTC-grenzen van een lokale kalenderdag."""
    start_local = datetime.combine(day, time.min, tzinfo=tz)
    end_local = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def local_day_quarters(day: date, tz: ZoneInfo = DEFAULT_TZ, minutes: int = 15) -> list[datetime]:
    """Alle UTC-kwartierstarts van een lokale dag (92/96/100 bij DST)."""
    start, end = local_day_bounds(day, tz)
    return slot_grid(start, end, minutes)


def expected_quarters(day: date, tz: ZoneInfo = DEFAULT_TZ) -> int:
    start, end = local_day_bounds(day, tz)
    return int((end - start).total_seconds() // 900)


def to_local(value: datetime, tz: ZoneInfo = DEFAULT_TZ) -> datetime:
    return ensure_utc(value).astimezone(tz)


def local_date(value: datetime, tz: ZoneInfo = DEFAULT_TZ) -> date:
    return to_local(value, tz).date()


def iso_z(value: datetime) -> str:
    return ensure_utc(value).isoformat().replace("+00:00", "Z")


def hour_key(value: datetime, tz: ZoneInfo = DEFAULT_TZ) -> datetime:
    """Lokale klokuur-start als UTC; gebruikt voor uurcontracten.

    Tijdens de herhaal-uur bij wintertijd levert dit twee verschillende
    UTC-uren op die elk hun eigen vier kwartieren hebben. Bij het overslaan
    van een uur in het voorjaar bestaat dat uur niet en wordt het ook niet
    aangemaakt (23 uur op die dag).
    """
    local = to_local(value, tz)
    return local.replace(minute=0, second=0, microsecond=0).astimezone(UTC)


def group_hours(starts: list[datetime], tz: ZoneInfo = DEFAULT_TZ) -> dict[datetime, list[datetime]]:
    grouped: dict[datetime, list[datetime]] = {}
    for start in starts:
        grouped.setdefault(hour_key(start, tz), []).append(start)
    return grouped


def duration_hours(start: datetime, end: datetime) -> float:
    return (ensure_utc(end) - ensure_utc(start)).total_seconds() / 3600.0


def human_nl(value: datetime, tz: ZoneInfo = DEFAULT_TZ) -> str:
    return to_local(value, tz).strftime("%a %d-%m-%Y %H:%M")
