import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

Lifestyle = Literal["economy", "standard", "comfort"]

DEFAULT_LIFESTYLE: Lifestyle = "standard"

FIXED: dict[Lifestyle, float] = {"economy": 1.0, "standard": 1.0, "comfort": 1.0}

MULTIPLIERS: dict[str, dict[Lifestyle, float]] = {
    "housing": {"economy": 0.85, "standard": 1.0, "comfort": 1.25},
    "food": {"economy": 0.80, "standard": 1.0, "comfort": 1.30},
    "transport": {"economy": 0.90, "standard": 1.0, "comfort": 1.15},
    "leisure": {"economy": 0.60, "standard": 1.0, "comfort": 1.60},
}


@dataclass(frozen=True)
class Costs:
    categories: dict[str, tuple[float, float]]
    total: tuple[float, float]


def _scale(amount: float, factor: float) -> int:
    return max(0, math.floor(amount * factor + 0.5))


def apply_lifestyle(costs: Mapping[str, tuple[float, float]], lifestyle: Lifestyle) -> Costs:
    categories = {}
    for key, (low, high) in costs.items():
        factor = MULTIPLIERS.get(key, FIXED)[lifestyle]
        categories[key] = (_scale(low, factor), _scale(high, factor))
    total = (
        sum(low for low, _ in categories.values()),
        sum(high for _, high in categories.values()),
    )
    return Costs(categories=categories, total=total)
