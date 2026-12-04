"""`GET /destinations/{id}/budget?lifestyle=`: default unchanged, styles, errors and monotony."""

import json
import uuid
from pathlib import Path

import pytest

from tests.db.factories import auth_headers, make_destination, make_user

SEEDS = Path(__file__).resolve().parents[2] / "seeds" / "data"

COST = {
    "currency": "EUR",
    "monthly_budget": {"min": 900, "max": 1300},
    "rent": {"shared": 500, "studio": 850},
    "food": 280,
    "transport": 55,
    "misc": 160,
}


def _seed_costs() -> list[dict]:
    cities = json.loads((SEEDS / "destinations.json").read_text(encoding="utf-8"))
    countries = json.loads((SEEDS / "destination_profiles.json").read_text(encoding="utf-8"))
    return [item["cost_of_living"] for item in cities + countries]


async def _budget(api, destination_id, **params):
    response = await api.get(f"/destinations/{destination_id}/budget", params=params)
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def test_default_budget_is_unchanged(api, db):
    destination = await make_destination(db, city="Barcelone", cost_of_living=COST)
    await db.commit()

    budget = await _budget(api, destination.id)

    assert budget == {
        "destinationId": str(destination.id),
        "city": "Barcelone",
        "country": "Espagne",
        "lifestyle": "standard",
        "monthlyTotalMin": 900.0,
        "monthlyTotalMax": 1300.0,
        "currency": "EUR",
        "breakdown": [
            {
                "key": "housing",
                "label": "Logement",
                "amountMin": 500.0,
                "amountMax": 850.0,
                "currency": "EUR",
            },
            {
                "key": "food",
                "label": "Nourriture",
                "amountMin": 280.0,
                "amountMax": 280.0,
                "currency": "EUR",
            },
            {
                "key": "transport",
                "label": "Transport",
                "amountMin": 55.0,
                "amountMax": 55.0,
                "currency": "EUR",
            },
            {
                "key": "leisure",
                "label": "Loisirs et divers",
                "amountMin": 160.0,
                "amountMax": 160.0,
                "currency": "EUR",
            },
        ],
        "tips": [],
    }
    assert await _budget(api, destination.id, lifestyle="standard") == budget


@pytest.mark.parametrize(
    ("lifestyle", "housing", "total"),
    [("economy", (425, 723), (795, 1093)), ("comfort", (625, 1063), (1308, 1746))],
)
async def test_each_lifestyle(api, db, lifestyle, housing, total):
    destination = await make_destination(db, cost_of_living=COST)
    await db.commit()

    budget = await _budget(api, destination.id, lifestyle=lifestyle)

    assert budget["lifestyle"] == lifestyle
    lines = {c["key"]: (c["amountMin"], c["amountMax"]) for c in budget["breakdown"]}
    assert lines["housing"] == housing
    assert [c["label"] for c in budget["breakdown"]] == [
        "Logement",
        "Nourriture",
        "Transport",
        "Loisirs et divers",
    ]
    assert (budget["monthlyTotalMin"], budget["monthlyTotalMax"]) == total
    assert total == (
        sum(low for low, _ in lines.values()),
        sum(high for _, high in lines.values()),
    )


async def test_unknown_lifestyle_is_rejected(api, db):
    destination = await make_destination(db, cost_of_living=COST)
    await db.commit()

    response = await api.get(f"/destinations/{destination.id}/budget?lifestyle=luxury")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_unknown_destination_or_missing_costs(api, db):
    destination = await make_destination(db, cost_of_living=None)
    await db.commit()

    unknown = await api.get(f"/destinations/{uuid.uuid4()}/budget?lifestyle=economy")
    missing = await api.get(f"/destinations/{destination.id}/budget?lifestyle=comfort")

    assert (unknown.status_code, missing.status_code) == (404, 404)
    assert unknown.json()["error"]["code"] == "NOT_FOUND"


async def test_budget_stays_public(api, db):
    student = await make_user(db)
    destination = await make_destination(db, cost_of_living=COST)
    await db.commit()

    anonymous = await _budget(api, destination.id, lifestyle="economy")
    signed_in = await api.get(
        f"/destinations/{destination.id}/budget?lifestyle=economy", headers=auth_headers(student)
    )

    assert signed_in.json()["data"] == anonymous


async def test_totals_grow_with_the_lifestyle_for_every_seeded_destination(api, db):
    destinations = [await make_destination(db, cost_of_living=cost) for cost in _seed_costs()]
    await db.commit()

    for destination in destinations:
        totals = [
            await _budget(api, destination.id, lifestyle=lifestyle)
            for lifestyle in ("economy", "standard", "comfort")
        ]
        for bound in ("monthlyTotalMin", "monthlyTotalMax"):
            economy, standard, comfort = (budget[bound] for budget in totals)
            assert economy <= standard <= comfort, (destination.city, bound)
