"""Departure plan prompt: language, facts sent to the model, embedded schema and content rules."""

import json

import pytest
from src.app.services.ai.prompts.common import STUDENT_CONTEXT
from src.app.services.ai.prompts.departure_plan import (
    DEPARTURE_PLAN_PROMPT_VERSION,
    build_departure_plan_request,
)
from src.app.services.ai.schemas import DeparturePlanPayload


def test_prompt_version():
    assert DEPARTURE_PLAN_PROMPT_VERSION == 2


@pytest.mark.parametrize(
    ("locale", "language", "tone"),
    [
        ("en-GB", "British English", '"you"'),
        ("fr", "French", '"tu"'),
        ("es", "Spanish (Spain)", '"tú"'),
    ],
)
def test_language_and_tone(locale, language, tone):
    request = build_departure_plan_request("Lisbonne", "Portugal", "stage", locale)

    assert f"Write every text value in {language}." in request.system
    assert tone in request.system


def test_only_city_country_mobility_type_and_language_are_sent():
    request = build_departure_plan_request("Lisbonne", "Portugal", "stage", "fr")

    assert request.kind == "departure_plan"
    assert request.schema is DeparturePlanPayload
    lines = [line for line in request.user.splitlines() if line.strip()]
    assert lines == [
        STUDENT_CONTEXT,
        "Destination city: Lisbonne (the name may be written in French)",
        "Destination country: Portugal",
        "Mobility: internship abroad",
        "Write the departure plan for this student.",
    ]


def test_schema_and_rules_are_in_the_prompt():
    request = build_departure_plan_request("Lisbonne", "Portugal", "erasmus", "en-GB")

    assert json.dumps(DeparturePlanPayload.model_json_schema(), separators=(",", ":")) in (
        request.system
    )
    for rule in ("link", "phone number", "precise amount", "official source", "app"):
        assert rule in request.system
    assert "Never give opening hours, prices or phone numbers" in request.system
    assert "never give an emergency number" in request.system


def test_the_plan_covers_the_last_48_hours_and_the_arrival():
    request = build_departure_plan_request("Lisbonne", "Portugal", "erasmus", "es")

    for topic in ("documents and money", "luggage", "check-in", "arrival", "SIM card"):
        assert topic in request.system
    assert "between 0 and 48" in request.system
