"""Budget lifestyles: multipliers per category, rounding and totals (pure computation)."""

import pytest
from src.app.core.budget_lifestyle import MULTIPLIERS, apply_lifestyle

COSTS = {
    "housing": (500.0, 850.0),
    "food": (280.0, 280.0),
    "transport": (55.0, 55.0),
    "leisure": (160.0, 160.0),
}


@pytest.mark.parametrize(
    ("lifestyle", "expected"),
    [
        (
            "economy",
            {"housing": (425, 723), "food": (224, 224), "transport": (50, 50), "leisure": (96, 96)},
        ),
        (
            "standard",
            {
                "housing": (500, 850),
                "food": (280, 280),
                "transport": (55, 55),
                "leisure": (160, 160),
            },
        ),
        (
            "comfort",
            {
                "housing": (625, 1063),
                "food": (364, 364),
                "transport": (63, 63),
                "leisure": (256, 256),
            },
        ),
    ],
)
def test_each_lifestyle(lifestyle, expected):
    costs = apply_lifestyle(COSTS, lifestyle)

    assert costs.categories == expected
    assert costs.total == (
        sum(low for low, _ in expected.values()),
        sum(high for _, high in expected.values()),
    )


def test_rounds_half_up_to_the_nearest_integer():
    costs = apply_lifestyle({"housing": (10.0, 30.0), "transport": (45.0, 5.0)}, "economy")

    assert costs.categories == {"housing": (9, 26), "transport": (41, 5)}


def test_total_is_the_sum_of_rounded_categories():
    costs = apply_lifestyle({"food": (10.6, 10.6), "leisure": (10.8, 10.8)}, "standard")

    assert costs.categories == {"food": (11, 11), "leisure": (11, 11)}
    assert costs.total == (22, 22)


@pytest.mark.parametrize("lifestyle", ["economy", "standard", "comfort"])
def test_an_unknown_category_is_fixed(lifestyle):
    costs = apply_lifestyle({"insurance": (49.6, 80.0)}, lifestyle)

    assert costs.categories == {"insurance": (50, 80)}


def test_limits():
    zero = apply_lifestyle({"housing": (0.0, 0.0)}, "comfort")
    huge = apply_lifestyle({"leisure": (1e12, 1e12)}, "comfort")
    negative = apply_lifestyle({"food": (-50.0, -1.0)}, "comfort")
    empty = apply_lifestyle({}, "economy")

    assert (zero.categories, zero.total) == ({"housing": (0, 0)}, (0, 0))
    assert huge.categories == {"leisure": (1_600_000_000_000, 1_600_000_000_000)}
    assert (negative.categories, negative.total) == ({"food": (0, 0)}, (0, 0))
    assert (empty.categories, empty.total) == ({}, (0, 0))


def test_multipliers_grow_with_the_lifestyle():
    for key, factors in MULTIPLIERS.items():
        assert factors["economy"] <= factors["standard"] == 1.0 <= factors["comfort"], key
