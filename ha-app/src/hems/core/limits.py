"""Effectieve net- en omvormerlimieten.

Er zijn drie verschillende beperkingen:

* de aansluiting van de netbeheerder (``config.grid``);
* de netingang van iedere omvormer (Deye-adapteropties);
* de loaduitgang van iedere omvormer.

Deze module bepaalt de effectieve limiet als het minimum van de relevante
lagen. De veiligheidsregelaar gebruikt de per-fase waarde; de planner gebruikt
de totale waarde als bovengrens.
"""

from __future__ import annotations

from typing import Any


def _option(adapter: Any, key: str, fallback: str | None = None, default: float = 0.0) -> float:
    options = getattr(adapter, "options", {}) or {}
    value = options.get(key)
    if value is None and fallback is not None:
        value = options.get(fallback)
    try:
        return float(value if value is not None else default)
    except (TypeError, ValueError):
        return default


def inverter_grid_limit_a(config: Any) -> float | None:
    """Som van de per-fase netingangslimieten van actieve Deye-omvormers."""
    limits: list[float] = []
    for adapter in getattr(config, "adapters", []):
        if getattr(adapter, "type", "") != "deye" or not getattr(adapter, "enabled", False):
            continue
        fuse = _option(adapter, "inverter_grid_fuse_a", "grid_fuse_a", 16.0)
        limit = _option(adapter, "inverter_grid_limit_a", "grid_limit_a", fuse)
        limits.append(max(0.1, min(fuse, limit)))
    return sum(limits) if limits else None


def inverter_load_limit_a(config: Any) -> float | None:
    """Som van de per-fase loaduitgangslimieten van actieve Deye-omvormers."""
    limits: list[float] = []
    for adapter in getattr(config, "adapters", []):
        if getattr(adapter, "type", "") != "deye" or not getattr(adapter, "enabled", False):
            continue
        fuse = _option(adapter, "inverter_load_fuse_a", "load_fuse_a", 16.0)
        limit = _option(adapter, "inverter_load_limit_a", "load_limit_a", fuse)
        limits.append(max(0.1, min(fuse, limit)))
    return sum(limits) if limits else None


def effective_grid_limit_a(config: Any) -> float:
    """Per-fase netlimiet: minimum van aansluiting en omvormer(s)."""
    provider = max(1.0, float(config.grid.fuse_a) - float(config.safety.fuse_margin_a))
    inverter = inverter_grid_limit_a(config)
    return min(provider, inverter) if inverter is not None else provider


def effective_grid_limit_w(config: Any) -> float:
    return effective_grid_limit_a(config) * max(1, int(config.grid.phases)) * max(1.0, float(config.grid.voltage_v))


def inverter_grid_limit_w(config: Any) -> float | None:
    """Totale netingangslimiet van alle actieve Deye-omvormers."""
    limit_a = inverter_grid_limit_a(config)
    if limit_a is None:
        return None
    return limit_a * max(1, int(config.grid.phases)) * max(1.0, float(config.grid.voltage_v))
