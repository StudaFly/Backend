"""`POST /mobilities` builds the checklist from stored AI content, the AI or the templates."""

import asyncio
import time
from datetime import date, timedelta

import pytest
from sqlalchemy import select
from src.app.models.task import Task
from src.app.services import ai_content_service, cache_service
from src.app.services.ai.errors import AITimeout
from src.app.services.ai.router import AIRouter

from tests.db.ai_fakes import FakeRouter, store_ai_content, translated_title
from tests.db.factories import (
    auth_headers,
    grant_premium,
    make_destination,
    make_mobility,
    make_user,
)
from tests.unit.ai.fakes import checklist_data

DEPARTURE = date.today() + timedelta(days=200)


@pytest.fixture
def scheduled(monkeypatch):
    calls = []

    async def record(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(ai_content_service, "schedule_generation", record)
    return calls


async def _setup(db, **user_fields):
    student = await make_user(db, **user_fields)
    await grant_premium(db, student)
    destination = await make_destination(db, city="Lisbonne", country="Portugal", country_code="PT")
    await db.commit()
    return student, destination


async def _create(api, student, destination, locale=None, departure=DEPARTURE, **body):
    response = await api.post(
        "/mobilities",
        params={"locale": locale} if locale else None,
        json={
            "destinationId": str(destination.id),
            "type": "erasmus",
            "departureDate": departure.isoformat(),
            **body,
        },
        headers=auth_headers(student),
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]["id"]


async def _tasks(api, student, mobility_id, locale=None) -> dict[str, dict]:
    response = await api.get(
        f"/mobilities/{mobility_id}/tasks",
        params={"locale": locale} if locale else None,
        headers=auth_headers(student),
    )
    assert response.status_code == 200
    return {t["title"]: t for t in response.json()["data"]}


async def test_stored_english_checklist(api, db, scheduled):
    student, destination = await _setup(db)
    await store_ai_content(
        db,
        kind="checklist",
        destination_id=destination.id,
        locale="en-GB",
        mobility_type="erasmus",
        payload=checklist_data(20),
    )

    mobility_id = await _create(api, student, destination, "en-GB")

    tasks = await _tasks(api, student, mobility_id, "en-GB")
    assert len(tasks) == 20
    step = tasks["Prepare step 3"]
    assert step["deadline"] == (DEPARTURE - timedelta(days=30)).isoformat()
    assert (step["priority"], step["category"]) == (1, "health")
    assert scheduled == []


async def test_templates_in_the_requested_language_when_ai_is_off(api, db, scheduled):
    student, destination = await _setup(db)

    mobility_id = await _create(api, student, destination, "es")

    tasks = await _tasks(api, student, mobility_id, "es")
    assert "Encuentra alojamiento" in tasks
    assert "Trouver un logement" not in tasks
    assert scheduled == []


async def test_templates_in_the_profile_language(api, db, scheduled):
    student, destination = await _setup(db, locale="en-GB")

    mobility_id = await _create(api, student, destination)

    assert "Find accommodation" in await _tasks(api, student, mobility_id)


async def test_the_browser_language_is_ignored(api, db, scheduled):
    student, destination = await _setup(db)

    response = await api.post(
        "/mobilities",
        json={
            "destinationId": str(destination.id),
            "type": "erasmus",
            "departureDate": DEPARTURE.isoformat(),
        },
        headers={**auth_headers(student), "Accept-Language": "en-GB,en;q=0.9"},
    )

    assert response.status_code == 201
    tasks = await _tasks(api, student, response.json()["data"]["id"])
    assert "Trouver un logement" in tasks


async def test_french_templates_by_default(api, db, scheduled):
    student, destination = await _setup(db)

    mobility_id = await _create(api, student, destination)

    assert "Trouver un logement" in await _tasks(api, student, mobility_id)


@pytest.fixture
def ai_on(monkeypatch):
    monkeypatch.setattr(ai_content_service.settings, "AI_ENABLED", True)


async def test_failing_ai_falls_back_to_templates(api, db, scheduled, ai_on, monkeypatch):
    router = FakeRouter(always_fail=True)
    monkeypatch.setattr(ai_content_service, "get_router", lambda: router)
    student, destination = await _setup(db)

    mobility_id = await _create(api, student, destination)

    assert "Trouver un logement" in await _tasks(api, student, mobility_id)
    assert len(router.calls) == 1
    assert scheduled == [
        {
            "kind": "checklist",
            "destination_id": destination.id,
            "locale": "fr",
            "mobility_type": "erasmus",
        }
    ]


async def test_generated_checklist_is_used_and_stored(api, db, scheduled, ai_on, monkeypatch):
    router = FakeRouter()
    monkeypatch.setattr(ai_content_service, "get_router", lambda: router)
    student, destination = await _setup(db)

    mobility_id = await _create(api, student, destination, "es")

    tasks = await _tasks(api, student, mobility_id, "es")
    assert translated_title("Prepare step 0", "Spanish (Spain)") in tasks
    stored = await ai_content_service.get_content(
        db, kind="checklist", destination_id=destination.id, locale="es", mobility_type="erasmus"
    )
    reference = await ai_content_service.reference_of(db, stored)
    assert reference.locale == "fr"
    assert reference.payload["tasks"][0]["title"] == "Prepare step 0"


async def test_prompt_holds_no_personal_data(api, db, scheduled, ai_on, monkeypatch):
    router = FakeRouter()
    monkeypatch.setattr(ai_content_service, "get_router", lambda: router)
    student, destination = await _setup(db, name="Lucas Martin", email="lucas.martin@example.com")

    mobility_id = await _create(api, student, destination, school="Polytech Lyon")

    request, _ = router.calls[0]
    sent = request.system + request.user
    assert "Lisbonne" in sent and "Portugal" in sent
    for private in (
        DEPARTURE.isoformat(),
        str(DEPARTURE.year),
        str(student.id),
        str(mobility_id),
        "Lucas",
        "lucas.martin",
        "Polytech",
    ):
        assert private not in sent


class SlowProvider:
    name = "slow"
    background_only = False
    timeout_s = 60

    async def generate(self, request, *, timeout_s):
        try:
            await asyncio.wait_for(asyncio.sleep(30), timeout_s)
        except TimeoutError:
            raise AITimeout("slow") from None


async def test_slow_ai_never_exceeds_the_sync_budget(
    api, db, scheduled, ai_on, monkeypatch, fake_cache
):
    router = AIRouter([SlowProvider()], cache=cache_service)
    monkeypatch.setattr(ai_content_service, "get_router", lambda: router)
    monkeypatch.setattr(ai_content_service.settings, "AI_SYNC_BUDGET_S", 1.5)
    student, destination = await _setup(db)

    started = time.monotonic()
    mobility_id = await _create(api, student, destination)
    elapsed = time.monotonic() - started

    assert elapsed < 1.5 + 1.5
    assert "Trouver un logement" in await _tasks(api, student, mobility_id)
    assert len(scheduled) == 1


async def test_a_late_signup_gets_overdue_deadlines_moved_to_today(api, db, scheduled):
    student, destination = await _setup(db)
    departure = date.today() + timedelta(days=10)

    mobility_id = await _create(api, student, destination, departure=departure)

    tasks = await _tasks(api, student, mobility_id)
    passport = tasks["Vérifier la validité du passeport ou de la carte d'identité"]
    assert passport["deadline"] == date.today().isoformat()
    assert tasks["Préparer ses bagages"]["deadline"] == (departure - timedelta(days=3)).isoformat()


async def test_an_empty_mobility_is_filled_in_the_request_language(api, db, scheduled):
    student, destination = await _setup(db)
    mobility = await make_mobility(db, student, destination)
    await db.commit()

    response = await api.get(
        f"/mobilities/{mobility.id}/timeline",
        params={"locale": "en-GB"},
        headers=auth_headers(student),
    )

    assert response.status_code == 200
    assert "Find accommodation" in {t["title"] for t in response.json()["data"]}


async def test_another_students_tasks_stay_hidden(api, db, scheduled):
    owner, destination = await _setup(db)
    intruder = await make_user(db)
    await db.commit()
    mobility_id = await _create(api, owner, destination)

    response = await api.get(f"/mobilities/{mobility_id}/tasks", headers=auth_headers(intruder))

    assert response.status_code == 404
    count = await db.scalar(select(Task.id).where(Task.mobility_id == mobility_id).limit(1))
    assert count is not None
