"""Guide and tips prompts: language, facts sent to the model, embedded schema and content rules."""

import json

import pytest
from src.app.services.ai.prompts.common import STUDENT_CONTEXT
from src.app.services.ai.prompts.guide import GUIDE_PROMPT_VERSION, build_guide_request
from src.app.services.ai.prompts.tips import TIPS_PROMPT_VERSION, build_tips_request
from src.app.services.ai.schemas import GuidePayload, TipsPayload

BUILDERS = [
    (build_guide_request, "guide", GuidePayload),
    (build_tips_request, "tips", TipsPayload),
]


def test_prompt_versions():
    assert (GUIDE_PROMPT_VERSION, TIPS_PROMPT_VERSION) == (2, 2)


@pytest.mark.parametrize(("build", "kind", "schema"), BUILDERS)
@pytest.mark.parametrize(
    ("locale", "language", "tone"),
    [
        ("en-GB", "British English", '"you"'),
        ("fr", "French", '"tu"'),
        ("es", "Spanish (Spain)", '"tú"'),
    ],
)
def test_language_and_tone(build, kind, schema, locale, language, tone):
    request = build("Lisbonne", "Portugal", locale)

    assert f"Write every text value in {language}." in request.system
    assert tone in request.system


@pytest.mark.parametrize(("build", "kind", "schema"), BUILDERS)
def test_only_city_country_and_language_are_sent(build, kind, schema):
    request = build("Lisbonne", "Portugal", "fr")

    assert request.kind == kind
    assert request.schema is schema
    lines = [line for line in request.user.splitlines() if line.strip()]
    assert lines[:3] == [
        STUDENT_CONTEXT,
        "Destination city: Lisbonne (the name may be written in French)",
        "Destination country: Portugal",
    ]
    assert len(lines) == 4
    assert "Mobility" not in request.user


@pytest.mark.parametrize(("build", "kind", "schema"), BUILDERS)
def test_schema_and_rules_are_in_the_prompt(build, kind, schema):
    request = build("Lisbonne", "Portugal", "en-GB")

    assert json.dumps(schema.model_json_schema(), separators=(",", ":")) in request.system
    for rule in ("link", "phone number", "precise amount", "official source", "app"):
        assert rule in request.system


def test_guide_never_asks_for_emergency_numbers_or_apps():
    request = build_guide_request("Lisbonne", "Portugal", "fr")

    assert "Never give an emergency number" in request.system
    assert "Never recommend or name an app" in request.system
    for section in ("overview", "housing", "transport", "health", "culture", "key_steps"):
        assert section in request.system


def test_tips_ask_for_three_lists():
    request = build_tips_request("Lisbonne", "Portugal", "es")

    for part in ("saving: 6 to 10", "cultural: 6 to 10", "daily: 20 to 30"):
        assert part in request.system
