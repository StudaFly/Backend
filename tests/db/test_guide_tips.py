"""Guide (curated + stored AI content), destination tips and the daily tip, over HTTP.

AI access is granted to every request here; the Premium gate is covered in test_ai_access.py.
"""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from src.app.core.dependencies import get_ai_access
from src.app.main import app
from src.app.services import ai_content_service, tips_service
from src.app.services.ai.prompts.guide import GUIDE_PROMPT_VERSION
from src.app.services.ai.prompts.tips import TIPS_PROMPT_VERSION

from tests.db.ai_fakes import store_ai_content
from tests.db.factories import auth_headers, make_destination, make_mobility, make_user
from tests.unit.ai.fakes import guide_data, tips_data

CURATED = {
    "overview": "Barcelone est une ville étudiante.",
    "housing": "Chercher un logement tôt.",
    "transport": "La T-Casual est pratique.",
    "tips": ["Apprendre quelques mots en catalan"],
    "useful_contacts": {"urgences": "112", "police": "091"},
    "useful_apps": ["TMB App"],
}

STEP = {"title": "Logement", "description": "Chercher tôt.", "timing": "-3 mois"}


@pytest.fixture(autouse=True)
def ai_access():
    app.dependency_overrides[get_ai_access] = lambda: True
    yield
    app.dependency_overrides.pop(get_ai_access, None)


async def _store(db, destination, kind, locale, payload):
    await store_ai_content(
        db, kind=kind, destination_id=destination.id, locale=locale, payload=payload
    )


async def _store_unlinked(db, destination, kind, locale, payload):
    await ai_content_service.store_content(
        db,
        kind=kind,
        destination_id=destination.id,
        locale=locale,
        mobility_type="",
        prompt_version={"guide": GUIDE_PROMPT_VERSION, "tips": TIPS_PROMPT_VERSION}[kind],
        payload=payload,
        provider="ollama",
        model="small",
    )


async def _guide(api, destination, **kwargs):
    response = await api.get(f"/destinations/{destination.id}/guide", **kwargs)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _sections(guide) -> dict[str, str]:
    return {s["key"]: s["content"] for s in guide["sections"]}


async def test_curated_guide_without_locale_is_unchanged(api, db):
    destination = await make_destination(db, city="Barcelone", guide_content=CURATED)
    await db.commit()

    guide = await _guide(api, destination)

    assert guide == {
        "destinationId": str(destination.id),
        "city": "Barcelone",
        "country": "Espagne",
        "locale": "fr",
        "source": "curated",
        "sections": [
            {
                "key": "overview",
                "title": "Présentation",
                "content": CURATED["overview"],
                "source": "curated",
            },
            {
                "key": "housing",
                "title": "Logement",
                "content": CURATED["housing"],
                "source": "curated",
            },
            {
                "key": "transport",
                "title": "Transports",
                "content": CURATED["transport"],
                "source": "curated",
            },
        ],
        "tips": CURATED["tips"],
        "keySteps": [],
        "keyStepsSource": None,
        "emergencyContacts": {"urgences": "112", "police": "091"},
        "usefulApps": ["TMB App"],
        "aiLocked": False,
    }


async def test_browser_language_does_not_change_the_guide(api, db):
    destination = await make_destination(db, guide_content=CURATED)
    await db.commit()
    await _store(db, destination, "guide", "fr", guide_data("IA"))
    await _store(db, destination, "guide", "en-GB", guide_data("English"))

    guide = await _guide(api, destination, headers={"Accept-Language": "en-GB,en;q=0.9"})

    assert guide["locale"] == "fr"
    assert "English" not in str(guide)


async def test_ai_fills_the_missing_french_sections(api, db):
    destination = await make_destination(db, guide_content={**CURATED, "key_steps": [STEP]})
    await db.commit()
    await _store(db, destination, "guide", "fr", guide_data("IA"))

    guide = await _guide(api, destination)

    assert guide["source"] == "mixed"
    assert [s["key"] for s in guide["sections"]] == [
        "overview",
        "housing",
        "transport",
        "health",
        "culture",
    ]
    sections = _sections(guide)
    assert sections["overview"] == CURATED["overview"]
    assert sections["health"] == "IA health content."
    assert guide["sections"][3]["title"] == "Santé"
    assert guide["keySteps"] == [STEP]
    assert {s["key"]: s["source"] for s in guide["sections"]} == {
        "overview": "curated",
        "housing": "curated",
        "transport": "curated",
        "health": "ai",
        "culture": "ai",
    }
    assert guide["keyStepsSource"] == "curated"


async def test_ai_completes_a_city_reduced_to_its_overview(api, db):
    destination = await make_destination(db, guide_content={"overview": "Porto, ville du Nord."})
    await db.commit()
    await _store(db, destination, "guide", "fr", guide_data("IA"))

    guide = await _guide(api, destination, params={"locale": "fr"})

    assert guide["source"] == "mixed"
    assert _sections(guide)["overview"] == "Porto, ville du Nord."
    assert _sections(guide)["housing"] == "IA housing content."
    assert [s["title"] for s in guide["keySteps"]] == ["IA step 0", "IA step 1", "IA step 2"]
    assert guide["keyStepsSource"] == "ai"
    assert guide["emergencyContacts"] == {}


async def test_ai_only_guide(api, db):
    destination = await make_destination(db, guide_content=None)
    await db.commit()
    await _store(db, destination, "guide", "fr", guide_data("IA"))

    guide = await _guide(api, destination)

    assert (guide["locale"], guide["source"]) == ("fr", "ai")
    assert len(guide["sections"]) == 5
    assert {s["source"] for s in guide["sections"]} == {"ai"}


async def test_spanish_guide_when_stored(api, db):
    destination = await make_destination(db, guide_content=CURATED)
    await db.commit()
    await _store(db, destination, "guide", "es", guide_data("ES"))

    guide = await _guide(api, destination, params={"locale": "es"})

    assert (guide["locale"], guide["source"]) == ("es", "ai")
    assert _sections(guide)["overview"] == "ES overview content."
    assert guide["sections"][1]["title"] == "Alojamiento"
    assert guide["tips"] == []
    assert guide["emergencyContacts"] == {"urgences": "112", "police": "091"}
    assert guide["usefulApps"] == ["TMB App"]


async def test_spanish_falls_back_to_french(api, db):
    destination = await make_destination(db, guide_content=CURATED)
    await db.commit()
    await _store(db, destination, "guide", "fr", guide_data("IA"))

    guide = await _guide(api, destination, params={"locale": "es"})

    assert (guide["locale"], guide["source"]) == ("fr", "mixed")
    assert _sections(guide)["overview"] == CURATED["overview"]
    assert guide["sections"][0]["title"] == "Présentation"


async def test_profile_language_is_used_without_parameter(api, db):
    student = await make_user(db, locale="en-GB")
    destination = await make_destination(db, guide_content=CURATED)
    await db.commit()
    await _store(db, destination, "guide", "en-GB", guide_data("EN"))

    guide = await _guide(api, destination, headers=auth_headers(student))

    assert (guide["locale"], guide["sections"][0]["title"]) == ("en-GB", "Overview")


async def test_emergency_contacts_never_come_from_the_ai(api, db):
    destination = await make_destination(db, guide_content={"overview": "Lisbonne."})
    other = await make_destination(db, guide_content={"overview": "Porto."})
    await db.commit()
    await _store(db, destination, "guide", "fr", guide_data("IA"))
    await ai_content_service.store_content(
        db,
        kind="guide",
        destination_id=other.id,
        locale="fr",
        mobility_type="",
        prompt_version=GUIDE_PROMPT_VERSION,
        payload={**guide_data("IA"), "useful_contacts": {"urgences": "999"}},
        provider="ollama",
        model="small",
    )

    completed = await _guide(api, destination)
    injected = await _guide(api, other)

    assert completed["source"] == "mixed"
    assert (completed["emergencyContacts"], completed["usefulApps"]) == ({}, [])
    assert injected["source"] == "curated"
    assert "999" not in str(injected)


async def test_guide_404_without_any_content(api, db):
    destination = await make_destination(db, guide_content=None)
    await db.commit()
    await _store_unlinked(db, destination, "guide", "es", guide_data("ES"))

    missing = await api.get(f"/destinations/{destination.id}/guide")
    unknown = await api.get(f"/destinations/{uuid.uuid4()}/guide")

    assert missing.status_code == 404
    assert unknown.status_code == 404


@pytest.mark.parametrize("locale", ["en-GB", "fr", "es"])
async def test_tips_in_each_language(api, db, locale):
    destination = await make_destination(db)
    await db.commit()
    for stored in ("fr", "en-GB", "es"):
        await _store(db, destination, "tips", stored, tips_data(stored))

    response = await api.get(f"/destinations/{destination.id}/tips", params={"locale": locale})

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["locale"] == locale
    assert data["saving"][0] == f"{locale} saving tip 0."
    assert data["cultural"][-1] == f"{locale} cultural tip 5."
    assert "daily" not in data


async def test_tips_are_empty_without_content_and_never_fall_back(api, db):
    destination = await make_destination(db)
    await db.commit()
    await _store(db, destination, "tips", "fr", tips_data("fr"))

    response = await api.get(f"/destinations/{destination.id}/tips?locale=es")

    assert response.status_code == 200
    assert response.json()["data"] == {
        "locale": "es",
        "saving": [],
        "cultural": [],
        "aiLocked": False,
    }


async def test_tips_unknown_destination(api, db):
    response = await api.get(f"/destinations/{uuid.uuid4()}/tips")

    assert response.status_code == 404


async def _daily_setup(db, **user_fields):
    student = await make_user(db, **user_fields)
    destination = await make_destination(db)
    mobility = await make_mobility(db, student, destination)
    await db.commit()
    return student, destination, mobility


async def _daily(api, student, mobility, **headers):
    response = await api.get(
        f"/mobilities/{mobility.id}/daily-tip", headers={**auth_headers(student), **headers}
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def test_daily_tip_is_stable_for_the_day(api, db):
    student, destination, mobility = await _daily_setup(db)
    await _store(db, destination, "tips", "fr", tips_data("fr"))

    first = await _daily(api, student, mobility)
    second = await _daily(api, student, mobility)

    assert first == second
    assert first["locale"] == "fr"
    assert first["tip"] in tips_data("fr")["daily"]


def test_daily_tip_rotates_and_depends_on_the_mobility():
    tips = tips_data("fr")["daily"]
    mobility = uuid.UUID(int=7)
    today = date(2026, 12, 4)
    offset = (today - date(1970, 1, 1)).days

    picks = [tips_service.pick_daily(tips, mobility, today + timedelta(days=d)) for d in range(3)]

    assert picks == [tips[(offset + 7 + d) % 20] for d in range(3)]
    assert len(set(picks)) == 3
    assert tips_service.pick_daily(tips, uuid.UUID(int=8), today) != picks[0]


async def test_daily_tip_matches_the_rule(api, db):
    student, destination, mobility = await _daily_setup(db)
    await _store(db, destination, "tips", "fr", tips_data("fr"))
    other = await make_mobility(db, student, destination)
    await db.commit()

    data = await _daily(api, student, mobility)
    other_data = await _daily(api, student, other)

    today = datetime.now(UTC).date()
    daily = tips_data("fr")["daily"]
    assert data["tip"] == tips_service.pick_daily(daily, mobility.id, today)
    assert other_data["tip"] == tips_service.pick_daily(daily, other.id, today)


async def test_daily_tip_language_from_query_then_profile(api, db):
    student, destination, mobility = await _daily_setup(db, locale="es")
    await _store(db, destination, "tips", "es", tips_data("es"))
    await _store(db, destination, "tips", "en-GB", tips_data("en-GB"))
    await db.commit()

    from_profile = await _daily(api, student, mobility, **{"Accept-Language": "en-GB"})
    response = await api.get(
        f"/mobilities/{mobility.id}/daily-tip",
        params={"locale": "en-GB"},
        headers=auth_headers(student),
    )

    assert from_profile["locale"] == "es"
    assert from_profile["tip"].startswith("es daily tip")
    assert response.json()["data"]["tip"].startswith("en-GB daily tip")


async def test_daily_tip_ignores_the_browser_language(api, db):
    student, destination, mobility = await _daily_setup(db)
    await _store(db, destination, "tips", "fr", tips_data("fr"))
    await _store(db, destination, "tips", "en-GB", tips_data("en-GB"))

    data = await _daily(api, student, mobility, **{"Accept-Language": "en-GB"})

    assert data["locale"] == "fr"
    assert data["tip"].startswith("fr daily tip")


async def test_daily_tip_is_null_without_content(api, db):
    student, _, mobility = await _daily_setup(db)

    assert await _daily(api, student, mobility) == {"locale": "fr", "tip": None, "aiLocked": False}


async def test_daily_tip_is_private(api, db):
    student, _, mobility = await _daily_setup(db)
    intruder = await make_user(db)
    await db.commit()

    foreign = await api.get(f"/mobilities/{mobility.id}/daily-tip", headers=auth_headers(intruder))
    anonymous = await api.get(f"/mobilities/{mobility.id}/daily-tip")

    assert foreign.status_code == 404
    assert anonymous.status_code == 401


async def test_has_guide_counts_a_stored_french_ai_guide(api, db):
    curated = await make_destination(db, guide_content=CURATED)
    french_ai = await make_destination(db, guide_content=None)
    spanish_ai = await make_destination(db, guide_content=None)
    nothing = await make_destination(db, guide_content=None)
    await db.commit()
    await _store(db, french_ai, "guide", "fr", guide_data("IA"))
    await _store_unlinked(db, spanish_ai, "guide", "es", guide_data("ES"))

    flags = {}
    for name, destination in [
        ("curated", curated),
        ("french_ai", french_ai),
        ("spanish_ai", spanish_ai),
        ("nothing", nothing),
    ]:
        response = await api.get(f"/destinations/{destination.id}")
        flags[name] = response.json()["data"]["hasGuide"]

    assert flags == {"curated": True, "french_ai": True, "spanish_ai": False, "nothing": False}
