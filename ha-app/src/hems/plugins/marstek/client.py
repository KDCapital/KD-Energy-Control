"""Gemeenschappelijke client-interface voor Marstek-transporten."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from .models import MarstekStatus


class MarstekError(RuntimeError):
    """Communicatie- of protocolfout met een Marstek-unit."""


class MarstekClient(Protocol):
    """Wat de adapter van een transport nodig heeft."""

    host: str
    port: int

    @property
    def transport_name(self) -> str: ...

    async def start(self) -> None: ...

    async def close(self) -> None: ...

    async def read_status(self) -> MarstekStatus: ...

    async def set_power(self, power_w: float, duration_s: float) -> None: ...

    async def release(self, *, idle: bool) -> None: ...

    async def read_register_block(self, address: int, count: int) -> list[int]: ...


@dataclass(slots=True)
class DiscoveredMarstek:
    host: str
    port: int = 30000
    device_type: str = ""
    version: str = ""
    mac: str = ""
    ip: str = ""
    name: str = ""
    metadata: dict[str, object] = field(default_factory=dict)
