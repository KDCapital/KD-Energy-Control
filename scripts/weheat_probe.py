#!/usr/bin/env python3
"""Interactieve probe voor de Weheat-API (ontwikkelgereedschap, geen productcode).

Vraagt e-mail en wachtwoord met ``getpass``, logt eenmalig in, toont de pompen,
de laatste log en de energietotalen, en test het verversen van het token.
Er wordt niets bewaard: het tokenbestand staat in een tijdelijke map die na
afloop verdwijnt.

Gebruik::

    .venv/bin/python scripts/weheat_probe.py
    .venv/bin/python scripts/weheat_probe.py --dump

Met ``--dump`` worden ontsmette fixtures naar ``tests/fixtures/weheat-live/``
geschreven (UUID's, serienummers en namen vervangen), zodat de plugin ermee
getest kan worden zonder accountgegevens.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hems.plugins._common.tokens import TokenStore  # noqa: E402
from hems.plugins.weheat.auth import TokenManager  # noqa: E402
from hems.plugins.weheat.client import WeheatClient  # noqa: E402
from hems.plugins.weheat.errors import WeheatError  # noqa: E402

FAKE_UUID = "00000000-0000-4000-8000-000000000001"
FAKE_SERIAL = "SN-0000-0000"
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def sanitize(value: Any, *, key: str = "") -> Any:
    """Vervang herleidbare waarden door vaste voorbeelden."""
    if isinstance(value, dict):
        return {item: sanitize(content, key=item) for item, content in value.items()}
    if isinstance(value, list):
        return [sanitize(item, key=key) for item in value]
    if isinstance(value, str):
        if key in {"id", "heatPumpId", "controlBoardId"} and UUID_RE.fullmatch(value):
            return FAKE_UUID
        if key == "serialNumber":
            return FAKE_SERIAL
        if key == "name":
            return "Warmtepomp"
        return UUID_RE.sub(FAKE_UUID, value)
    return value


async def run(args: argparse.Namespace, email: str, password: str) -> int:
    with tempfile.TemporaryDirectory(prefix="weheat-probe-") as directory:
        store = TokenStore(Path(directory) / "tokens.json")
        tokens = TokenManager(
            store,
            client_id=args.client_id,
            api_base=args.api_base,
            token_url=args.auth_url,
        )
        client = WeheatClient(args.api_base, tokens)
        try:
            await tokens.login(email, password)
            print("Inloggen gelukt; tokens staan alleen tijdelijk in het geheugen.")
            pumps = await client.list_pumps()
            if not pumps:
                print("Geen actieve warmtepomp gevonden in dit account.")
                return 1
            print(f"\n{len(pumps)} warmtepomp(en):")
            for pump in pumps:
                print(f"  - {pump.display_name} | {pump.model} | {pump.serial} | firmware {pump.firmware or '?'} | DHW {pump.has_dhw}")

            pump = pumps[0]
            log = await client.latest_log(pump.id)
            totals = await client.energy_totals(pump.id)
            print(f"\nLaatste log ({log.state_label}, {log.timestamp}):")
            for label, value in (
                ("vermogen in (W)", log.power_in_w),
                ("vermogen uit (W)", log.power_out_w),
                ("COP", round(log.cop, 2) if log.cop is not None else None),
                ("water in/uit (°C)", f"{log.water_in_c} / {log.water_out_c}"),
                ("buiten (°C)", log.air_in_c),
                ("kamer / setpoint (°C)", f"{log.room_c} / {log.room_target_c}"),
                ("tapwater boven/onder (°C)", f"{log.dhw_top_c} / {log.dhw_bottom_c}"),
                ("flow CV (m³/h)", round(log.ch_flow_m3h, 2) if log.ch_flow_m3h is not None else None),
            ):
                if value is not None:
                    print(f"  {label}: {value}")

            print("\nEnergietotalen (kWh, levenslang):")
            print(f"  elektrisch: {totals.electric_kwh}")
            print(f"  warmte: {totals.heat_kwh}")
            print(f"  seizoens-COP: {totals.seasonal_cop}")

            print("\nToken verversen testen…")
            before = store.load()
            assert before is not None
            await tokens.access_token(force=True)
            after = store.load()
            assert after is not None
            print("Verversen gelukt." if after.access_token else "Verversen gaf geen token terug.")

            if args.dump:
                target = Path(args.dump_dir)
                await asyncio.to_thread(_write_fixtures, target, pumps, log, totals)
                print(f"Ontsmette fixtures geschreven naar {target}.")
            return 0
        except WeheatError as exc:
            print(f"Weheat-fout: {exc}")
            return 1


def _write_fixtures(target: Path, pumps: list[Any], log: Any, totals: Any) -> None:
    target.mkdir(parents=True, exist_ok=True)
    (target / "pumps.json").write_text(
        json.dumps(sanitize({"data": [pump.as_dict() for pump in pumps]}), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (target / "log_latest.json").write_text(
        json.dumps(sanitize(log.raw), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (target / "energy_total.json").write_text(
        json.dumps(
            {
                "totalEInHeating": totals.electric_by_mode.get("heating"),
                "totalEInDhw": totals.electric_by_mode.get("dhw"),
                "totalEInStandby": totals.electric_by_mode.get("standby"),
                "totalEInCooling": totals.electric_by_mode.get("cooling"),
                "totalEOutHeating": totals.heat_out_by_mode.get("heating"),
                "totalEOutDhw": totals.heat_out_by_mode.get("dhw"),
                "totalEOutCooling": totals.heat_out_by_mode.get("cooling"),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Probeer de Weheat-API met een account (niets wordt bewaard).")
    parser.add_argument("--api-base", default="https://api.weheat.nl")
    parser.add_argument("--auth-url", default="https://auth.weheat.nl/auth/realms/Weheat/protocol/openid-connect/token")
    parser.add_argument("--client-id", default="WeheatCommunityAPI")
    parser.add_argument("--dump", action="store_true", help="schrijf ontsmette fixtures")
    parser.add_argument("--dump-dir", default=str(ROOT / "tests" / "fixtures" / "weheat-live"))
    args = parser.parse_args()
    email = input("Weheat e-mailadres: ").strip()
    password = getpass.getpass("Weheat wachtwoord (wordt niet opgeslagen): ")
    if not email or not password:
        print("E-mailadres en wachtwoord zijn verplicht.")
        return 2
    return asyncio.run(run(args, email, password))


if __name__ == "__main__":
    raise SystemExit(main())
