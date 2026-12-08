"""AI content is served to Premium accounts only; others get the content without AI."""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from src.app.models.task import Task
from src.app.services import ai_content_service
from src.app.services.ai.prompts.checklist import CHECKLIST_PROMPT_VERSION
from src.app.services.ai.prompts.departure_plan import DEPARTURE_PLAN_PROMPT_VERSION
from src.app.services.ai.prompts.guide import GUIDE_PROMPT_VERSION
from src.app.services.ai.prompts.tips import TIPS_PROMPT_VERSION

from tests.db.ai_fakes import FakeRouter, store_ai_content
from tests.db.factories import (
    auth_headers,
    grant_premium,
    make_contract,
    make_destination,
    make_enrollment,
    make_organization,
    make_user,
)
from tests.unit.ai.fakes import checklist_data, departure_plan_data, guide_data, tips_data

DEPARTURE = date.today() + timedelta(days=200)
CURATED = {"overview": "Lisbonne est lumineuse.", "housing": "Cherche tôt.", "transport": "Viva."}
VERSIONS = {
    "checklist": CHECKLIST_PROMPT_VERSION,
    "departure_plan": DEPARTURE_PLAN_PROMPT_VERSION,
    "guide": GUIDE_PROMPT_VERSION,
    "tips": TIPS_PROMPT_VERSION,
}


@pytest.fixture(autouse=True)
def scheduled(monkeypatch):
    calls = []

    async def record(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(ai_content_service, "schedule_generation", record)
    return calls


async def _store(db, destination, kind, payload, *, locale="fr", mobility_type=""):
    await store_ai_content(
        db,
        kind=kind,
        destination_id=destination.id,
        locale=locale,
        mobility_type=mobility_type,
        payload=payload,
    )


async def _lisbon(db, **fields):
    destination = await make_destination(
        db,
        city="Lisbonne",
        country="Portugal",
        country_code="PT",
        guide_content=fields.pop("guide_content", CURATED),
    )
    await db.commit()
    return destination


async def _student(db, *, premium: bool):
    student = await make_user(db)
    if premium:
        await grant_premium(db, student)
    await db.commit()
    return student


async def _create_mobility(api, student, destination) -> str:
    response = await api.post(
        "/mobilities",
        json={
            "destinationId": str(destination.id),
            "type": "erasmus",
            "departureDate": DEPARTURE.isoformat(),
        },
        headers=auth_headers(student),
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]["id"]


async def _get(api, path, student=None, **params):
    headers = auth_headers(student) if student else None
    response = await api.get(path, headers=headers, params=params or None)
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def _tasks(api, student, mobility_id) -> list[dict]:
    return await _get(api, f"/mobilities/{mobility_id}/tasks", student)


@pytest.mark.parametrize("premium", [False, None])
async def test_guide_without_premium_hides_the_ai_parts(api, db, premium):
    destination = await _lisbon(db)
    await _store(db, destination, "guide", guide_data())
    student = await _student(db, premium=False) if premium is False else None

    guide = await _get(api, f"/destinations/{destination.id}/guide", student)

    assert [s["key"] for s in guide["sections"]] == ["overview", "housing", "transport"]
    assert {s["source"] for s in guide["sections"]} == {"curated"}
    assert guide["keySteps"] == []
    assert (guide["source"], guide["aiLocked"]) == ("curated", True)


async def test_guide_with_premium_includes_the_ai_parts(api, db):
    destination = await _lisbon(db)
    await _store(db, destination, "guide", guide_data())
    student = await _student(db, premium=True)

    guide = await _get(api, f"/destinations/{destination.id}/guide", student)

    assert [s["key"] for s in guide["sections"]][-2:] == ["health", "culture"]
    assert (guide["source"], guide["keyStepsSource"], guide["aiLocked"]) == ("mixed", "ai", False)


async def test_a_free_account_asking_for_another_language_gets_the_curated_french_guide(api, db):
    destination = await _lisbon(db)
    await _store(db, destination, "guide", guide_data("EN"), locale="en-GB")
    student = await _student(db, premium=False)

    guide = await _get(api, f"/destinations/{destination.id}/guide", student, locale="en-GB")

    assert guide["locale"] == "fr"
    assert guide["sections"][0]["content"] == CURATED["overview"]
    assert guide["aiLocked"] is True


async def test_nothing_is_locked_when_there_is_no_ai_guide(api, db):
    destination = await _lisbon(db)
    student = await _student(db, premium=False)

    guide = await _get(api, f"/destinations/{destination.id}/guide", student)

    assert guide["aiLocked"] is False


async def test_an_ai_only_guide_is_locked_rather_than_missing(api, db):
    destination = await _lisbon(db, guide_content=None)
    await _store(db, destination, "guide", guide_data())

    guide = await _get(api, f"/destinations/{destination.id}/guide")

    assert (guide["sections"], guide["aiLocked"]) == ([], True)


@pytest.mark.parametrize("premium", [False, None])
async def test_tips_without_premium_are_empty_and_locked(api, db, premium):
    destination = await _lisbon(db)
    await _store(db, destination, "tips", tips_data())
    student = await _student(db, premium=False) if premium is False else None

    tips = await _get(api, f"/destinations/{destination.id}/tips", student)

    assert tips == {"locale": "fr", "saving": [], "cultural": [], "aiLocked": True}


async def test_tips_with_premium(api, db):
    destination = await _lisbon(db)
    await _store(db, destination, "tips", tips_data())
    student = await _student(db, premium=True)

    tips = await _get(api, f"/destinations/{destination.id}/tips", student)

    assert len(tips["saving"]) == 6
    assert tips["aiLocked"] is False


async def test_tips_are_not_locked_without_stored_tips(api, db):
    destination = await _lisbon(db)

    tips = await _get(api, f"/destinations/{destination.id}/tips")

    assert tips["aiLocked"] is False


@pytest.mark.parametrize(
    ("premium", "has_tip", "locked"), [(True, True, False), (False, False, True)]
)
async def test_daily_tip(api, db, premium, has_tip, locked):
    destination = await _lisbon(db)
    await _store(db, destination, "tips", tips_data())
    student = await _student(db, premium=premium)
    mobility_id = await _create_mobility(api, student, destination)

    tip = await _get(api, f"/mobilities/{mobility_id}/daily-tip", student)

    assert (tip["tip"] is not None, tip["aiLocked"]) == (has_tip, locked)


async def test_departure_plan_with_premium(api, db):
    destination = await _lisbon(db)
    await _store(db, destination, "departure_plan", departure_plan_data(), mobility_type="erasmus")
    student = await _student(db, premium=True)
    mobility_id = await _create_mobility(api, student, destination)

    plan = await _get(api, f"/mobilities/{mobility_id}/departure-plan", student)

    assert plan["source"] == "ai"


async def test_a_free_account_gets_template_tasks_without_any_ai_call(
    api, db, scheduled, monkeypatch
):
    monkeypatch.setattr(ai_content_service.settings, "AI_ENABLED", True)
    router = FakeRouter()
    monkeypatch.setattr(ai_content_service, "get_router", lambda: router)
    destination = await _lisbon(db)
    await _store(db, destination, "checklist", checklist_data(20), mobility_type="erasmus")
    student = await _student(db, premium=False)

    mobility_id = await _create_mobility(api, student, destination)

    assert {t["source"] for t in await _tasks(api, student, mobility_id)} == {"template"}
    assert router.calls == []
    assert scheduled == []


async def test_school_premium_unlocks_the_ai_checklist(api, db):
    destination = await _lisbon(db)
    await _store(db, destination, "checklist", checklist_data(20), mobility_type="erasmus")
    student = await _student(db, premium=False)
    organization = await make_organization(db)
    await make_contract(db, organization)
    await make_enrollment(db, organization, student)
    await db.commit()

    mobility_id = await _create_mobility(api, student, destination)

    assert {t["source"] for t in await _tasks(api, student, mobility_id)} == {"ai"}


async def test_an_expired_premium_no_longer_unlocks_the_ai(api, db):
    destination = await _lisbon(db)
    await _store(db, destination, "tips", tips_data())
    student = await make_user(db)
    await grant_premium(
        db,
        student,
        starts_at=datetime.now(UTC) - timedelta(days=30),
        ends_at=datetime.now(UTC) - timedelta(days=1),
    )
    await db.commit()

    tips = await _get(api, f"/destinations/{destination.id}/tips", student)

    assert tips["aiLocked"] is True


async def _free_mobility_then_premium(api, db) -> tuple:
    destination = await _lisbon(db)
    student = await _student(db, premium=False)
    mobility_id = await _create_mobility(api, student, destination)
    await grant_premium(db, student)
    await db.commit()
    return destination, student, mobility_id


async def _upgrade(api, student, mobility_id):
    return await api.post(
        f"/mobilities/{mobility_id}/tasks/ai-upgrade", headers=auth_headers(student)
    )


async def test_upgrade_replaces_only_the_open_template_tasks(api, db):
    destination, student, mobility_id = await _free_mobility_then_premium(api, db)
    await _store(db, destination, "checklist", checklist_data(20), mobility_type="erasmus")
    template = await _tasks(api, student, mobility_id)
    done, renamed = template[0], template[1]
    await api.patch(f"/tasks/{done['id']}/complete", headers=auth_headers(student))
    await api.patch(
        f"/tasks/{renamed['id']}", json={"title": "Mon titre"}, headers=auth_headers(student)
    )
    custom = await api.post(
        f"/mobilities/{mobility_id}/tasks",
        json={"title": "Appeler ma banque", "category": "finance"},
        headers=auth_headers(student),
    )

    response = await _upgrade(api, student, mobility_id)

    assert response.status_code == 200, response.text
    assert response.json()["data"] == {
        "status": "upgraded",
        "removed": len(template) - 2,
        "added": 20,
    }
    tasks = {t["id"]: t for t in await _tasks(api, student, mobility_id)}
    assert {done["id"], renamed["id"], custom.json()["data"]["id"]} <= tasks.keys()
    assert tasks[done["id"]]["isCompleted"] is True
    assert sorted(t["source"] for t in tasks.values()).count("ai") == 20
    step = next(t for t in tasks.values() if t["title"] == "Prepare step 3")
    assert step["deadline"] == (DEPARTURE - timedelta(days=30)).isoformat()


async def test_upgrade_twice_changes_nothing(api, db):
    destination, student, mobility_id = await _free_mobility_then_premium(api, db)
    await _store(db, destination, "checklist", checklist_data(20), mobility_type="erasmus")
    await _upgrade(api, student, mobility_id)

    second = await _upgrade(api, student, mobility_id)

    assert second.json()["data"] == {"status": "nothing_to_replace", "removed": 0, "added": 0}
    assert len(await _tasks(api, student, mobility_id)) == 20


async def test_upgrade_without_an_ai_checklist_keeps_the_tasks(api, db):
    _, student, mobility_id = await _free_mobility_then_premium(api, db)
    before = await _tasks(api, student, mobility_id)

    response = await _upgrade(api, student, mobility_id)

    assert response.json()["data"] == {"status": "unavailable", "removed": 0, "added": 0}
    assert await _tasks(api, student, mobility_id) == before


async def test_upgrade_requires_premium(api, db):
    destination = await _lisbon(db)
    student = await _student(db, premium=False)
    mobility_id = await _create_mobility(api, student, destination)

    response = await _upgrade(api, student, mobility_id)

    assert response.status_code == 403
    count = await db.scalar(select(Task.id).where(Task.mobility_id == mobility_id).limit(1))
    assert count is not None


async def test_upgrade_of_another_students_mobility_is_not_found(api, db):
    _, _, mobility_id = await _free_mobility_then_premium(api, db)
    intruder = await _student(db, premium=True)

    response = await _upgrade(api, intruder, mobility_id)

    assert response.status_code == 404
