"""`ai_content`: storage, lookup by prompt version, online generation, background generation."""

import asyncio
import logging
import uuid

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from src.app.models.ai_content import AIContent
from src.app.services import ai_content_service, cache_service
from src.app.services.ai.errors import AIInvalidOutput
from src.app.services.ai.prompts.checklist import CHECKLIST_PROMPT_VERSION
from src.app.services.ai.router import AIRouter

from tests.db.ai_fakes import FakeRouter
from tests.db.conftest import alembic, make_engine, run, truncate_all
from tests.db.factories import make_destination
from tests.unit.ai.fakes import checklist_data


def _store(db, destination, **overrides):
    values = {
        "kind": "checklist",
        "destination_id": destination.id,
        "locale": "fr",
        "mobility_type": "erasmus",
        "prompt_version": CHECKLIST_PROMPT_VERSION,
        "payload": checklist_data(),
        "provider": "mistral",
        "model": "small",
        **overrides,
    }
    return ai_content_service.store_content(db, **values)


async def _count(db) -> int:
    return await db.scalar(select(func.count(AIContent.id)))


async def test_store_inserts_then_upserts(db):
    destination = await make_destination(db)

    first = await _store(db, destination)
    second = await _store(db, destination, payload=checklist_data(18), provider="groq")

    assert second.id == first.id
    assert (second.provider, len(second.payload["tasks"])) == ("groq", 18)
    assert await _count(db) == 1


async def test_each_key_part_makes_a_new_row(db):
    destination = await make_destination(db)

    await _store(db, destination)
    await _store(db, destination, locale="es")
    await _store(db, destination, mobility_type="stage")
    await _store(db, destination, prompt_version=CHECKLIST_PROMPT_VERSION + 1)

    assert await _count(db) == 4


async def test_the_key_is_unique(db):
    destination = await make_destination(db)
    await _store(db, destination)
    row = {
        "kind": "checklist",
        "destination_id": destination.id,
        "locale": "fr",
        "mobility_type": "erasmus",
        "prompt_version": CHECKLIST_PROMPT_VERSION,
        "payload": {},
        "provider": "x",
        "model": "y",
    }
    db.add(AIContent(**row))

    with pytest.raises(IntegrityError):
        await db.flush()
    await db.rollback()


async def test_get_content_reads_the_current_prompt_version(db):
    destination = await make_destination(db)
    await _store(db, destination, prompt_version=CHECKLIST_PROMPT_VERSION - 1, provider="old")
    current = await _store(db, destination)

    found = await ai_content_service.get_content(
        db, kind="checklist", destination_id=destination.id, locale="fr", mobility_type="erasmus"
    )

    assert found.id == current.id


async def test_get_content_ignores_old_versions(db):
    destination = await make_destination(db)
    await _store(db, destination, prompt_version=CHECKLIST_PROMPT_VERSION - 1)

    found = await ai_content_service.get_content(
        db, kind="checklist", destination_id=destination.id, locale="fr", mobility_type="erasmus"
    )

    assert found is None


async def test_deleting_a_destination_deletes_its_content(db):
    destination = await make_destination(db)
    await _store(db, destination)

    await db.delete(destination)
    await db.commit()

    assert await _count(db) == 0


@pytest.fixture
def ai(monkeypatch, fake_cache):
    router = FakeRouter()
    scheduled = []

    async def record_schedule(**kwargs):
        scheduled.append(kwargs)

    monkeypatch.setattr(ai_content_service.settings, "AI_ENABLED", True)
    monkeypatch.setattr(ai_content_service.settings, "AI_USER_DAILY_LIMIT", 10)
    monkeypatch.setattr(ai_content_service.settings, "AI_GLOBAL_DAILY_LIMIT", 300)
    monkeypatch.setattr(ai_content_service, "get_router", lambda: router)
    monkeypatch.setattr(ai_content_service, "schedule_generation", record_schedule)
    router.scheduled = scheduled
    return router


def _get_or_generate(db, destination, **overrides):
    values = {
        "kind": "checklist",
        "destination": destination,
        "locale": "fr",
        "mobility_type": "erasmus",
        "budget_s": 8,
        **overrides,
    }
    return ai_content_service.get_or_generate(db, **values)


async def test_stored_content_is_returned_without_calling_the_ai(db, ai):
    destination = await make_destination(db)
    stored = await _store(db, destination)

    found = await _get_or_generate(db, destination)

    assert found.id == stored.id
    assert ai.calls == []


async def test_missing_content_is_generated_and_stored(db, ai):
    destination = await make_destination(db)

    content = await _get_or_generate(db, destination, locale="es", user_id=None)

    assert (content.provider, content.locale, content.mobility_type) == ("fake", "es", "erasmus")
    assert content.prompt_version == CHECKLIST_PROMPT_VERSION
    assert len(content.payload["tasks"]) == 20
    assert ai.calls[0][1] == 8
    assert await _count(db) == 1


async def test_ai_disabled_returns_nothing(db, ai, monkeypatch):
    monkeypatch.setattr(ai_content_service.settings, "AI_ENABLED", False)
    destination = await make_destination(db)

    assert await _get_or_generate(db, destination) is None
    assert ai.calls == [] and ai.scheduled == []


async def test_user_quota_exceeded(db, ai, monkeypatch):
    monkeypatch.setattr(ai_content_service.settings, "AI_USER_DAILY_LIMIT", 0)
    destination = await make_destination(db)

    assert await _get_or_generate(db, destination, user_id="user-1") is None
    assert ai.calls == [] and ai.scheduled == []


async def test_global_quota_exceeded(db, ai, monkeypatch):
    monkeypatch.setattr(ai_content_service.settings, "AI_GLOBAL_DAILY_LIMIT", 0)
    destination = await make_destination(db)

    assert await _get_or_generate(db, destination) is None
    assert ai.calls == [] and ai.scheduled == []


async def test_unavailable_ai_schedules_a_background_generation(db, ai):
    ai.always_fail = True
    destination = await make_destination(db)

    assert await _get_or_generate(db, destination, locale="en-GB") is None

    assert ai.scheduled == [
        {
            "kind": "checklist",
            "destination_id": destination.id,
            "locale": "en-GB",
            "mobility_type": "erasmus",
        }
    ]
    assert await _count(db) == 0


class InvalidProvider:
    name = "invalid"
    background_only = False
    timeout_s = 5

    def __init__(self):
        self.calls = 0

    async def generate(self, request, *, timeout_s):
        self.calls += 1
        raise AIInvalidOutput("schema")


async def test_invalid_content_is_never_stored(db, ai, monkeypatch):
    provider = InvalidProvider()
    router = AIRouter([provider], cache=cache_service)
    monkeypatch.setattr(ai_content_service, "get_router", lambda: router)
    destination = await make_destination(db)

    assert await _get_or_generate(db, destination) is None
    assert provider.calls == 2
    assert await _count(db) == 0


@pytest.fixture
async def background_sessions(monkeypatch):
    engine = make_engine()
    monkeypatch.setattr(
        ai_content_service, "AsyncSessionLocal", async_sessionmaker(engine, expire_on_commit=False)
    )
    yield
    await engine.dispose()


async def test_background_generation_uses_its_own_session(db, ai, background_sessions):
    destination = await make_destination(db)
    await db.commit()

    content = await ai_content_service.generate_in_background(
        kind="checklist", destination_id=destination.id, locale="fr", mobility_type="stage"
    )

    assert content.mobility_type == "stage"
    assert ai.calls[0][1] is None
    assert await _count(db) == 1


async def test_background_generation_skips_existing_content(db, ai, background_sessions):
    destination = await make_destination(db)
    stored = await _store(db, destination)

    content = await ai_content_service.generate_in_background(
        kind="checklist", destination_id=destination.id, locale="fr", mobility_type="erasmus"
    )

    assert content.id == stored.id
    assert ai.calls == []


async def test_background_failures_are_logged_not_raised(
    db, ai, background_sessions, caplog, monkeypatch
):
    ai.always_fail = True
    destination = await make_destination(db)
    await db.commit()
    monkeypatch.setattr(ai_content_service.logger, "disabled", False)

    with caplog.at_level(logging.WARNING):
        content = await ai_content_service.generate_in_background(
            kind="checklist", destination_id=destination.id, locale="fr", mobility_type="erasmus"
        )

    assert content is None
    assert any("Background AI checklist failed" in r.getMessage() for r in caplog.records)


async def test_background_generation_of_an_unknown_destination(db, ai, background_sessions):
    content = await ai_content_service.generate_in_background(
        kind="checklist", destination_id=uuid.uuid4(), locale="fr"
    )

    assert content is None
    assert ai.calls == []


async def test_schedule_takes_a_lock(fake_cache, monkeypatch):
    calls = []

    async def fake_generation(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(ai_content_service, "generate_in_background", fake_generation)
    destination_id = uuid.uuid4()

    for _ in range(2):
        await ai_content_service.schedule_generation(
            kind="checklist", destination_id=destination_id, locale="fr", mobility_type="stage"
        )
    await asyncio.gather(*list(ai_content_service._background_tasks))

    assert len(calls) == 1
    assert f"ai:lock:checklist:{destination_id}:stage:fr" in fake_cache


async def test_schedule_without_cache_does_nothing(monkeypatch):
    async def broken_incr(key, ttl):
        raise ConnectionError("Redis is down")

    async def fail(**kwargs):
        raise AssertionError("must not run")

    monkeypatch.setattr(cache_service, "incr", broken_incr)
    monkeypatch.setattr(ai_content_service, "generate_in_background", fail)

    await ai_content_service.schedule_generation(
        kind="checklist", destination_id=uuid.uuid4(), locale="fr"
    )

    assert not ai_content_service._background_tasks


async def _table_exists() -> bool:
    engine = make_engine()
    try:
        async with engine.connect() as conn:
            return bool(
                await conn.scalar(text("SELECT to_regclass('public.ai_content') IS NOT NULL"))
            )
    finally:
        await engine.dispose()


def test_migration_round_trip():
    run(truncate_all())
    try:
        assert run(_table_exists())
        alembic("downgrade", "c5d6e7f8a9b0")
        assert not run(_table_exists())
    finally:
        alembic("upgrade", "head")
    assert run(_table_exists())
