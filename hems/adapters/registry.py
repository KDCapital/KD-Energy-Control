"""Compatibiliteitslaag voor de oude adapter-registry.

De registratie is verplaatst naar :mod:`hems.plugins.registry`. Deze module
blijft bestaan zodat bestaande imports en tests blijven werken.
"""

from __future__ import annotations

from zoneinfo import ZoneInfo

from ..core.domain import AssetConfig
from ..core.timeutil import DEFAULT_TZ
from ..plugins.registry import (
    build_adapter as _build_adapter,
)
from ..plugins.registry import (
    build_adapters as _build_adapters,
)
from ..plugins.registry import (
    resolve_timezone,
)

__all__ = ["build_adapter", "build_adapters", "resolve_timezone"]


def build_adapters(config: object):  # type: ignore[no-untyped-def]
    return _build_adapters(config)  # type: ignore[arg-type]


def build_adapter(adapter_config: object, assets: list[AssetConfig], tz: ZoneInfo = DEFAULT_TZ):
    return _build_adapter(adapter_config, assets, tz)
