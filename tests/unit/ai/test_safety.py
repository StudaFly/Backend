"""Content safety filters and payload schema bounds."""

import pytest
from pydantic import ValidationError
from src.app.services.ai.errors import AIInvalidOutput
from src.app.services.ai.safety import check_content
from src.app.services.ai.schemas import (
    ChecklistPayload,
    DeparturePlanPayload,
    GuidePayload,
    TipsPayload,
)

from tests.unit.ai.fakes import checklist_data


def _checklist_with(description: str) -> ChecklistPayload:
    data = checklist_data()
    data["tasks"][0]["description"] = description
    return ChecklistPayload.model_validate(data)


def _tips(**overrides) -> TipsPayload:
    data = {
        "saving": [f"Saving tip {i}" for i in range(6)],
        "cultural": [f"Cultural tip {i}" for i in range(6)],
        "daily": [f"Daily tip {i}" for i in range(20)],
    }
    return TipsPayload.model_validate({**data, **overrides})


def _section(title: str = "Overview") -> dict:
    return {"title": title, "content": "Lisbon is hilly and friendly to students."}


def _guide(**overrides) -> dict:
    return {
        "overview": _section(),
        "housing": _section("Housing"),
        "transport": _section("Transport"),
        "health": _section("Health"),
        "culture": _section("Culture"),
        "key_steps": [
            {"title": f"Step {i}", "description": "Do it early.", "timing": "3 months before"}
            for i in range(3)
        ],
        **overrides,
    }


def _departure(count: int = 8) -> dict:
    return {
        "steps": [
            {
                "title": f"Departure step {i}",
                "description": "Keep your documents close.",
                "category": "practical",
                "hours_before_departure": i,
            }
            for i in range(count)
        ]
    }


@pytest.mark.parametrize(
    "text",
    [
        "Start between three and six months before you leave.",
        "Ask your university, e.g. the international office, for the forms.",
        "Plan it for 2027 and keep 2 or 3 copies.",
        "Il faut s'y prendre tôt : 3 à 6 mois avant.",
        "Pide cita en el consulado (p. ej. por teléfono).",
        "Check the rules on the official website of the embassy.",
        "Buy a 10-trip ticket; it is cheaper.",
        "The end.It is important.",
    ],
)
def test_safe_texts_pass(text):
    check_content(_checklist_with(text))


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Book on https://example.org today.", "unsafe_url"),
        ("Book on http://example.org today.", "unsafe_url"),
        ("Look at WWW.example.net for rooms.", "unsafe_url"),
        ("Use idealista.com to search.", "unsafe_url"),
        ("The portal campusfrance.org lists them.", "unsafe_url"),
        ("See gov.uk for details.", "unsafe_url"),
        ("Write to help@university.eu for help.", "unsafe_email"),
        ("Call +34 912 345 678 if needed.", "unsafe_phone"),
        ("Call 01 23 45 67 89 if needed.", "unsafe_phone"),
        ("Call (020) 7946-0958 if needed.", "unsafe_phone"),
        ("Call 112.345.6789 if needed.", "unsafe_phone"),
        ("This is <b>important</b>.", "unsafe_html"),
        ("Use the &nbsp; trick.", "unsafe_html"),
        ("This is **important**.", "unsafe_markdown"),
        ("This is __important__.", "unsafe_markdown"),
        ("Read the [guide](somewhere).", "unsafe_markdown"),
        ("# Heading", "unsafe_markdown"),
        ("First line\n- bullet", "unsafe_markdown"),
        ("1. Do this", "unsafe_markdown"),
        ("Run `this` command.", "unsafe_markdown"),
    ],
)
def test_unsafe_texts_are_rejected(text, reason):
    with pytest.raises(AIInvalidOutput) as error:
        check_content(_checklist_with(text))

    assert error.value.reason == reason


def test_duplicate_titles_are_rejected():
    data = checklist_data()
    data["tasks"][5]["title"] = "  PREPARE   step 1 "

    with pytest.raises(AIInvalidOutput) as error:
        check_content(ChecklistPayload.model_validate(data))

    assert error.value.reason == "duplicate"


def test_duplicate_tips_are_rejected():
    daily = [f"Daily tip {i}" for i in range(19)] + ["daily tip 0"]

    with pytest.raises(AIInvalidOutput) as error:
        check_content(_tips(daily=daily))

    assert error.value.reason == "duplicate"


def test_nested_payloads_are_checked():
    check_content(GuidePayload.model_validate(_guide()))
    check_content(DeparturePlanPayload.model_validate(_departure()))
    check_content(_tips())

    unsafe = _guide(transport={"title": "Transport", "content": "See www.metro.pt"})
    with pytest.raises(AIInvalidOutput):
        check_content(GuidePayload.model_validate(unsafe))


def test_strings_are_stripped():
    data = checklist_data()
    data["tasks"][0]["title"] = "  Spaced title  "

    assert ChecklistPayload.model_validate(data).tasks[0].title == "Spaced title"


@pytest.mark.parametrize(
    ("index", "field", "value"),
    [
        (0, "priority", 0),
        (0, "priority", 4),
        (0, "days_before_departure", -1),
        (0, "days_before_departure", 366),
        (0, "category", "leisure"),
        (0, "title", "x" * 121),
        (0, "description", "x" * 601),
        (0, "source_ids", ["a", "b", "c", "d"]),
        (0, "source_ids", [""]),
        (0, "title", "   "),
        (0, "unexpected", "field"),
    ],
)
def test_checklist_bounds(index, field, value):
    data = checklist_data()
    data["tasks"][index][field] = value

    with pytest.raises(ValidationError):
        ChecklistPayload.model_validate(data)


@pytest.mark.parametrize("count", [17, 31])
def test_checklist_size(count):
    with pytest.raises(ValidationError):
        ChecklistPayload.model_validate(checklist_data(count))


@pytest.mark.parametrize("count", [18, 30])
def test_checklist_size_limits_are_inclusive(count):
    ChecklistPayload.model_validate(checklist_data(count))


@pytest.mark.parametrize(
    "overrides",
    [
        {"saving": ["tip"] * 5},
        {"cultural": [f"tip {i}" for i in range(11)]},
        {"daily": [f"tip {i}" for i in range(19)]},
        {"daily": [f"tip {i}" for i in range(31)]},
        {"saving": [f"tip {i}" for i in range(5)] + ["x" * 221]},
    ],
)
def test_tips_bounds(overrides):
    with pytest.raises(ValidationError):
        _tips(**overrides)


@pytest.mark.parametrize("count", [7, 21])
def test_departure_plan_size(count):
    with pytest.raises(ValidationError):
        DeparturePlanPayload.model_validate(_departure(count))


def test_departure_plan_hours_bound():
    data = _departure()
    data["steps"][0]["hours_before_departure"] = 73

    with pytest.raises(ValidationError):
        DeparturePlanPayload.model_validate(data)


@pytest.mark.parametrize(
    "overrides",
    [
        {"emergency_contacts": {"police": "112"}},
        {"useful_apps": ["App"]},
        {"key_steps": []},
        {"health": None},
    ],
)
def test_guide_shape(overrides):
    with pytest.raises(ValidationError):
        GuidePayload.model_validate(_guide(**overrides))
