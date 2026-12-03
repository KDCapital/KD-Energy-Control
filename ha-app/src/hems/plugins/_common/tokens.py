"""Tokenopslag voor cloud-plugins.

Eén bestand per koppeling, mode 0600, atomair geschreven. Geen tokens in
``config.json``: dat bestand gaat mee in exports en is via ``/api/config``
zichtbaar. Dit bestand hoort bij ``/data`` en wordt mee geback-upt.
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ...core.timeutil import UTC, ensure_utc

TOKEN_FILE_MODE = 0o600


@dataclass(slots=True)
class TokenBundle:
    """Tokens plus de context waarin ze zijn uitgegeven."""

    access_token: str = ""
    refresh_token: str = ""
    expires_at: datetime | None = None
    client_id: str = ""
    client_secret: str = ""
    account: str = ""
    api_base: str = ""
    updated_at: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def is_expired(self, margin_s: float = 60.0) -> bool:
        if self.expires_at is None:
            return True
        remaining = (ensure_utc(self.expires_at) - datetime.now(UTC)).total_seconds()
        return remaining <= margin_s

    def without_secrets(self) -> dict[str, Any]:
        """Veilige samenvatting voor diagnostiek en de UI."""
        return {
            "account": self.account,
            "client_id": self.client_id,
            "api_base": self.api_base,
            "expires_at": ensure_utc(self.expires_at).isoformat() if self.expires_at else None,
            "has_refresh_token": bool(self.refresh_token),
            "updated_at": ensure_utc(self.updated_at).isoformat() if self.updated_at else None,
        }


class TokenStore:
    """Leest en schrijft één :class:`TokenBundle` met mode 0600."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._mtime: float | None = None
        self._bundle: TokenBundle | None = None

    # -- bestand --------------------------------------------------------------

    @property
    def exists(self) -> bool:
        return self.path.is_file()

    def mtime(self) -> float:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return 0.0

    def load(self, *, force: bool = False) -> TokenBundle | None:
        """Lees het bestand, en alleen opnieuw als het op schijf is gewijzigd.

        Daardoor werkt een nieuwe login via de wizard zonder herstart: de
        adapter ziet de nieuwe mtime en pakt het verse token op.
        """
        changed = self.mtime()
        if not force and self._bundle is not None and self._mtime == changed:
            return self._bundle
        self._mtime = changed
        if not self.path.is_file():
            self._bundle = None
            return None
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._bundle = None
            return None
        if not isinstance(payload, dict):
            self._bundle = None
            return None
        expires_raw = payload.get("access_expires_at")
        updated_raw = payload.get("updated_at")
        self._bundle = TokenBundle(
            access_token=str(payload.get("access_token") or ""),
            refresh_token=str(payload.get("refresh_token") or ""),
            expires_at=_parse_iso(expires_raw),
            client_id=str(payload.get("client_id") or ""),
            client_secret=str(payload.get("client_secret") or ""),
            account=str(payload.get("account") or ""),
            api_base=str(payload.get("api_base") or ""),
            updated_at=_parse_iso(updated_raw),
        )
        return self._bundle

    def save(self, bundle: TokenBundle) -> None:
        bundle.updated_at = datetime.now(UTC)
        payload = {
            "version": 1,
            "account": bundle.account,
            "client_id": bundle.client_id,
            "client_secret": bundle.client_secret or None,
            "api_base": bundle.api_base,
            "access_token": bundle.access_token,
            "access_expires_at": (
                ensure_utc(bundle.expires_at).isoformat() if bundle.expires_at else None
            ),
            "refresh_token": bundle.refresh_token,
            "updated_at": ensure_utc(bundle.updated_at).isoformat(),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, TOKEN_FILE_MODE)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            with contextlib.suppress(OSError):
                os.chmod(temporary, TOKEN_FILE_MODE)
        os.replace(temporary, self.path)
        with contextlib.suppress(OSError):
            os.chmod(self.path, TOKEN_FILE_MODE)
        self._mtime = self.mtime()
        self._bundle = bundle

    def delete(self) -> None:
        self._bundle = None
        self._mtime = None
        try:
            self.path.unlink()
        except FileNotFoundError:
            return


def _parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ensure_utc(parsed)


__all__ = ["TOKEN_FILE_MODE", "TokenBundle", "TokenStore"]
