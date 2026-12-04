"""Overzichts- en detailaggregatie voor de Kosten-tab."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..timeutil import UTC, ensure_utc, parse_datetime
from .store import LedgerStore

GROUPS = {"hour", "day", "week", "month", "year"}


def _local(row_start: Any, tz: ZoneInfo) -> datetime:
    return ensure_utc(parse_datetime(str(row_start))).astimezone(tz)


def _bucket_key(moment: datetime, group: str) -> str:
    if group == "hour":
        return moment.strftime("%Y-%m-%dT%H")
    if group == "week":
        year, week, _ = moment.isocalendar()
        return f"{year}-W{week:02d}"
    if group == "month":
        return moment.strftime("%Y-%m")
    if group == "year":
        return moment.strftime("%Y")
    return moment.strftime("%Y-%m-%d")


def _bucket_label(key: str, group: str) -> str:
    if group == "hour":
        return key[-2:] + ":00"
    if group == "week":
        year, week = key.split("-W")
        return f"Week {int(week)}"
    if group == "month":
        year, month = key.split("-")
        return f"{year}-{month}"
    if group == "year":
        return key
    day, month = key[5:10].split("-")
    return f"{day}-{month}"


def build_overview(
    store: LedgerStore,
    start: datetime,
    end: datetime,
    group: str,
    tz: ZoneInfo,
    standing_charges_eur: float,
    names: dict[str, str],
) -> dict[str, Any]:
    if group not in GROUPS:
        raise ValueError(f"Onbekende groepering {group!r}")
    rows = store.energy_intervals(start, end)
    buckets: dict[str, dict[str, float]] = {}
    starts: dict[str, datetime] = {}
    for row in rows:
        moment = _local(row["interval_start"], tz)
        key = _bucket_key(moment, group)
        starts.setdefault(key, moment)
        bucket = buckets.setdefault(
            key,
            {
                "import_kwh": 0.0,
                "export_kwh": 0.0,
                "solar_kwh": 0.0,
                "import_eur": 0.0,
                "export_eur": 0.0,
                "intervals": 0.0,
            },
        )
        bucket["import_kwh"] += float(row["grid_import_kwh"] or 0.0)
        bucket["export_kwh"] += float(row["grid_export_kwh"] or 0.0)
        bucket["solar_kwh"] += float(row["solar_kwh"] or 0.0)
        bucket["import_eur"] += float(row["grid_import_kwh"] or 0.0) * float(
            row["import_price_eur_kwh"] or 0.0
        )
        bucket["export_eur"] += float(row["grid_export_kwh"] or 0.0) * float(
            row["export_price_eur_kwh"] or 0.0
        )
        bucket["intervals"] += 1.0

    total_intervals = sum(item["intervals"] for item in buckets.values()) or 1.0
    series: list[dict[str, Any]] = []
    for key in sorted(buckets):
        item = buckets[key]
        standing = (
            float(standing_charges_eur) * item["intervals"] / total_intervals
            if standing_charges_eur
            else 0.0
        )
        net = item["import_eur"] - item["export_eur"]
        series.append(
            {
                "key": key,
                "label": _bucket_label(key, group),
                "start": starts.get(key, start).isoformat(),
                "import_kwh": round(item["import_kwh"], 4),
                "export_kwh": round(item["export_kwh"], 4),
                "solar_kwh": round(item["solar_kwh"], 4),
                "import_eur": round(item["import_eur"], 4),
                "export_eur": round(item["export_eur"], 4),
                "net_eur": round(net, 4),
                "standing_eur": round(standing, 4),
                "total_eur": round(net + standing, 4),
            }
        )

    summary = store.summary(start, end, standing_charges_eur)
    allocations = store.allocations_between(start, end)
    per_asset: list[dict[str, Any]] = []
    asset_map: dict[str, dict[str, float]] = {}
    solar_used = 0.0
    for allocation in allocations:
        asset_id = str(allocation["asset_id"])
        entry = asset_map.setdefault(asset_id, {"kwh": 0.0, "cost": 0.0, "solar_kwh": 0.0})
        entry["kwh"] += float(allocation["total_kwh"] or 0.0)
        entry["cost"] += float(allocation["cost_eur"] or 0.0)
        entry["solar_kwh"] += float(allocation["solar_kwh"] or 0.0)
        solar_used += float(allocation["solar_kwh"] or 0.0)
    for asset_id, entry in sorted(asset_map.items(), key=lambda item: -item[1]["cost"]):
        per_asset.append(
            {
                "asset_id": asset_id,
                "name": names.get(asset_id, asset_id),
                "kwh": round(entry["kwh"], 3),
                "cost_eur": round(entry["cost"], 3),
            }
        )

    effective_end = min(end, datetime.now(UTC))
    expected = max(0.0, (effective_end - start).total_seconds() / 900.0)
    complete = len(rows) >= expected * 0.9 if expected else True
    nonempty = [item for item in series if item["total_eur"] != 0 or item["import_kwh"] or item["export_kwh"]]
    expensive = max(nonempty, key=lambda item: item["total_eur"], default=None)
    cheapest = min(nonempty, key=lambda item: item["total_eur"], default=None)
    biggest = per_asset[0] if per_asset else None
    return {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "group": group,
        "totals": {
            "total_eur": summary.total_eur,
            "energy_eur": round(summary.grid_import_eur - summary.grid_export_eur, 3),
            "import_eur": summary.grid_import_eur,
            "export_eur": summary.grid_export_eur,
            "standing_eur": summary.standing_charges_eur,
            "import_kwh": summary.grid_import_kwh,
            "export_kwh": summary.grid_export_kwh,
            "solar_kwh": summary.solar_kwh,
            "battery_kwh": summary.battery_kwh,
            "self_consumption_pct": round(solar_used / summary.solar_kwh * 100.0, 1)
            if summary.solar_kwh > 0
            else None,
            "per_asset": per_asset,
        },
        "series": series,
        "insights": {
            "most_expensive": expensive,
            "cheapest": cheapest,
            "biggest_asset": biggest,
        },
        "data_quality": {
            "intervals": len(rows),
            "expected_intervals": round(expected),
            "complete": complete,
        },
    }
