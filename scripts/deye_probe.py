#!/usr/bin/env python3
"""Handmatige Deye-probe voor hardwarevalidatie (Phase 0).

Standaard is dit **read-only**: identiteit, profiel, registers en waarden
uitlezen. Schrijfacties (hold/charge/discharge/watchdog) vereisen
``--confirm`` en gebruiken dezelfde controller als de plugin.

Voorbeelden:

    .venv/bin/python scripts/deye_probe.py --host 192.168.1.50 --dump
    .venv/bin/python scripts/deye_probe.py --host 192.168.1.50 --confirm --hold
    .venv/bin/python scripts/deye_probe.py --host 192.168.1.50 --transport solarman_v5 \
        --logger-serial 1234567890 --confirm --charge-w 300
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
from dataclasses import replace
from typing import Any

from hems.plugins.deye.control import DeyeRemoteController
from hems.plugins.deye.identity import read_identity_auto
from hems.plugins.deye.profiles import (
    build_read_blocks,
    decode_points,
    filtered_points,
    high_addresses,
    profile_for_device_type,
)
from hems.plugins.deye.transports import (
    ByteSwapTransport,
    DeyeTransport,
    DeyeTransportError,
    ModbusTcpTransport,
    SolarmanV5Transport,
)


def _transport(args: argparse.Namespace) -> DeyeTransport:
    if args.transport == "solarman_v5":
        return SolarmanV5Transport(
            args.host,
            args.logger_serial,
            port=args.port or 8899,
            unit_id=args.unit_id,
            timeout_s=args.timeout,
        )
    return ModbusTcpTransport(
        args.host,
        port=args.port or 502,
        unit_id=args.unit_id,
        timeout_s=args.timeout,
    )


async def _read_state(
    transport: DeyeTransport,
    points: list[Any],
    include_high: bool,
) -> dict[str, float]:
    blocks = build_read_blocks(points, include_high=include_high)
    raw: dict[int, int] = {}
    for block in blocks:
        values = await transport.read_holding(block.start, block.count)
        for offset, value in enumerate(values):
            raw[block.start + offset] = int(value)
    if not include_high:
        for address in high_addresses(points):
            with contextlib.suppress(Exception):
                value = await transport.read_holding(address, 1)
                raw[address] = int(value[0])
    for address in (228, 552):
        with contextlib.suppress(Exception):
            value = await transport.read_holding(address, 1)
            raw[address] = int(value[0])
    values = decode_points(points, raw)
    for address, key in ((228, "allow_remote"), (552, "grid_relay")):
        if address in raw:
            values[key] = float(raw[address])
    return values


def _print(title: str, payload: Any) -> None:
    print(f"\n=== {title} ===")
    print(json.dumps(payload, indent=2, default=str))


async def _run_cycle(
    controller: DeyeRemoteController,
    transport: DeyeTransport,
    points: list[Any],
    include_high: bool,
    values_box: dict[str, float],
    args: argparse.Namespace,
) -> int:
    target = abs(float(args.test_power_w))
    print(f"\nCyclustest: hold, laden {target:.0f} W, hold, ontladen {target:.0f} W.")

    await controller.set_power(0, reason="cycle hold")
    await asyncio.sleep(5)
    charge = await controller.set_power(target, reason="cycle charge")
    await asyncio.sleep(args.cycle_duration)
    charge_values = await _read_state(transport, points, include_high)
    values_box.clear()
    values_box.update(charge_values)
    charge_w = float(charge_values.get("battery_power") or 0.0)

    await controller.set_power(0, reason="cycle hold")
    await asyncio.sleep(5)
    discharge = await controller.set_power(-target, reason="cycle discharge")
    await asyncio.sleep(args.cycle_duration)
    discharge_values = await _read_state(transport, points, include_high)
    values_box.clear()
    values_box.update(discharge_values)
    discharge_w = float(discharge_values.get("battery_power") or 0.0)

    await controller.set_power(0, reason="cycle hold")
    result = {
        "charge": {
            "target_w": target,
            "applied_w": charge.applied_w,
            "measured_w": charge_w,
            "ok": charge.ok and charge_w > 50.0,
        },
        "discharge": {
            "target_w": -target,
            "applied_w": discharge.applied_w,
            "measured_w": discharge_w,
            "ok": discharge.ok and discharge_w < -50.0,
        },
        "soc_pct": discharge_values.get("battery_soc"),
        "grid_power_w": discharge_values.get("grid_power"),
    }
    _print("cycle-resultaat", result)
    return 0 if result["charge"]["ok"] and result["discharge"]["ok"] else 1


async def _run(args: argparse.Namespace) -> int:
    transport = _transport(args)
    await transport.start()
    try:
        identity = await read_identity_auto(transport)
        if identity.byte_swap:
            transport = ByteSwapTransport(transport)
        _print("identiteit", identity.as_dict())
        profile = profile_for_device_type(identity.device_type)
        if profile is None:
            print(f"Device type 0x{identity.device_type:04X} wordt niet ondersteund.")
            return 2
        points = filtered_points(profile, identity)
        values = await _read_state(transport, points, profile.high_words_required)
        _print("profiel", {"id": profile.id, "name": profile.name, "verified": profile.verified})
        _print(
            "waarden",
            {
                key: round(value, 2)
                for key, value in values.items()
                if key in {
                    "rated_power_w",
                    "pv1_power",
                    "pv2_power",
                    "pv3_power",
                    "pv4_power",
                    "grid_power",
                    "battery_soc",
                    "battery_power",
                    "battery_voltage",
                    "battery_current",
                    "battery_temperature",
                    "inverter_temperature",
                    "allow_remote",
                    "grid_relay",
                }
            },
        )
        control = {}
        for address in range(1100, 1111):
            with contextlib.suppress(Exception):
                raw = await transport.read_holding(address, 1)
                control[address] = raw[0]
        _print("remote-registers 1100-1110", control)

        write_requested = any(
            (
                args.hold,
                args.charge_w is not None,
                args.discharge_w is not None,
                args.watchdog,
                args.cycle,
                args.set_allow_remote,
            )
        )
        if not write_requested:
            print("\nRead-only dump klaar.")
            return 0
        if not args.confirm:
            print("\nSchrijftests vereisen --confirm.")
            return 2

        if args.set_allow_remote:
            try:
                current = await transport.read_holding(228, 1)
            except Exception as exc:
                print(f"\nAllow_Remote lezen mislukt: {exc}; schrijf 228 niet blind.")
                return 2
            old = int(current[0])
            enabled = ((old >> 14) & 0x3) == 0x3
            if enabled:
                print(f"\nAllow_Remote staat al aan (228={old}).")
            else:
                new = (old & 0x3FFF) | 0xC000
                await transport.write_register(228, new)
                readback = (await transport.read_holding(228, 1))[0]
                print(f"\nAllow_Remote: 228 {old} -> {readback} (nieuw={new}).")
                if ((int(readback) >> 14) & 0x3) != 0x3:
                    print("Allow_Remote readback is niet 11; test afgebroken.")
                    return 2
            identity = replace(identity, allow_remote=True)
            if not any((args.hold, args.charge_w is not None, args.discharge_w is not None, args.watchdog, args.cycle)):
                print("Allow_Remote ingesteld; klaar.")
                return 0

        if args.force:
            if identity.allow_remote is not True:
                print(
                    "\nLET OP: --force negeert Allow_Remote (228). "
                    "Alleen gebruiken als Remote Mode eerder werkte."
                )
            identity = replace(identity, allow_remote=True)

        if not identity.control_ready:
            print(f"\nRemote Mode niet gereed: {identity.as_dict()}")
            print("Zet Allow_Remote aan of gebruik --force na een eerdere geslaagde Remote-Mode-test.")
            return 2
        soc = values.get("battery_soc")
        if soc is None or not (15.0 <= float(soc) <= 85.0):
            print(f"\nBatterij-SOC {soc} buiten 15-85%; test geweigerd.")
            return 2

        options = {
            "battery_capacity_kwh": args.capacity,
            "battery_max_charge_w": args.max_power_w,
            "battery_max_discharge_w": args.max_power_w,
            "battery_min_soc_pct": args.min_soc,
            "battery_max_soc_pct": args.max_soc,
            "battery_reserve_soc_pct": args.min_soc,
        }
        values_box = dict(values)
        controller = DeyeRemoteController(
            transport=transport,
            lock=asyncio.Lock(),
            identity=identity,
            profile=profile,
            options=options,
            values=lambda: values_box,
            control_enabled=True,
        )
        if args.watchdog:
            controller.watchdog_s = args.watchdog_s
            controller.heartbeat_s = max(5, args.watchdog_s // 4)
        await controller.start()
        try:
            if args.cycle:
                return await _run_cycle(
                    controller,
                    transport,
                    points,
                    profile.high_words_required,
                    values_box,
                    args,
                )

            if args.watchdog:
                await controller.set_power(0, reason="probe watchdog")
                print(f"\nWatchdog-test: {args.watchdog_s}s, daarna zonder heartbeat wachten…")
                await controller.stop(release=False)
                await asyncio.sleep(args.watchdog_s + 10)
                raw = await transport.read_holding(1100, 1)
                _print("watchdog-resultaat", {"register_1100": raw[0], "verwacht": 0})
                return 0 if raw[0] == 0 else 1

            target = 0.0
            if args.charge_w is not None:
                target = float(args.charge_w)
            elif args.discharge_w is not None:
                target = -float(args.discharge_w)
            outcome = await controller.set_power(target, reason="probe")
            _print("commando", outcome.__dict__)
            await asyncio.sleep(args.duration)
            values_box = await _read_state(transport, points, profile.high_words_required)
            _print(
                "meting",
                {
                    "battery_power_w": values_box.get("battery_power"),
                    "grid_power_w": values_box.get("grid_power"),
                    "battery_soc": values_box.get("battery_soc"),
                },
            )
            return 0 if outcome.ok else 1
        finally:
            with contextlib.suppress(Exception):
                await controller.release()
    except DeyeTransportError as exc:
        print(f"Transportfout: {exc}")
        return 2
    finally:
        await transport.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Deye Modbus/Remote-Mode-probe")
    parser.add_argument("--host", required=True)
    parser.add_argument("--transport", choices=("modbus_tcp", "solarman_v5"), default="modbus_tcp")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--unit-id", type=int, default=1)
    parser.add_argument("--logger-serial", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--dump", action="store_true", help="alleen lezen (standaard)")
    parser.add_argument("--confirm", action="store_true", help="schrijftests toestaan")
    parser.add_argument("--hold", action="store_true")
    parser.add_argument("--charge-w", type=float)
    parser.add_argument("--discharge-w", type=float)
    parser.add_argument("--watchdog", action="store_true")
    parser.add_argument("--watchdog-s", type=int, default=20)
    parser.add_argument("--cycle", action="store_true", help="laad- en ontlaadtest na elkaar")
    parser.add_argument("--test-power-w", type=float, default=300.0)
    parser.add_argument("--cycle-duration", type=float, default=20.0)
    parser.add_argument(
        "--set-allow-remote",
        action="store_true",
        help="zet register 228 bits 14-15 op 11 (persistent) en lees terug",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="negeer Allow_Remote (228) voor deze test; alleen na een eerdere geslaagde Remote-Mode-test",
    )
    parser.add_argument("--duration", type=float, default=15.0)
    parser.add_argument("--capacity", type=float, default=10.0)
    parser.add_argument("--max-power-w", type=float, default=5000.0)
    parser.add_argument("--min-soc", type=float, default=10.0)
    parser.add_argument("--max-soc", type=float, default=100.0)
    return asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
