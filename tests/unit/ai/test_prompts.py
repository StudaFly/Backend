"""Checklist prompt: language, tone, facts sent to the model and embedded schema."""

import json

import pytest
from src.app.services.ai.prompts.checklist import (
    CHECKLIST_PROMPT_VERSION,
    build_checklist_request,
)
from src.app.services.ai.prompts.common import STUDENT_CONTEXT, country_in_english
from src.app.services.ai.schemas import ChecklistPayload
from src.app.services.official_sources import sources_for


def test_prompt_version():
    assert CHECKLIST_PROMPT_VERSION == 2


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
    assert lines == [
        STUDENT_CONTEXT,
        "Destination city: Lisbonne (the name may be written in French)",
        "Destination country: Portugal",
        "Mobility: Erasmus exchange",
        "Official sources you may cite: none. Leave every source_ids list empty.",
        "Write the preparation checklist for this student.",
    ]


def test_the_official_sources_are_listed_by_id_without_their_address():
    sources = sources_for("PT", "erasmus")

    request = build_checklist_request("Lisbonne", "Portugal", "erasmus", "fr", sources)

    assert "Official sources you may cite (id: what the page covers):" in request.user
    for source in sources:
        assert f"- {source.id}: {source.about}" in request.user
    assert "http" not in request.user
    assert "source_ids" in request.system


def test_the_example_cites_a_source_of_the_library():
    request = build_checklist_request("Lisbonne", "Portugal", "erasmus", "en-GB")

    assert '"source_ids": ["fr-passport"]' in request.system
    assert "fr-passport" in {source.id for source in sources_for("PT", "erasmus")}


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
