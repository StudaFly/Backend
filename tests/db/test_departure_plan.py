"""`GET /mobilities/{id}/departure-plan`: stored AI plan or generic plan, due times, ids, access."""

from datetime import UTC, date, datetime, time, timedelta

import pytest
from src.app.services import ai_content_service
from src.app.services.ai.prompts.departure_plan import DEPARTURE_PLAN_PROMPT_VERSION

from tests.db.ai_fakes import FakeRouter
from tests.db.factories import auth_headers, make_destination, make_mobility, make_user
from tests.unit.ai.fakes import departure_plan_data

DEPARTURE = date.today() + timedelta(days=2)


async def _setup(db, **user_fields):
    student = await make_user(db, **user_fields)
    destination = await make_destination(db, city="Lisbonne", country="Portugal", country_code="PT")
    mobility = await make_mobility(db, student, destination)
    mobility.departure_date = DEPARTURE
    await db.commit()
    return student, destination, mobility


async def _store(db, destination, *, locale="fr", mobility_type="erasmus", payload=None):
    await ai_content_service.store_content(
        db,
        kind="departure_plan",
        destination_id=destination.id,
        locale=locale,
        mobility_type=mobility_type,
        prompt_version=DEPARTURE_PLAN_PROMPT_VERSION,
        payload=payload or departure_plan_data(),
        provider="mistral",
        model="small",
    )


async def _plan(api, student, mobility, locale=None, headers=None):
    response = await api.get(
        f"/mobilities/{mobility.id}/departure-plan",
        params={"locale": locale} if locale else None,
        headers={**auth_headers(student), **(headers or {})},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _due(hours: int) -> str:
    moment = datetime.combine(DEPARTURE, time(12, 0), tzinfo=UTC)
    return (moment - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")


async def test_stored_ai_plan(api, db):
    student, destination, mobility = await _setup(db)
    await _store(db, destination)

    plan = await _plan(api, student, mobility)

    assert (plan["source"], plan["locale"]) == ("ai", "fr")
    assert plan["departureDate"] == DEPARTURE.isoformat()
    assert datetime.fromisoformat(plan["departureAt"]) == datetime.fromisoformat(_due(0))
    assert len(plan["steps"]) == 10
    step = plan["steps"][2]
    assert set(step) == {
        "id",
        "title",
        "description",
        "category",
        "hoursBeforeDeparture",
        "dueAt",
    }
    assert (step["title"], step["hoursBeforeDeparture"]) == ("AI departure step 2", 38)
    assert datetime.fromisoformat(step["dueAt"]) == datetime.fromisoformat(_due(38))


async def test_generic_plan_without_stored_content(api, db):
    student, _, mobility = await _setup(db)

    plan = await _plan(api, student, mobility)

    assert (plan["source"], plan["locale"]) == ("template", "fr")
    assert 10 <= len(plan["steps"]) <= 14
    assert plan["steps"][0]["title"] == "Vérifie ton billet et l'heure de départ"
    assert datetime.fromisoformat(plan["steps"][0]["dueAt"]) == datetime.fromisoformat(_due(48))
    assert plan["steps"][-1]["hoursBeforeDeparture"] == 0


async def test_steps_are_sorted_by_due_time(api, db):
    student, destination, mobility = await _setup(db)
    data = departure_plan_data()
    data["steps"].reverse()
    await _store(db, destination, payload=data)

    plan = await _plan(api, student, mobility)

    due = [datetime.fromisoformat(step["dueAt"]) for step in plan["steps"]]
    assert due == sorted(due)
    assert plan["steps"][0]["title"] == "AI departure step 0"


async def test_a_language_without_stored_content_gets_the_generic_plan(api, db):
    student, destination, mobility = await _setup(db)
    await _store(db, destination, locale="en-GB")

    plan = await _plan(api, student, mobility, "es")

    assert (plan["source"], plan["locale"]) == ("template", "es")
    assert plan["steps"][0]["title"] == "Comprueba tu billete y la hora de salida"


async def test_content_of_another_mobility_type_is_not_used(api, db):
    student, destination, mobility = await _setup(db)
    await _store(db, destination, mobility_type="stage")

    assert (await _plan(api, student, mobility))["source"] == "template"


async def test_invalid_stored_content_falls_back_to_the_generic_plan(api, db):
    student, destination, mobility = await _setup(db)
    await _store(db, destination, payload={"steps": []})

    assert (await _plan(api, student, mobility))["source"] == "template"


async def test_language_from_query_then_profile_and_never_the_browser(api, db):
    student, _, mobility = await _setup(db, locale="en-GB")

    from_profile = await _plan(api, student, mobility, headers={"Accept-Language": "es"})
    from_query = await _plan(api, student, mobility, "es")

    assert from_profile["locale"] == "en-GB"
    assert from_query["locale"] == "es"


async def test_step_ids_are_stable_between_calls_and_languages(api, db):
    student, _, mobility = await _setup(db)

    first = await _plan(api, student, mobility, "fr")
    again = await _plan(api, student, mobility, "fr")
    english = await _plan(api, student, mobility, "en-GB")

    ids = [step["id"] for step in first["steps"]]
    assert ids == [step["id"] for step in again["steps"]]
    assert ids == [step["id"] for step in english["steps"]]
    assert len(set(ids)) == len(ids)


async def test_ai_step_ids_are_stable_between_calls(api, db):
    student, destination, mobility = await _setup(db)
    await _store(db, destination)

    first = await _plan(api, student, mobility)
    again = await _plan(api, student, mobility)

    assert [s["id"] for s in first["steps"]] == [s["id"] for s in again["steps"]]


@pytest.fixture
def ai_on(monkeypatch):
    monkeypatch.setattr(ai_content_service.settings, "AI_ENABLED", True)
    router = FakeRouter()
    monkeypatch.setattr(ai_content_service, "get_router", lambda: router)
    return router


async def test_the_route_never_calls_the_ai(api, db, ai_on, monkeypatch):
    scheduled = []

    async def record(**kwargs):
        scheduled.append(kwargs)

    monkeypatch.setattr(ai_content_service, "schedule_generation", record)
    student, _, mobility = await _setup(db)

    plan = await _plan(api, student, mobility)

    assert plan["source"] == "template"
    assert ai_on.calls == []
    assert scheduled == []


async def test_another_students_mobility_is_not_found(api, db):
    _, _, mobility = await _setup(db)
    intruder = await make_user(db)
    await db.commit()

    response = await api.get(
        f"/mobilities/{mobility.id}/departure-plan", headers=auth_headers(intruder)
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


async def test_a_token_is_required(api, db):
    _, _, mobility = await _setup(db)

    response = await api.get(f"/mobilities/{mobility.id}/departure-plan")

    assert response.status_code == 401
