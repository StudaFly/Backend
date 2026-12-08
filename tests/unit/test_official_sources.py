"""Official sources library: integrity, destination coverage, the sources offered per trip and the
document each source asks for."""

import json
from pathlib import Path

import pytest
from src.app.core.locale import SUPPORTED_LOCALES
from src.app.services.ai.prompts.common import MOBILITY_TYPE_NAMES
from src.app.services.ai.safety import _unsafe_reason
from src.app.services.official_sources import (
    document_category_for,
    load_library,
    resolve_links,
    sources_for,
)

SEEDS = Path(__file__).resolve().parents[2] / "seeds" / "data"
TASK_CATEGORIES = {"admin", "finance", "housing", "health", "practical"}


def _destination_countries() -> set[str]:
    cities = json.loads((SEEDS / "destinations.json").read_text(encoding="utf-8"))
    profiles = json.loads((SEEDS / "destination_profiles.json").read_text(encoding="utf-8"))
    codes = {city["country_code"] for city in cities} | {p["country_code"] for p in profiles}
    return {code.upper() for code in codes if code} - {"FR"}


def test_every_source_is_complete_and_unique():
    library = load_library()
    ids = [source.id for source in library.sources]

    assert len(ids) == len(set(ids))
    for source in library.sources:
        assert set(source.labels) == set(SUPPORTED_LOCALES), source.id
        assert all(label.strip() for label in source.labels.values()), source.id
        assert source.url.startswith(("https://", "http://")), source.id
        assert set(source.categories) <= TASK_CATEGORIES, source.id
        assert set(source.mobility_types or ()) <= set(MOBILITY_TYPE_NAMES), source.id
        assert _unsafe_reason(source.id) is None, source.id
        assert "http" not in source.about, source.id


def test_every_scope_is_known():
    library = load_library()
    countries = {source.scope for source in library.sources} - {"ABROAD", "EU", "NON_EU"}

    assert countries <= _destination_countries()


def test_every_destination_country_has_its_own_sources():
    covered = {source.scope for source in load_library().sources}

    assert _destination_countries() <= covered


@pytest.mark.parametrize("mobility_type", list(MOBILITY_TYPE_NAMES))
def test_every_destination_gets_its_travel_advice(mobility_type):
    for code in _destination_countries():
        ids = {source.id for source in sources_for(code, mobility_type)}
        assert f"{code.lower()}-travel-advice" in ids, code


def test_an_eu_destination_gets_the_european_sources_only():
    ids = {source.id for source in sources_for("es", "erasmus")}

    assert {"fr-passport", "eu-health-cover", "fr-id-card", "es-eu-citizens"} <= ids
    assert not {"fr-intl-driving-permit", "us-esta", "pt-tax-number"} & ids


def test_a_destination_outside_the_eu_gets_the_non_eu_sources():
    ids = {source.id for source in sources_for("CA", "semestre")}

    assert {"fr-passport", "fr-intl-driving-permit", "ca-study-permit"} <= ids
    assert not {"eu-health-cover", "fr-id-card"} & ids


def test_sources_follow_the_mobility_type():
    internship = {source.id for source in sources_for("GB", "stage")}
    studies = {source.id for source in sources_for("GB", "semestre")}

    assert "gb-exchange-visa" in internship and "gb-exchange-visa" not in studies
    assert "gb-student-visa" in studies and "gb-student-visa" not in internship


def test_a_destination_in_france_gets_no_source():
    assert sources_for("FR", "stage") == []


def test_an_unknown_country_only_gets_the_sources_for_any_trip():
    scopes = {source.scope for source in sources_for(None, "erasmus")}

    assert scopes == {"ABROAD"}


def test_resolve_links_keeps_the_order_and_drops_repeats():
    allowed = sources_for("IE", "erasmus")

    links = resolve_links(["ie-study", "nope", "ie-study", "fr-cleiss"], allowed, "es")

    assert links == [
        {
            "label": "Education in Ireland (portal oficial)",
            "url": "https://www.educationinireland.com/",
        },
        {
            "label": "CLEISS: seguridad social francesa y estancias en el extranjero",
            "url": "https://www.cleiss.fr/",
        },
    ]
    assert resolve_links([], allowed, "fr") is None


def test_document_sources_point_to_identity_visa_or_insurance_documents():
    tagged = {s.id: s.document_category for s in load_library().sources if s.document_category}

    assert tagged["fr-passport"] == tagged["fr-id-card"] == "identity"
    assert (
        tagged["gb-student-visa"] == tagged["us-esta"] == tagged["ca-study-permit"] == "visa_admin"
    )
    assert tagged["fr-ameli-study-abroad"] == tagged["eu-health-cover"] == "insurance"
    assert "ie-travel-advice" not in tagged


def test_document_category_comes_from_the_first_tagged_source_of_the_destination():
    ireland = sources_for("IE", "erasmus")

    assert document_category_for(["ie-study", "fr-cleiss", "fr-passport"], ireland) == "insurance"
    assert document_category_for(["ie-travel-advice", "ie-study"], ireland) is None
    assert document_category_for(["us-esta"], ireland) is None
    assert document_category_for(["us-esta"], sources_for("US", "stage")) == "visa_admin"
    assert document_category_for([], ireland) is None
