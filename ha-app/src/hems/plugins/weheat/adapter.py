"""Weheat-adapter: pollt de cloud en levert één canonieke warmtepomp-state.

De runtime leest ongeveer één keer per seconde. ``read()`` doet daarom nooit
netwerk-I/O: een achtergrondtaak haalt elke ``poll_interval_s`` de laatste log
op en de adapter geeft de laatst bekende momentopname terug. Zo kan een trage
cloud nooit de veiligheidslus van de P1-meter ophouden.

De adapter schrijft niets. ``apply()`` blijft de veilige afwijzing van de
basisklasse; de API is alleen-lezen en dat is hier geen tijdelijke beperking.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ...adapters.base import Adapter, AdapterSnapshot
from ...core.domain import AssetKind, DeviceHealth
from ...core.timeutil import DEFAULT_TZ, UTC, ensure_utc
from .._common.heatpump import mask_email, measurement_age_s
from .._common.tokens import TokenStore
from .auth import DEFAULT_API_BASE, DEFAULT_TOKEN_URL, TokenManager
from .client import WeheatClient
from .errors import WeheatAuthError, WeheatRateLimited, WeheatUnavailable
from .models import EnergyTotals, HeatPumpSummary, LatestLog, build_extra

MIN_POLL_INTERVAL_S = 60.0
MIN_ENERGY_INTERVAL_S = 300.0
DEFAULT_POLL_INTERVAL_S = 120.0
DEFAULT_ENERGY_INTERVAL_S = 1800.0


class WeheatAdapter(Adapter):
    """Alleen-lezen adapter voor één Weheat-warmtepomp via de cloud-API."""

    type = "weheat"

    def __init__(
        self,
        adapter_config: Any,
        assets: list[Any],
        tz: ZoneInfo = DEFAULT_TZ,
        *,
        transport: Any = None,
    ) -> None:
        super().__init__(adapter_config.id, adapter_config, assets, tz)
        opts = self.options
        self.pump_id = str(opts.get("heat_pump_id") or "").strip()
        self.serial = str(opts.get("serial") or "").strip()
        self.model = str(opts.get("model") or "").strip()
        self.account = str(opts.get("account") or "").strip()
        self.api_base = str(opts.get("api_base") or DEFAULT_API_BASE).strip().rstrip("/")
        self.client_id = str(opts.get("client_id") or "").strip()
        self.client_secret = str(opts.get("client_secret") or "").strip()
        self.token_url = str(opts.get("token_url") or opts.get("auth_url") or DEFAULT_TOKEN_URL).strip()
        self.poll_interval_s = max(
            MIN_POLL_INTERVAL_S, self._option_float(opts, "poll_interval_s", DEFAULT_POLL_INTERVAL_S)
        )
        self.energy_interval_s = max(
            MIN_ENERGY_INTERVAL_S, self._option_float(opts, "energy_interval_s", DEFAULT_ENERGY_INTERVAL_S)
        )
        data_dir = Path(str(opts.get("data_dir") or "data"))
        token_file = opts.get("token_file") or (data_dir / f"weheat-{self.adapter_id}.json")
        self.token_store = TokenStore(Path(str(token_file)))
        self.tokens = TokenManager(
            self.token_store,
            client_id=self.client_id,
            client_secret=self.client_secret,
            api_base=self.api_base,
            token_url=self.token_url,
            transport=transport,
        )
        self.client = WeheatClient(self.api_base, self.tokens, transport=transport)

        self._log: LatestLog | None = None
        self._summary: HeatPumpSummary | None = None
        self._energy: EnergyTotals | None = None
        self._energy_at = 0.0
        self._last_ok: datetime | None = None
        self._last_error = ""
        self._consecutive_errors = 0
        self._last_state_code: int | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

        asset = self.first_asset_of_kind(AssetKind.HEAT_PUMP)
        self.asset_config = asset
        self.stale_after_s = max(3.0 * self.poll_interval_s, 360.0)

    # -- levenscyclus ---------------------------------------------------------

    async def start(self) -> None:
        if not self.client_id:
            self._set_health(DeviceHealth.OFFLINE, "Weheat: client ID ontbreekt; doorloop de setupwizard")
            self._warning("Weheat: client ID ontbreekt")
            return
        if not self.pump_id:
            self._set_health(DeviceHealth.OFFLINE, "Weheat: nog geen warmtepomp gekozen")
            self._warning("Weheat: nog geen warmtepomp gekozen")
            return
        if not self.token_store.exists:
            self._set_health(DeviceHealth.OFFLINE, "Weheat: nog niet ingelogd; doorloop de setupwizard")
            self._warning("Weheat: nog niet ingelogd")
            return
        if self._task is not None and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._poll_loop(), name=f"weheat-{self.adapter_id}")
        self._set_health(DeviceHealth.UNKNOWN, "Weheat: wacht op eerste meting")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        self._set_health(DeviceHealth.OFFLINE, "Weheat: gestopt")

    # -- pollen ---------------------------------------------------------------

    async def _poll_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while not self._stop.is_set():
            started = loop.time()
            try:
                await self._refresh_once()
                wait = max(5.0, self.poll_interval_s - (loop.time() - started))
            except WeheatRateLimited as exc:
                self._last_error = str(exc)
                self._set_health(DeviceHealth.DEGRADED, str(exc))
                wait = max(60.0, exc.retry_after_s or 60.0)
            except WeheatAuthError as exc:
                self._last_error = str(exc)
                self._set_health(
                    DeviceHealth.OFFLINE,
                    "Weheat: opnieuw inloggen vereist (Instellingen → Apparaten → Bewerken)",
                )
                self._warning("Weheat: token geweigerd; log opnieuw in via de wizard")
                wait = 300.0
            except WeheatUnavailable as exc:
                self._last_error = str(exc)
                self._consecutive_errors += 1
                self._set_health(DeviceHealth.DEGRADED, str(exc))
                wait = min(3600.0, 300.0 * (2 ** min(4, self._consecutive_errors - 1)))
                if self._consecutive_errors == 1:
                    self._warning(f"Weheat: {exc}")
            except Exception as exc:  # een kapotte plugin mag de runtime niet raken
                self._last_error = str(exc)
                self._consecutive_errors += 1
                self._set_health(DeviceHealth.DEGRADED, f"Weheat: {exc}")
                wait = min(900.0, 60.0 * (2 ** min(4, self._consecutive_errors - 1)))
                self.log.exception("Weheat-poll mislukt")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=wait)

    async def _refresh_once(self) -> None:
        log = await self.client.latest_log(self.pump_id)
        if self._summary is None:
            self._summary = await self._find_summary()
        if self._energy is None or (asyncio.get_running_loop().time() - self._energy_at) >= self.energy_interval_s:
            self._energy = await self.client.energy_totals(self.pump_id)
            self._energy_at = asyncio.get_running_loop().time()

        self._log = log
        self._last_ok = datetime.now(UTC)
        self._consecutive_errors = 0
        self._last_error = ""
        if log.is_online is False:
            self._set_health(DeviceHealth.OFFLINE, "Weheat: warmtepomp is offline volgens Weheat")
        else:
            self._set_health(DeviceHealth.ONLINE, "Weheat: online")
        if log.state is not None and log.state != self._last_state_code:
            self._emit(
                "state",
                self.asset_config.id if self.asset_config else "heat_pump",
                {"state": log.state_label, "state_code": log.state},
                ts=log.timestamp,
            )
            self._last_state_code = log.state

    async def _find_summary(self) -> HeatPumpSummary | None:
        try:
            pumps = await self.client.list_pumps()
        except (WeheatAuthError, WeheatRateLimited, WeheatUnavailable):
            raise
        except Exception:
            self.log.debug("Weheat: pomplijst ophalen mislukt", exc_info=True)
            return None
        return next((pump for pump in pumps if pump.id == self.pump_id), None)

    # -- lezen ----------------------------------------------------------------

    async def read(self) -> AdapterSnapshot:
        try:
            asset = self.asset_config or self.first_asset_of_kind(AssetKind.HEAT_PUMP)
            if asset is None or self._log is None:
                return self._snapshot()
            now = datetime.now(UTC)
            age = measurement_age_s(self._log.timestamp, now)
            if age is not None and age > self.stale_after_s and self.health() is DeviceHealth.ONLINE:
                self._set_health(
                    DeviceHealth.DEGRADED,
                    f"Weheat: meting is {int(age)} s oud (poll {int(self.poll_interval_s)} s)",
                )
            extra = build_extra(self._log, self._summary, self._energy, now)
            online = self._log.is_online is not False and self.health() is not DeviceHealth.OFFLINE
            power = 0.0 if self._log.is_online is False else float(self._log.power_in_w or 0.0)
            state = self._state(
                asset,
                power_w=power,
                energy_kwh=self._energy.electric_kwh if self._energy else None,
                temperature_c=self._log.water_out_c,
                online=online,
                detail=self._detail(),
                extra=extra,
                ts=self._log.timestamp or now,
                health=self.health(),
            )
            return self._snapshot([state])
        except Exception as exc:  # read() mag nooit gooien
            self.log.exception("Weheat: state bouwen mislukt")
            return self._snapshot(warnings=[f"Weheat: {exc}"])

    def _detail(self) -> str:
        if self._log is None:
            return "wacht op meting"
        parts = [self._log.state_label]
        if self._log.cop is not None:
            parts.append(f"COP {self._log.cop:.1f}")
        if self._log.timestamp is not None:
            parts.append(self._log.timestamp.astimezone(self.tz).strftime("%H:%M:%S"))
        return " · ".join(parts)

    # -- diagnostiek ----------------------------------------------------------

    def diagnostics(self) -> dict[str, Any]:
        data = super().diagnostics()
        options = dict(data.get("options") or {})
        if options.get("account"):
            options["account"] = mask_email(str(options["account"]))
        data["options"] = options
        token_status = self.tokens.status()
        if token_status.get("account"):
            token_status["account"] = mask_email(str(token_status["account"]))
        data.update(
            {
                "plugin": "weheat",
                "pump_id": self.pump_id,
                "serial": self.serial,
                "model": self._summary.model if self._summary else self.model,
                "account": mask_email(self.account),
                "api_base": self.api_base,
                "poll_interval_s": self.poll_interval_s,
                "energy_interval_s": self.energy_interval_s,
                "last_measurement_at": (
                    ensure_utc(self._log.timestamp).isoformat() if self._log and self._log.timestamp else None
                ),
                "measurement_age_s": (
                    measurement_age_s(self._log.timestamp) if self._log else None
                ),
                "last_ok_at": self._last_ok.isoformat() if self._last_ok else None,
                "last_error": self._last_error,
                "token": token_status,
                "raw": self._log.raw if self._log else {},
            }
        )
        return data


__all__ = [
    "DEFAULT_ENERGY_INTERVAL_S",
    "DEFAULT_POLL_INTERVAL_S",
    "MIN_ENERGY_INTERVAL_S",
    "MIN_POLL_INTERVAL_S",
    "WeheatAdapter",
]
