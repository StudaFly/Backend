"""Departure plan: generic templates, step ids and due times computed from the departure date (noon)."""

from datetime import UTC, date, datetime

import pytest
from src.app.core.locale import SUPPORTED_LOCALES
from src.app.services.ai.safety import check_content
from src.app.services.ai.schemas import DeparturePlanPayload
from src.app.services.departure_plan_service import (
    PlanItem,
    ai_items,
    departure_moment,
    load_templates,
    schedule,
    step_id,
    template_items,
)

from tests.unit.ai.fakes import departure_plan_data

DEPARTURE = date(2027, 3, 10)


def _item(hours: int, title: str = "Step") -> PlanItem:
    return PlanItem(
        id=step_id(0, title),
        title=title,
        description="Description.",
        category="practical",
        hours_before_departure=hours,
    )


def test_templates_have_every_language():
    steps = load_templates()

    assert 10 <= len(steps) <= 14
    for step in steps:
        for field in ("title", "description"):
            assert set(step[field]) == set(SUPPORTED_LOCALES)
            assert all(text.strip() for text in step[field].values())


@pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
def test_templates_follow_the_ai_content_rules(locale):
    steps = [item._asdict() for item in template_items(locale)]
    for step in steps:
        del step["id"]
    payload = DeparturePlanPayload.model_validate({"steps": steps})

    check_content(payload)
    assert all(0 <= step.hours_before_departure <= 48 for step in payload.steps)


def test_departure_is_noon_utc():
    assert departure_moment(DEPARTURE) == datetime(2027, 3, 10, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("hours", "expected"),
    [
        (0, datetime(2027, 3, 10, 12, tzinfo=UTC)),
        (3, datetime(2027, 3, 10, 9, tzinfo=UTC)),
        (13, datetime(2027, 3, 9, 23, tzinfo=UTC)),
        (24, datetime(2027, 3, 9, 12, tzinfo=UTC)),
        (48, datetime(2027, 3, 8, 12, tzinfo=UTC)),
        (72, datetime(2027, 3, 7, 12, tzinfo=UTC)),
    ],
)
def test_due_at_is_the_departure_minus_the_hours(hours, expected):
    [step] = schedule([_item(hours)], DEPARTURE, set())

    assert step.due_at == expected
    assert step.hours_before_departure == hours


def test_steps_are_sorted_by_due_time_and_keep_their_order_on_ties():
    steps = schedule(
        [_item(0, "Arrive"), _item(48, "First"), _item(24, "Pack"), _item(48, "Second")],
        DEPARTURE,
        set(),
    )

    assert [step.title for step in steps] == ["First", "Second", "Pack", "Arrive"]


def test_only_the_ticked_steps_are_checked():
    first, second = _item(48, "First"), _item(24, "Second")

    steps = schedule([first, second], DEPARTURE, {second.id, "9-00000000"})

    assert [(step.title, step.checked) for step in steps] == [("First", False), ("Second", True)]


def test_step_ids_are_deterministic():
    assert step_id(3, "Pack your bag") == step_id(3, "Pack your bag")
    assert step_id(3, "Pack your bag") != step_id(4, "Pack your bag")
    assert step_id(3, "Pack your bag") != step_id(3, "Pack your bags")
    assert step_id(3, "Pack your bag").startswith("3-")


def test_template_ids_are_the_same_in_every_language():
    ids = {locale: [item.id for item in template_items(locale)] for locale in SUPPORTED_LOCALES}

    assert ids["fr"] == ids["en-GB"] == ids["es"]
    assert len(set(ids["fr"])) == len(ids["fr"])


def test_template_texts_follow_the_language():
    titles = {locale: template_items(locale)[0].title for locale in SUPPORTED_LOCALES}

    assert titles == {
        "en-GB": "Check your ticket and departure time",
        "fr": "Vérifie ton billet et l'heure de départ",
        "es": "Comprueba tu billete y la hora de salida",
    }


def test_ai_items_keep_the_payload_and_get_stable_ids():
    payload = DeparturePlanPayload.model_validate(departure_plan_data())

    first, again = ai_items(payload), ai_items(payload)

    assert first == again
    assert first[2].title == "AI departure step 2"
    assert first[2].hours_before_departure == 38
    assert len({item.id for item in first}) == len(first)


def test_translated_ai_items_take_their_ids_from_the_french_reference():
    french = DeparturePlanPayload.model_validate(departure_plan_data("IA"))
    english = DeparturePlanPayload.model_validate(departure_plan_data("EN"))

    translated = ai_items(english, french)

    assert [item.id for item in translated] == [item.id for item in ai_items(french)]
    assert translated[0].title == "EN departure step 0"


def test_ai_items_keep_their_own_ids_when_the_reference_does_not_match():
    french = DeparturePlanPayload.model_validate(departure_plan_data("IA", count=8))
    english = DeparturePlanPayload.model_validate(departure_plan_data("EN"))

    assert ai_items(english, french) == ai_items(english)
