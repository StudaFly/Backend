"""Checklist prompt: language, tone, facts sent to the model and embedded schema."""

import json

import pytest
from src.app.services.ai.prompts.checklist import (
    CHECKLIST_PROMPT_VERSION,
    build_checklist_request,
)
from src.app.services.ai.prompts.common import country_in_english
from src.app.services.ai.schemas import ChecklistPayload


def test_prompt_version():
    assert CHECKLIST_PROMPT_VERSION == 1


@pytest.mark.parametrize(
    ("locale", "language", "tone"),
    [
        ("en-GB", "British English", '"you"'),
        ("fr", "French", '"tu"'),
        ("es", "Spanish (Spain)", '"tú"'),
    ],
)
def test_output_language_and_tone(locale, language, tone):
    request = build_checklist_request("Lisbonne", "Portugal", "erasmus", locale)

    assert f"Write every text value in {language}." in request.system
    assert tone in request.system


@pytest.mark.parametrize(
    ("mobility_type", "name"),
    [
        ("erasmus", "Erasmus exchange"),
        ("stage", "internship abroad"),
        ("semestre", "semester abroad"),
        ("double_diplome", "double degree programme"),
    ],
)
def test_facts_sent_to_the_model(mobility_type, name):
    request = build_checklist_request("Lisbonne", "Portugal", mobility_type, "fr")

    assert request.kind == "checklist"
    assert request.schema is ChecklistPayload
    assert "Destination city: Lisbonne" in request.user
    assert "Destination country: Portugal" in request.user
    assert f"Mobility: {name}" in request.user


def test_schema_example_and_rules_are_in_the_prompt():
    request = build_checklist_request("Lisbonne", "Portugal", "stage", "en-GB")

    schema = json.dumps(ChecklistPayload.model_json_schema(), separators=(",", ":"))
    assert schema in request.system
    assert '"days_before_departure": 150' in request.system
    for rule in ("link", "email address", "phone number", "official source", "invent"):
        assert rule in request.system


def test_only_destination_type_and_language_are_sent():
    request = build_checklist_request("Lisbonne", "Portugal", "erasmus", "fr")

    lines = [line for line in request.user.splitlines() if line.strip()]
    assert len(lines) == 4
    assert lines[-1] == "Write the preparation checklist for this student."


@pytest.mark.parametrize(
    ("country", "code", "expected"),
    [
        ("Allemagne", "DE", "Germany"),
        ("République Tchèque", "cz", "Czech Republic"),
        ("Royaume-Uni", "GB", "United Kingdom"),
        ("Pérou", "PE", "Pérou"),
        ("Pérou", None, "Pérou"),
    ],
)
def test_country_in_english(country, code, expected):
    assert country_in_english(country, code) == expected
