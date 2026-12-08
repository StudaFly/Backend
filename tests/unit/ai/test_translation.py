"""Translation of the French AI content: text sent, item counts fixed, structure kept from French."""

import json

import pytest
from pydantic import ValidationError
from src.app.services.ai.prompts.translation import build_translation_request
from src.app.services.ai.schemas import (
    ChecklistPayload,
    DeparturePlanPayload,
    GuidePayload,
    TipsPayload,
)
from src.app.services.ai.translation import REFERENCE_LOCALE, TRANSLATIONS

from tests.unit.ai.fakes import checklist_data, departure_plan_data, guide_data, tips_data

ORIGINALS = {
    "checklist": lambda: ChecklistPayload.model_validate(checklist_data(20)),
    "departure_plan": lambda: DeparturePlanPayload.model_validate(departure_plan_data()),
    "guide": lambda: GuidePayload.model_validate(guide_data()),
    "tips": lambda: TipsPayload.model_validate(tips_data()),
}


def _sent(request) -> dict:
    return json.loads(request.user.split("\n", 1)[1])


def _checklist_with_sources() -> ChecklistPayload:
    data = checklist_data(20)
    data["tasks"][0]["source_ids"] = ["pt-travel-advice"]
    return ChecklistPayload.model_validate(data)


def test_french_is_the_reference():
    assert REFERENCE_LOCALE == "fr"


@pytest.mark.parametrize("kind", sorted(TRANSLATIONS))
@pytest.mark.parametrize(
    ("locale", "language"), [("en-GB", "British English"), ("es", "Spanish (Spain)")]
)
def test_request_language_and_kind(kind, locale, language):
    request = build_translation_request(kind, ORIGINALS[kind](), locale)

    assert request.kind == f"{kind}_translation"
    assert f"Write every text value in {language}." in request.system
    assert "written in French" in request.system
    assert request.user.startswith("Content to translate from French:\n")
    assert request.temperature == 0.2


@pytest.mark.parametrize("kind", ["checklist", "departure_plan"])
def test_only_titles_and_descriptions_are_sent(kind):
    original = _checklist_with_sources() if kind == "checklist" else ORIGINALS[kind]()

    sent = _sent(build_translation_request(kind, original, "es"))

    items = next(iter(sent.values()))
    assert all(set(item) == {"title", "description"} for item in items)
    for private in ("source_ids", "pt-travel-advice", "category", "priority", "hours_before"):
        assert private not in json.dumps(sent)


@pytest.mark.parametrize("kind", ["guide", "tips"])
def test_guide_and_tips_are_sent_whole(kind):
    original = ORIGINALS[kind]()

    assert _sent(build_translation_request(kind, original, "en-GB")) == original.model_dump(
        mode="json"
    )


@pytest.mark.parametrize(
    ("kind", "field"),
    [
        ("checklist", "tasks"),
        ("departure_plan", "steps"),
        ("guide", "key_steps"),
        ("tips", "daily"),
    ],
)
def test_the_schema_asks_for_exactly_as_many_items(kind, field):
    original = ORIGINALS[kind]()
    spec = TRANSLATIONS[kind]
    texts = spec.texts(original)
    schema = spec.schema(original)

    assert schema.model_validate(texts)
    for wrong in (texts[field][:-1], texts[field] + texts[field][:1]):
        with pytest.raises(ValidationError):
            schema.model_validate({**texts, field: wrong})


def test_checklist_merge_keeps_everything_but_the_text():
    original = _checklist_with_sources()
    spec = TRANSLATIONS["checklist"]
    texts = spec.texts(original)
    for task in texts["tasks"]:
        task["title"] = "Prepara " + task["title"]
        task["description"] = "Hazlo con calma."

    merged = spec.merge(original, spec.schema(original).model_validate(texts))

    for before, after in zip(original.tasks, merged.tasks, strict=True):
        assert after.title == "Prepara " + before.title
        assert after.description == "Hazlo con calma."
        assert after.model_dump(exclude={"title", "description"}) == before.model_dump(
            exclude={"title", "description"}
        )


def test_departure_plan_merge_keeps_the_hours_and_categories():
    original = ORIGINALS["departure_plan"]()
    spec = TRANSLATIONS["departure_plan"]
    texts = spec.texts(original)
    texts["steps"][0]["title"] = "Imprime tu tarjeta de embarque"

    merged = spec.merge(original, spec.schema(original).model_validate(texts))

    assert merged.steps[0].title == "Imprime tu tarjeta de embarque"
    assert [(s.category, s.hours_before_departure) for s in merged.steps] == [
        (s.category, s.hours_before_departure) for s in original.steps
    ]


def test_rebuild_takes_the_text_and_keeps_the_french_structure():
    original = _checklist_with_sources()
    translated = checklist_data(20)
    translated["tasks"][0].update(title="Get ready", category="health", source_ids=[])

    rebuilt = TRANSLATIONS["checklist"].rebuild(
        original, ChecklistPayload.model_validate(translated)
    )

    assert rebuilt.tasks[0].title == "Get ready"
    assert rebuilt.tasks[0].category == original.tasks[0].category
    assert rebuilt.tasks[0].source_ids == ["pt-travel-advice"]


@pytest.mark.parametrize(
    ("kind", "translated"),
    [
        ("checklist", lambda: ChecklistPayload.model_validate(checklist_data(18))),
        ("tips", lambda: TipsPayload.model_validate(tips_data(daily=21))),
    ],
)
def test_rebuild_refuses_a_translation_with_other_counts(kind, translated):
    assert TRANSLATIONS[kind].rebuild(ORIGINALS[kind](), translated()) is None
