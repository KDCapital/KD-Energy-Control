"""Herkomst-toerekening per apparaat.

De som van alle toegerekende kilowatturen sluit aan op het gemeten
kwartierverbruik. Zon en batterij worden eerst aan actieve lasten toegewezen;
het restant komt van het net. De keuze tussen proportioneel en prioriteit is
expliciet en wordt per interval in het detail bewaard, zodat rapportages later
reproduceerbaar zijn.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ..domain import AllocationRule, LedgerInterval
from ..timeutil import ensure_utc


@dataclass(slots=True)
class IntervalFlows:
    start: datetime
    end: datetime
    grid_import_kwh: float
    grid_export_kwh: float
    solar_kwh: float
    battery_charge_kwh: float
    battery_discharge_kwh: float
    loads: dict[str, float] = field(default_factory=dict)
    import_price_eur_kwh: float = 0.0
    export_price_eur_kwh: float = 0.0
    detail: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.start = ensure_utc(self.start)  # type: ignore[arg-type]
        self.end = ensure_utc(self.end)  # type: ignore[arg-type]


def _as_float(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, number)


def allocate(
    flows: IntervalFlows,
    rule: AllocationRule = AllocationRule.PROPORTIONAL,
    pv_cost_eur_kwh: float = 0.0,
    battery_cost_eur_kwh: float = 0.0,
    priorities: dict[str, int] | None = None,
) -> tuple[dict[str, float], list[LedgerInterval]]:
    """Verdeel net-, zon- en batterij-energie over de actieve lasten.

    Retourneert (intervalsamenvatting, toerekeningen). De toerekeningen bevatten
    uitsluitend verbruik; batterijladen en export staan in de intervalsamenvatting.
    """
    priorities = priorities or {}
    loads = {asset_id: _as_float(kwh) for asset_id, kwh in flows.loads.items() if _as_float(kwh) > 1e-9}
    total_load = sum(loads.values())
    if total_load <= 1e-9:
        return (
            {
                "grid_import_kwh": flows.grid_import_kwh,
                "grid_export_kwh": flows.grid_export_kwh,
                "solar_kwh": flows.solar_kwh,
                "battery_charge_kwh": flows.battery_charge_kwh,
                "battery_discharge_kwh": flows.battery_discharge_kwh,
                "baseload_kwh": 0.0,
                "total_load_kwh": 0.0,
                "reconciliation_kwh": flows.grid_import_kwh - flows.grid_export_kwh,
            },
            [],
        )

    ordered = sorted(loads, key=lambda asset_id: (priorities.get(asset_id, 50), asset_id))
    solar_available = max(0.0, flows.solar_kwh)
    battery_available = max(0.0, flows.battery_discharge_kwh)

    solar_alloc = dict.fromkeys(loads, 0.0)
    battery_alloc = dict.fromkeys(loads, 0.0)
    grid_alloc = dict.fromkeys(loads, 0.0)

    if rule == AllocationRule.PRIORITY:
        remaining = solar_available
        for asset_id in ordered:
            take = min(remaining, loads[asset_id])
            solar_alloc[asset_id] = take
            remaining -= take
        remaining_battery = battery_available
        for asset_id in ordered:
            free = loads[asset_id] - solar_alloc[asset_id]
            take = min(remaining_battery, free)
            battery_alloc[asset_id] = take
            remaining_battery -= take
    else:
        solar_ratio = min(1.0, solar_available / total_load) if total_load else 0.0
        for asset_id, kwh in loads.items():
            solar_alloc[asset_id] = kwh * solar_ratio
        remaining_load = {asset_id: loads[asset_id] - solar_alloc[asset_id] for asset_id in loads}
        battery_ratio = min(1.0, battery_available / sum(remaining_load.values())) if remaining_load else 0.0
        for asset_id, kwh in remaining_load.items():
            battery_alloc[asset_id] = kwh * battery_ratio

    for asset_id, kwh in loads.items():
        grid_alloc[asset_id] = max(0.0, kwh - solar_alloc[asset_id] - battery_alloc[asset_id])

    # Het gemeten netverbruik dat naar de accu ging, is geen last maar een
    # systeempost. Het verschil tussen de som van de lasten en de meter wordt
    # als reconciliatie in het interval bewaard; de som van alle toegerekende
    # kWh blijft gelijk aan het gemeten verbruik.
    grid_to_battery = max(0.0, flows.battery_charge_kwh - max(0.0, flows.solar_kwh - total_load))
    allocated_grid = sum(grid_alloc.values())
    expected_grid = max(0.0, flows.grid_import_kwh - grid_to_battery)
    reconciliation = expected_grid - allocated_grid

    allocations: list[LedgerInterval] = []
    for asset_id in ordered:
        solar_kwh = round(solar_alloc[asset_id], 6)
        battery_kwh = round(battery_alloc[asset_id], 6)
        grid_kwh = round(grid_alloc[asset_id], 6)
        total_kwh = round(solar_kwh + battery_kwh + grid_kwh, 6)
        cost = (
            grid_kwh * flows.import_price_eur_kwh
            + solar_kwh * pv_cost_eur_kwh
            + battery_kwh * battery_cost_eur_kwh
        )
        allocations.append(
            LedgerInterval(
                interval_start=flows.start,  # type: ignore[arg-type]
                interval_end=flows.end,  # type: ignore[arg-type]
                asset_id=asset_id,
                grid_kwh=grid_kwh,
                solar_kwh=solar_kwh,
                battery_kwh=battery_kwh,
                total_kwh=total_kwh,
                import_price_eur_kwh=flows.import_price_eur_kwh,
                export_price_eur_kwh=flows.export_price_eur_kwh,
                cost_eur=round(cost, 6),
                detail={
                    "rule": rule.value,
                    "solar_available_kwh": round(solar_available, 6),
                    "battery_available_kwh": round(battery_available, 6),
                    "grid_allocated_kwh": round(sum(grid_alloc.values()), 6),
                    "grid_to_battery_kwh": round(grid_to_battery, 6),
                },
            )
        )

    summary = {
        "grid_import_kwh": round(flows.grid_import_kwh, 6),
        "grid_export_kwh": round(flows.grid_export_kwh, 6),
        "solar_kwh": round(flows.solar_kwh, 6),
        "battery_charge_kwh": round(flows.battery_charge_kwh, 6),
        "battery_discharge_kwh": round(flows.battery_discharge_kwh, 6),
        "baseload_kwh": round(flows.loads.get("baseload", 0.0), 6),
        "total_load_kwh": round(total_load, 6),
        "grid_to_battery_kwh": round(grid_to_battery, 6),
        "reconciliation_kwh": round(reconciliation, 6),
    }
    return summary, allocations
