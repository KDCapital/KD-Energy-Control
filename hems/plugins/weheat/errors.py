"""Fouttypen voor de Weheat-koppeling.

De adapter vertaalt deze naar health en waarschuwingen; er ontsnapt nooit een
exception naar de MPC- of veiligheidslus.
"""

from __future__ import annotations


class WeheatError(Exception):
    """Basis voor alle Weheat-fouten."""


class WeheatAuthError(WeheatError):
    """Inloggen of verversen geweigerd: de gebruiker moet opnieuw inloggen."""


class WeheatRateLimited(WeheatError):
    """Weheat vraagt om langzamer te pollen (HTTP 429)."""

    def __init__(self, message: str = "Weheat vraagt om langzamer te pollen", retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class WeheatUnavailable(WeheatError):
    """Tijdelijke storing bij Weheat (5xx of geen antwoord)."""


__all__ = ["WeheatAuthError", "WeheatError", "WeheatRateLimited", "WeheatUnavailable"]
