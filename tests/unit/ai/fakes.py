"""Shared fakes for the AI tests: valid payloads, a clock and an in-memory cache with TTLs."""

import json

import redis.exceptions as redis_errors
from src.app.services.ai.schemas import ChecklistPayload
from src.app.services.ai.types import AIResult

CATEGORIES = ("admin", "finance", "housing", "health", "practical")


def checklist_data(count: int = 20) -> dict:
    return {
        "tasks": [
            {
                "title": f"Prepare step {i}",
                "description": "Do this carefully before you leave.",
                "category": CATEGORIES[i % len(CATEGORIES)],
                "priority": 1 + i % 3,
                "days_before_departure": 10 * i,
                "source_ids": [],
            }
            for i in range(count)
        ]
    }


GUIDE_KEYS = ("overview", "housing", "transport", "health", "culture")


def guide_data(label: str = "AI") -> dict:
    return {
        **{
            key: {"title": f"{label} {key} title", "content": f"{label} {key} content."}
            for key in GUIDE_KEYS
        },
        "key_steps": [
            {
                "title": f"{label} step {i}",
                "description": f"{label} step {i} description.",
                "timing": f"-{i + 1} months",
            }
            for i in range(3)
        ],
    }


def tips_data(label: str = "AI", daily: int = 20) -> dict:
    return {
        "saving": [f"{label} saving tip {i}." for i in range(6)],
        "cultural": [f"{label} cultural tip {i}." for i in range(6)],
        "daily": [f"{label} daily tip {i}." for i in range(daily)],
    }


def departure_plan_data(label: str = "AI", count: int = 10) -> dict:
    return {
        "steps": [
            {
                "title": f"{label} departure step {i}",
                "description": f"{label} departure step {i} description.",
                "category": CATEGORIES[i % len(CATEGORIES)],
                "hours_before_departure": 48 - 5 * i,
            }
            for i in range(count)
        ]
    }


def checklist_json(count: int = 20) -> str:
    return json.dumps(checklist_data(count))


def ai_result(provider: str = "fake") -> AIResult:
    return AIResult(
        parsed=ChecklistPayload.model_validate(checklist_data()),
        provider=provider,
        model="fake-model",
        latency_ms=10,
        prompt_tokens=100,
        completion_tokens=200,
    )


class FakeClock:
    def __init__(self, now: float = 1000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeCache:
    def __init__(self, clock: FakeClock):
        self.clock = clock
        self.store: dict[str, str] = {}
        self.expires: dict[str, float] = {}
        self.ttls: dict[str, int] = {}

    def _purge(self, key: str) -> None:
        if key in self.expires and self.expires[key] <= self.clock():
            self.store.pop(key, None)
            self.expires.pop(key, None)

    async def get(self, key: str) -> str | None:
        self._purge(key)
        return self.store.get(key)

    async def set(self, key: str, value: str, ttl: int | None = None) -> None:
        self.store[key] = value
        if ttl is not None:
            self.ttls[key] = ttl
            self.expires[key] = self.clock() + ttl

    async def delete(self, key: str) -> None:
        self.store.pop(key, None)
        self.expires.pop(key, None)

    async def incr(self, key: str, ttl: int) -> int:
        self._purge(key)
        value = int(self.store.get(key, 0)) + 1
        self.store[key] = str(value)
        if value == 1:
            self.expires[key] = self.clock() + ttl
        return value


class BrokenCache:
    async def _fail(self, *args, **kwargs):
        raise redis_errors.ConnectionError("Redis is down")

    get = set = delete = incr = _fail
