"""Checklist tasks follow the content language: templates, translations of the French AI checklist, edits kept."""

import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from src.app.models.ai_content import AIContent
from src.app.services import ai_content_service
from src.app.services.ai.prompts.checklist import CHECKLIST_PROMPT_VERSION

from tests.db.ai_fakes import FakeRouter, translated_title
from tests.db.conftest import alembic, make_engine, run, truncate_all
from tests.db.factories import auth_headers, grant_premium, make_destination, make_user
from tests.unit.ai.fakes import checklist_data

DEPARTURE = date.today() + timedelta(days=200)
PT_ADVICE_FR = "Conseils aux voyageurs pour le Portugal (France Diplomatie)"
PT_ADVICE_EN = "French travel advice for Portugal (France Diplomatie)"


@pytest.fixture
def scheduled(monkeypatch):
    calls = []

    async def ignore(**_):
        return None

    async def record(lock, start):
        calls.append(lock)

    monkeypatch.setattr(ai_content_service, "schedule_generation", ignore)
    monkeypatch.setattr(ai_content_service, "_run_once", record)
    return calls


@pytest.fixture
def router(monkeypatch):
    fake = FakeRouter()
    monkeypatch.setattr(ai_content_service.settings, "AI_ENABLED", True)
    monkeypatch.setattr(ai_content_service, "get_router", lambda: fake)
    return fake


async def _student(db, *, premium=True):
    student = await make_user(db)
    grant = await grant_premium(db, student) if premium else None
    destination = await make_destination(db, city="Lisbonne", country="Portugal", country_code="PT")
    await db.commit()
    return student, destination, grant


async def _store_checklist(db, destination, locale="fr", title_prefix="Prepare"):
    data = checklist_data(20)
    for task in data["tasks"]:
        task["title"] = task["title"].replace("Prepare", title_prefix)
    data["tasks"][0]["source_ids"] = ["pt-travel-advice"]
    return await ai_content_service.store_content(
        db,
        kind="checklist",
        destination_id=destination.id,
        locale=locale,
        mobility_type="erasmus",
        prompt_version=CHECKLIST_PROMPT_VERSION,
        payload=data,
        provider="groq",
        model="small",
    )


async def _create(api, student, destination, locale="fr") -> str:
    response = await api.post(
        "/mobilities",
        params={"locale": locale},
        json={
            "destinationId": str(destination.id),
            "type": "erasmus",
            "departureDate": DEPARTURE.isoformat(),
        },
        headers=auth_headers(student),
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]["id"]


async def _tasks(api, student, mobility_id, locale, path="tasks") -> dict[str, dict]:
    response = await api.get(
        f"/mobilities/{mobility_id}/{path}",
        params={"locale": locale},
        headers=auth_headers(student),
    )
    assert response.status_code == 200, response.text
    return {task["title"]: task for task in response.json()["data"]}


def _translations(router) -> list:
    return [request for request, _ in router.calls if request.kind == "checklist_translation"]


async def _translation_count(db) -> int:
    return await db.scalar(
        select(func.count()).select_from(AIContent).where(AIContent.source_id.is_not(None))
    )


async def test_template_tasks_follow_the_language(api, db, scheduled):
    student, destination, _ = await _student(db, premium=False)
    mobility_id = await _create(api, student, destination)
    french = await _tasks(api, student, mobility_id, "fr")
    done = french["Trouver un logement"]["id"]
    await api.patch(f"/tasks/{done}/complete", headers=auth_headers(student))

    english = await _tasks(api, student, mobility_id, "en-GB")

    assert "Find accommodation" in english and "Trouver un logement" not in english
    assert english["Find accommodation"]["id"] == done
    assert english["Find accommodation"]["isCompleted"] is True
    assert len(english) == len(french)
    timeline = await _tasks(api, student, mobility_id, "es", path="timeline")
    assert "Encuentra alojamiento" in timeline
    progress = await api.get(
        f"/mobilities/{mobility_id}/progress",
        params={"locale": "en-GB"},
        headers=auth_headers(student),
    )
    next_titles = {task["title"] for task in progress.json()["data"]["nextTasks"]}
    assert next_titles and next_titles <= set(english)
    assert "Trouver un logement" in await _tasks(api, student, mobility_id, "fr")


async def test_edited_tasks_keep_their_text(api, db, scheduled):
    student, destination, _ = await _student(db, premium=False)
    mobility_id = await _create(api, student, destination)
    french = await _tasks(api, student, mobility_id, "fr")
    renamed = french["Trouver un logement"]["id"]
    described = french["Préparer ses bagages"]["id"]
    await api.patch(
        f"/tasks/{renamed}", json={"title": "Logement à Lisbonne"}, headers=auth_headers(student)
    )
    await api.patch(
        f"/tasks/{described}", json={"description": "Valise cabine"}, headers=auth_headers(student)
    )

    english = {
        task["id"]: task for task in (await _tasks(api, student, mobility_id, "en-GB")).values()
    }

    assert english[renamed]["title"] == "Logement à Lisbonne"
    assert english[described]["title"] == "Préparer ses bagages"
    assert english[described]["description"] == "Valise cabine"


async def test_unchanged_fields_keep_the_reference(api, db, scheduled):
    student, destination, _ = await _student(db, premium=False)
    mobility_id = await _create(api, student, destination)
    task = (await _tasks(api, student, mobility_id, "fr"))["Trouver un logement"]
    await api.patch(
        f"/tasks/{task['id']}",
        json={"title": task["title"], "priority": 3},
        headers=auth_headers(student),
    )

    assert "Find accommodation" in await _tasks(api, student, mobility_id, "en-GB")


async def test_ai_tasks_are_translated_once_and_cached(api, db, scheduled, router):
    student, destination, _ = await _student(db)
    await _store_checklist(db, destination)
    mobility_id = await _create(api, student, destination)
    french = await _tasks(api, student, mobility_id, "fr")
    await api.patch(
        f"/tasks/{french['Prepare step 3']['id']}/complete", headers=auth_headers(student)
    )

    english = await _tasks(api, student, mobility_id, "en-GB")

    first = english[translated_title("Prepare step 0", "British English")]
    assert first["source"] == "ai"
    assert first["links"][0]["label"] == PT_ADVICE_EN
    assert english[translated_title("Prepare step 3", "British English")]["isCompleted"] is True
    assert len(english) == 20
    assert len(_translations(router)) == 1
    request = _translations(router)[0]
    assert "Lisbonne" not in request.user and "pt-travel-advice" not in request.user
    assert await _translation_count(db) == 1

    other, _, _ = await _student(db)
    other_mobility = await _create(api, other, destination)
    assert translated_title("Prepare step 0", "British English") in await _tasks(
        api, other, other_mobility, "en-GB"
    )
    back = await _tasks(api, student, mobility_id, "fr")
    assert back["Prepare step 0"]["links"][0]["label"] == PT_ADVICE_FR
    assert len(_translations(router)) == 1
    assert scheduled == []


async def test_failed_translation_keeps_the_text_and_retries_later(api, db, scheduled, router):
    student, destination, _ = await _student(db)
    source = await _store_checklist(db, destination)
    mobility_id = await _create(api, student, destination)
    router.always_fail = True

    english = await _tasks(api, student, mobility_id, "en-GB")

    assert "Prepare step 0" in english
    assert scheduled == [f"ai:lock:translation:{source.id}:en-GB"]
    assert await _translation_count(db) == 0


async def test_without_premium_only_cached_translations_are_used(api, db, scheduled, router):
    student, destination, grant = await _student(db)
    await _store_checklist(db, destination)
    mobility_id = await _create(api, student, destination)
    grant.revoked_at = datetime.now(UTC)
    await db.commit()

    assert "Prepare step 0" in await _tasks(api, student, mobility_id, "es")
    assert _translations(router) == []

    other, _, _ = await _student(db)
    await _tasks(api, other, await _create(api, other, destination), "es")
    assert translated_title("Prepare step 0", "Spanish (Spain)") in await _tasks(
        api, student, mobility_id, "es"
    )
    assert len(_translations(router)) == 1


async def test_a_regenerated_checklist_no_longer_rewrites_older_tasks(api, db, scheduled, router):
    student, destination, _ = await _student(db)
    await _store_checklist(db, destination)
    mobility_id = await _create(api, student, destination)
    await _tasks(api, student, mobility_id, "en-GB")
    assert await _translation_count(db) == 1

    await _store_checklist(db, destination, title_prefix="Renewed")

    assert await _translation_count(db) == 0
    tasks = await _tasks(api, student, mobility_id, "fr")
    assert translated_title("Prepare step 0", "British English") in tasks
    assert len(_translations(router)) == 1


@pytest.fixture
async def background_sessions(monkeypatch):
    engine = make_engine()
    monkeypatch.setattr(
        ai_content_service, "AsyncSessionLocal", async_sessionmaker(engine, expire_on_commit=False)
    )
    yield
    await engine.dispose()


async def test_background_translation(db, router, background_sessions):
    _, destination, _ = await _student(db)
    source = await _store_checklist(db, destination)

    translated = await ai_content_service.translate_in_background(
        reference_id=source.id, locale="es"
    )
    again = await ai_content_service.translate_in_background(reference_id=source.id, locale="es")

    first = translated.payload["tasks"][0]
    assert first["title"] == translated_title("Prepare step 0", "Spanish (Spain)")
    assert first["source_ids"] == ["pt-travel-advice"]
    assert translated.source_id == source.id
    assert again.id == translated.id
    assert len(_translations(router)) == 1
    missing = await ai_content_service.translate_in_background(
        reference_id=destination.id, locale="es"
    )
    assert missing is None
    router.always_fail = True
    assert (
        await ai_content_service.translate_in_background(reference_id=source.id, locale="en-GB")
        is None
    )


async def _column_and_table() -> tuple[bool, bool]:
    engine = make_engine()
    try:
        async with engine.connect() as conn:
            column = await conn.scalar(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'tasks' AND column_name = 'content_ref'"
                )
            )
            table = await conn.scalar(text("SELECT to_regclass('ai_content_translations')"))
            return column is not None, table is not None
    finally:
        await engine.dispose()


async def test_a_failed_translation_is_scheduled_once(db, router, fake_cache, monkeypatch):
    calls = []

    async def fake_translation(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(ai_content_service, "translate_in_background", fake_translation)
    student, destination, _ = await _student(db)
    source = await _store_checklist(db, destination)
    router.always_fail = True

    for _ in range(2):
        result = await ai_content_service.translate_now(
            db, source, "es", budget_s=1.0, user_id=student.id
        )
        assert result is None
    await asyncio.gather(*list(ai_content_service._background_tasks))

    assert calls == [{"reference_id": source.id, "locale": "es"}]


def test_migration_round_trip():
    run(truncate_all())
    try:
        assert run(_column_and_table()) == (True, False)
        alembic("downgrade", "c0d1e2f3a4b5")
        assert run(_column_and_table()) == (True, True)
        alembic("downgrade", "a8b9c0d1e2f3")
        assert run(_column_and_table()) == (False, False)
    finally:
        alembic("upgrade", "head")
    assert run(_column_and_table()) == (True, False)
