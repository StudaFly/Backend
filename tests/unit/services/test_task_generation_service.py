"""
Unit tests for task_generation_service.py (parcours generation).
Templates are the real JSON file; the DB session and the AI content service are mocked.
"""

import uuid
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from src.app.core.locale import SUPPORTED_LOCALES
from src.app.services import task_generation_service as svc

from tests.unit.ai.fakes import checklist_data

MOBILITY_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
TODAY = date(2026, 9, 30)
DEPARTURE = date(2027, 6, 1)


def _titles(tasks):
    return {t.title for t in tasks}


def _build(
    mobility_type="erasmus", country="Espagne", departure=DEPARTURE, today=TODAY, locale="fr"
):
    return svc.build_template_tasks(
        MOBILITY_ID, mobility_type, departure, country, today=today, locale=locale
    )


def _mobility(mobility_type="erasmus"):
    return SimpleNamespace(
        id=MOBILITY_ID, user_id=USER_ID, type=mobility_type, departure_date=DEPARTURE
    )


def _destination(country="Espagne"):
    return SimpleNamespace(city="Barcelone", country=country)


def test_template_file_is_consistent():
    data = svc.load_templates()
    valid_types = {"erasmus", "stage", "semestre", "double_diplome"}
    assert len(data["tasks"]) == 30
    for task in data["tasks"]:
        for field in ("title", "description"):
            assert set(task[field]) == set(SUPPORTED_LOCALES)
            assert all(text.strip() for text in task[field].values())
        assert task["category"] in svc.VALID_CATEGORIES
        assert task["priority"] in (1, 2, 3)
        assert isinstance(task["days_before_departure"], int)
        assert set(task.get("mobility_types", [])) <= valid_types
        assert task.get("zone") in (None, "eu", "non_eu")


@pytest.mark.parametrize("mobility_type", ["erasmus", "stage", "semestre", "double_diplome"])
def test_every_mobility_type_gets_a_base_parcours(mobility_type):
    tasks = _build(mobility_type)
    assert 15 <= len(tasks) <= 22
    assert all(t.mobility_id == MOBILITY_ID and t.is_completed is False for t in tasks)
    assert {t.category for t in tasks} <= svc.VALID_CATEGORIES


def test_tasks_are_adapted_to_mobility_type():
    erasmus = _titles(_build("erasmus"))
    stage = _titles(_build("stage"))
    assert "Signer le contrat pédagogique (Learning Agreement)" in erasmus
    assert "Signer le contrat pédagogique (Learning Agreement)" not in stage
    assert "Signer la convention de stage" in stage
    assert "Signer la convention de stage" not in erasmus


def test_tasks_are_adapted_to_destination_zone():
    eu = _titles(_build(country="Espagne"))
    non_eu = _titles(_build(country="Canada"))
    ceam = "Demander la carte européenne d'assurance maladie (CEAM)"
    visa = "Déposer la demande de visa"
    assert ceam in eu and visa not in eu
    assert visa in non_eu and ceam not in non_eu


def test_deadlines_are_computed_from_departure_date():
    tasks = {t.title: t for t in _build()}
    passport = tasks["Vérifier la validité du passeport ou de la carte d'identité"]
    arrival = tasks["Accomplir les formalités d'arrivée"]
    assert passport.deadline == date(2027, 1, 2)
    assert arrival.deadline == date(2027, 6, 8)


def test_compute_deadline_regular_case():
    assert svc.compute_deadline(date(2027, 6, 1), 30, TODAY) == date(2027, 5, 2)


def test_compute_deadline_late_signup_is_due_today():
    assert svc.compute_deadline(date(2026, 10, 30), 90, TODAY) == TODAY


def test_compute_deadline_after_arrival_is_not_clamped():
    assert svc.compute_deadline(date(2026, 10, 30), -7, TODAY) == date(2026, 11, 6)


def test_compute_deadline_past_departure_is_not_clamped():
    assert svc.compute_deadline(date(2026, 1, 1), 30, TODAY) == date(2025, 12, 2)


@pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
def test_templates_are_available_in_every_locale(locale):
    french = _build(locale="fr")
    translated = _build(locale=locale)
    assert len(translated) == len(french)
    assert [t.category for t in translated] == [t.category for t in french]
    assert [t.deadline for t in translated] == [t.deadline for t in french]
    assert all(t.title and t.description for t in translated)


def test_default_locale_is_french():
    tasks = svc.build_template_tasks(MOBILITY_ID, "erasmus", DEPARTURE, "Espagne", today=TODAY)
    assert "Trouver un logement" in _titles(tasks)


def test_english_templates():
    assert "Find accommodation" in _titles(_build(locale="en-GB"))


def _content(payload):
    return SimpleNamespace(id=uuid.uuid4(), payload=payload)


def _stored(content):
    return patch.object(
        svc.ai_content_service, "get_or_generate", new_callable=AsyncMock, return_value=content
    )


@pytest.mark.asyncio
async def test_build_tasks_falls_back_to_templates_in_the_requested_locale():
    db = AsyncMock()
    with _stored(None) as get_or_generate:
        tasks = await svc.build_tasks(
            db, _mobility("stage"), _destination(), locale="es", user_id=USER_ID
        )

    assert "Encuentra alojamiento" in _titles(tasks)
    get_or_generate.assert_awaited_once_with(
        db,
        kind="checklist",
        destination=_destination(),
        locale="es",
        mobility_type="stage",
        budget_s=svc.settings.AI_SYNC_BUDGET_S,
        user_id=USER_ID,
    )


@pytest.mark.asyncio
async def test_build_tasks_defaults_to_french():
    with _stored(None):
        tasks = await svc.build_tasks(AsyncMock(), _mobility(), _destination())

    assert "Trouver un logement" in _titles(tasks)


@pytest.mark.asyncio
async def test_build_tasks_uses_the_stored_checklist():
    with _stored(_content(checklist_data(18))):
        tasks = await svc.build_tasks(AsyncMock(), _mobility(), _destination(), locale="en-GB")

    assert len(tasks) == 18
    first = tasks[1]
    assert (first.title, first.category, first.priority) == ("Prepare step 1", "finance", 2)
    assert first.description == "Do this carefully before you leave."
    assert first.deadline == date(2027, 5, 22)
    assert all(t.mobility_id == MOBILITY_ID and t.is_completed is False for t in tasks)


@pytest.mark.asyncio
async def test_build_tasks_ignores_a_stored_checklist_that_no_longer_matches_the_schema():
    with _stored(_content({"tasks": [{"title": "Old format"}]})):
        tasks = await svc.build_tasks(AsyncMock(), _mobility(), _destination())

    assert "Trouver un logement" in _titles(tasks)


def test_checklist_deadlines_follow_the_template_rule():
    payload = svc.ChecklistPayload.model_validate(checklist_data(20))
    late_departure = date(2026, 10, 30)

    tasks = svc.build_checklist_tasks(MOBILITY_ID, late_departure, payload, today=TODAY)

    assert tasks[0].deadline == late_departure
    assert tasks[2].deadline == date(2026, 10, 10)
    assert tasks[19].deadline == TODAY


@pytest.mark.asyncio
async def test_ensure_tasks_does_nothing_when_tasks_exist():
    mock_db = AsyncMock()
    mock_db.scalar.return_value = 12
    mock_db.add_all = MagicMock()
    mobility = _mobility()
    mobility.destination = _destination()

    await svc.ensure_tasks(mock_db, mobility)

    mock_db.add_all.assert_not_called()
    mock_db.commit.assert_not_called()


@pytest.mark.asyncio
async def test_ensure_tasks_generates_parcours_when_empty():
    mock_db = AsyncMock()
    mock_db.scalar.return_value = 0
    mock_db.add_all = MagicMock()
    mobility = _mobility()
    mobility.destination = _destination()

    with _stored(None) as get_or_generate:
        await svc.ensure_tasks(mock_db, mobility, locale="en-GB")

    assert get_or_generate.call_args.kwargs["locale"] == "en-GB"
    assert get_or_generate.call_args.kwargs["user_id"] == USER_ID
    added = mock_db.add_all.call_args.args[0]
    assert len(added) >= 15
    mock_db.commit.assert_awaited_once()
