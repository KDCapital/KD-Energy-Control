"""Merkloze warmtepomp-hulpfuncties.

Bewust zonder I/O en zonder merkkennis: elke plugin levert zijn eigen velden aan
en gebruikt deze functies voor de dingen die bij iedere warmtepomp hetzelfde
zijn. Zo blijft het warmtepomppaneel één component voor alle merken.
"""

from __future__ import annotations

from datetime import datetime

from ...core.timeutil import UTC, ensure_utc

# Statuscodes zoals Weheat (en de meeste fabrikanten) ze in hun log gebruiken.
STANDARD_STATES: dict[int, str] = {
    1: "offline",
    40: "standby",
    70: "verwarmen",
    130: "watercontrole",
    150: "tapwater",
    160: "legionella",
    170: "zelftest",
    180: "handmatig",
    1010: "bijwerken",
}

# 130-137 is de koelcyclus; 84, 90, 100, 110, 120 en 200-239 zijn ontdooistaten.
COOLING_STATES = frozenset(range(130, 138))
DEFROST_STATES = frozenset({84, 90, 100, 110, 120, *range(200, 240)})
ACTIVE_STATES = frozenset({70, 150, 160, *COOLING_STATES, *DEFROST_STATES})


def state_label(code: int | None, custom: dict[int, str] | None = None) -> str:
    """Nederlands label voor een statuscode; onbekend blijft zichtbaar."""
    if code is None:
        return "onbekend"
    if custom and code in custom:
        return custom[code]
    if code in STANDARD_STATES:
        return STANDARD_STATES[code]
    if code in DEFROST_STATES:
        return "ontdooien"
    if code in COOLING_STATES:
        return "koelen"
    return f"onbekend ({code})"


def is_active(code: int | None) -> bool:
    return code is not None and code in ACTIVE_STATES


def cop_from_power(power_in_w: float | None, power_out_w: float | None, state: int | None) -> float | None:
    """COP uit één meting, met tekencorrectie voor koelen.

    Koelen onttrekt warmte aan het water; daar is een negatieve uitvoer het doel,
    dus het teken wordt omgedraaid. Ontdooien kost warmte en blijft negatief.
    """
    if power_in_w is None or power_out_w is None:
        return None
    if power_in_w <= 0:
        return 0.0
    factor = -1.0 if state is not None and state in COOLING_STATES else 1.0
    return factor * power_out_w / power_in_w


def pwm_to_flow_m3h(pwm: float | None, max_flow_m3h: float = 2.1) -> float | None:
    """Zet een PWM-waarde (0-255) om naar m³/h.

    Waarden onder 1 en boven 75 zijn geen geldige sturing (255 = uit), 2-5 is
    stand-by en 5-75 loopt lineair naar het maximum.
    """
    if pwm is None:
        return None
    if pwm < 1 or pwm > 75:
        return None
    if pwm <= 5:
        return 0.0
    return ((pwm - 5.0) / 70.0) * max_flow_m3h


def measurement_age_s(measured_at: datetime | None, now: datetime | None = None) -> float | None:
    """Leeftijd van een meting in seconden; negatief mag, dat is klokdrift."""
    if measured_at is None:
        return None
    moment = ensure_utc(now or datetime.now(UTC))
    return (moment - ensure_utc(measured_at)).total_seconds()


def mask_email(value: str) -> str:
    """Toon een accountlabel zonder het volledige adres in de UI te zetten."""
    text = (value or "").strip()
    if "@" not in text:
        return text
    local, domain = text.split("@", 1)
    visible = local[:2] if len(local) > 2 else local[:1]
    return f"{visible}***@{domain}"


__all__ = [
    "ACTIVE_STATES",
    "COOLING_STATES",
    "DEFROST_STATES",
    "STANDARD_STATES",
    "cop_from_power",
    "is_active",
    "mask_email",
    "measurement_age_s",
    "pwm_to_flow_m3h",
    "state_label",
]
