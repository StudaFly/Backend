"""Daily AI quotas: per user, global, day rollover and fail-open when Redis is down."""

import uuid

import pytest
from src.app.services import cache_service
from src.app.services.ai import quota

from tests.unit.ai.fakes import BrokenCache, FakeCache, FakeClock


@pytest.fixture
def cache(monkeypatch) -> FakeCache:
    fake = FakeCache(FakeClock())
    monkeypatch.setattr(cache_service, "incr", fake.incr)
    monkeypatch.setattr(quota.settings, "AI_USER_DAILY_LIMIT", 2)
    monkeypatch.setattr(quota.settings, "AI_GLOBAL_DAILY_LIMIT", 3)
    monkeypatch.setattr(quota, "_today", lambda: "20261204")
    return fake


async def test_user_limit(cache):
    user = uuid.uuid4()

    results = [await quota.consume_user_quota(user) for _ in range(3)]

    assert results == [True, True, False]
    assert cache.store[f"ai:quota:user:{user}:20261204"] == "3"
    assert cache.expires[f"ai:quota:user:{user}:20261204"] == cache.clock() + 86400


async def test_users_have_separate_quotas(cache):
    first, second = uuid.uuid4(), uuid.uuid4()
    for _ in range(2):
        await quota.consume_user_quota(first)

    assert await quota.consume_user_quota(first) is False
    assert await quota.consume_user_quota(second) is True


async def test_global_limit(cache):
    results = [await quota.consume_global_quota() for _ in range(4)]

    assert results == [True, True, True, False]
    assert "ai:quota:global:20261204" in cache.store


async def test_quotas_restart_the_next_day(cache, monkeypatch):
    user = uuid.uuid4()
    for _ in range(3):
        await quota.consume_user_quota(user)
        await quota.consume_global_quota()
    await quota.consume_global_quota()

    monkeypatch.setattr(quota, "_today", lambda: "20261205")

    assert await quota.consume_user_quota(user) is True
    assert await quota.consume_global_quota() is True


async def test_redis_down_does_not_block(monkeypatch):
    monkeypatch.setattr(cache_service, "incr", BrokenCache().incr)

    assert await quota.consume_user_quota(uuid.uuid4()) is True
    assert await quota.consume_global_quota() is True


def test_today_format():
    value = quota._today()

    assert len(value) == 8 and value.isdigit()
