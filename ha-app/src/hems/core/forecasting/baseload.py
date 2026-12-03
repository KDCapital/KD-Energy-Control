"""Baseload-voorspelling: lichtgewicht ML met een deterministische terugval.

De baseload is het huishoudverbruik exclusief door de optimizer bestuurde
apparaten (EV, warmtepomp, batterij). Het model leert per kwartier van de dag
en per weekdagpatroon van de opgeslagen intervallen. Bij te weinig historie of
een ontbrekende scikit-learn-installatie gebruikt de dienst een vast profile.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta

import numpy as np

from ...config import HemsConfig, heat_pump_is_controllable
from ..domain import ForecastPoint, ForecastSeries
from ..ledger.store import LedgerStore
from ..timeutil import DEFAULT_TZ, ensure_utc

logger = logging.getLogger(__name__)

MIN_TRAINING_ROWS = 64
#: Halfwaardetijd voor weging: recente kwartieren tellen zwaarder mee.
RECENCY_HALF_LIFE_DAYS = 10.0


class BaseloadForecaster:
    def __init__(self, config: HemsConfig, store: LedgerStore | None = None) -> None:
        self.config = config
        self.store = store
        self._model: object | None = None
        self._trained_at: datetime | None = None
        self._profile: dict[tuple[int, int, int], float] = {}

    def _training_rows(self, days: int = 28) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        if self.store is None:
            return np.empty((0, 8)), np.empty((0,)), np.empty((0,))
        now = datetime.now(DEFAULT_TZ)
        start = now - timedelta(days=days)
        rows = self.store.energy_intervals(start, now)
        features: list[list[float]] = []
        targets: list[float] = []
        weights: list[float] = []
        for row in rows:
            try:
                ts = datetime.fromisoformat(str(row["interval_start"]).replace("Z", "+00:00")).astimezone(DEFAULT_TZ)
            except ValueError:
                continue
            local = ts
            kwh = self._target_kwh(row)
            if kwh <= 0:
                continue
            age_days = max(0.0, (now - local).total_seconds() / 86400.0)
            features.append(_features(local, 12.0))
            targets.append(kwh * 4.0 * 1000.0)
            weights.append(0.5 ** (age_days / RECENCY_HALF_LIFE_DAYS))
        if not features:
            return np.empty((0, 8)), np.empty((0,)), np.empty((0,))
        return (
            np.asarray(features, dtype=float),
            np.asarray(targets, dtype=float),
            np.asarray(weights, dtype=float),
        )

    def _target_kwh(self, row: dict) -> float:
        """Vaste last per kwartier voor de training.

        Een alleen-lezen warmtepomp wordt niet door de optimizer gepland en
        hoort dus bij de vaste last. Anders leert het model een woning zonder
        warmtepomp en plant de MPC structureel te weinig inkoop.
        """
        value = float(row["baseload_kwh"] or 0.0)
        if not heat_pump_is_controllable(self.config):
            value += float(row.get("heat_pump_kwh") or 0.0)
        return value

    def _fit(self, temperatures: list[float] | None = None) -> bool:
        features, targets, weights = self._training_rows()
        if len(targets) < MIN_TRAINING_ROWS:
            return False
        try:
            from sklearn.ensemble import HistGradientBoostingRegressor

            model = HistGradientBoostingRegressor(max_iter=100, max_depth=4, learning_rate=0.08, random_state=42)
            model.fit(features, targets, sample_weight=weights)
            self._model = model
            self._trained_at = datetime.now(DEFAULT_TZ)
            return True
        except Exception as exc:  # pragma: no cover - afhankelijk van omgeving
            logger.warning("Baseload-model training mislukt: %s", exc)
            return False

    def _learn_profile(self) -> None:
        if self.store is None:
            return
        end = datetime.now(DEFAULT_TZ)
        rows = self.store.energy_intervals(end - timedelta(days=28), end)
        buckets: dict[tuple[int, int, int], list[tuple[float, float]]] = {}
        now = end
        for row in rows:
            try:
                ts = datetime.fromisoformat(str(row["interval_start"]).replace("Z", "+00:00")).astimezone(DEFAULT_TZ)
            except ValueError:
                continue
            kwh = self._target_kwh(row)
            if kwh <= 0:
                continue
            key = (int(ts.weekday() >= 5), ts.hour, ts.minute // 15)
            age_days = max(0.0, (now - ts).total_seconds() / 86400.0)
            weight = 0.5 ** (age_days / RECENCY_HALF_LIFE_DAYS)
            buckets.setdefault(key, []).append((kwh * 4.0 * 1000.0, weight))
        self._profile = {
            key: float(sum(value * weight for value, weight in values) / sum(weight for _, weight in values))
            for key, values in buckets.items()
            if values
        }

    def predict(self, slots: list[datetime], temperatures: list[float] | None = None) -> tuple[list[float], str]:
        temperatures = temperatures or [12.0] * len(slots)
        if self._trained_at is None or (datetime.now(DEFAULT_TZ) - self._trained_at) > timedelta(hours=6):
            self._learn_profile()
            self._fit(temperatures)
        if self._model is not None:
            matrix = np.asarray([_features(ensure_utc(slot).astimezone(DEFAULT_TZ), temp) for slot, temp in zip(slots, temperatures, strict=True)])
            try:
                values = self._model.predict(matrix)  # type: ignore[attr-defined]
                return [max(80.0, round(float(value), 1)) for value in values], "ml"
            except Exception:
                pass
        values = []
        for slot, temp in zip(slots, temperatures, strict=True):
            local = ensure_utc(slot).astimezone(DEFAULT_TZ)
            profile = self._profile.get((int(local.weekday() >= 5), local.hour, local.minute // 15))
            if profile is None:
                profile = default_profile_w(local)
            values.append(max(80.0, round(profile + max(0.0, 12.0 - temp) * 18.0, 1)))
        return values, "profile"

    def series(self, slots: list[datetime], temperatures: list[float] | None = None) -> ForecastSeries:
        values, source = self.predict(slots, temperatures)
        return ForecastSeries(
            kind="baseload",
            points=[ForecastPoint(ts=slot, value=value) for slot, value in zip(slots, values, strict=True)],
            source=source,
            unit="W",
            quality=0.7 if source == "ml" else 0.4,
        )


def _features(local: datetime, temperature: float) -> list[float]:
    hour = local.hour + local.minute / 60.0
    quarter = (local.hour * 4) + local.minute // 15
    return [
        math.sin(2 * math.pi * hour / 24.0),
        math.cos(2 * math.pi * hour / 24.0),
        float(local.weekday()),
        float(local.weekday() >= 5),
        math.sin(2 * math.pi * quarter / 96.0),
        math.cos(2 * math.pi * quarter / 96.0),
        temperature,
        float(local.month),
    ]


def default_profile_w(local: datetime) -> float:
    """Realistisch Nederlands huishoudprofiel zonder historie."""
    hour = local.hour + local.minute / 60.0
    base = 180.0
    morning = 650.0 * math.exp(-((hour - 7.5) ** 2) / 2.0)
    evening = 850.0 * math.exp(-((hour - 19.0) ** 2) / 3.2)
    night_boost = 120.0 if local.weekday() >= 5 else 0.0
    return base + morning + evening + night_boost


__all__ = ["BaseloadForecaster", "default_profile_w"]
