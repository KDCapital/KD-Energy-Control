"""Publieke API van de HEMS-optimizer.

``OptimizerEngine().optimize(data)`` en :func:`optimize` zijn de ingangen die
de rest van de applicatie gebruikt. De implementatie bestaat uit een lineaire
MILP-kern (cvxpy/HiGHS), een strategiepatroon en een deterministische
heuristische fallback.
"""

from __future__ import annotations

from hems.core.optimizer.engine import OptimizerEngine, optimize, optimize_async
from hems.core.optimizer.heuristic import heuristic_plan
from hems.core.optimizer.milp import MilpFailure, solve_milp
from hems.core.optimizer.strategies import (
    COMFORT,
    COST_MINIMIZATION,
    MAX_SELF_CONSUMPTION,
    PEAK_GUARD,
    STRATEGIES,
    DispatchResult,
    Strategy,
    StrategyProfile,
    get_strategy,
)

__all__ = [
    "COMFORT",
    "COST_MINIMIZATION",
    "MAX_SELF_CONSUMPTION",
    "PEAK_GUARD",
    "STRATEGIES",
    "DispatchResult",
    "MilpFailure",
    "OptimizerEngine",
    "Strategy",
    "StrategyProfile",
    "get_strategy",
    "heuristic_plan",
    "optimize",
    "optimize_async",
    "solve_milp",
]
