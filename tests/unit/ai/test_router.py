"""AIRouter: chain order, sync and background modes, retries, cooldowns and fail-open cache."""

import logging

import pytest
from src.app.core.config import Settings
from src.app.services.ai.errors import (
    AIInvalidOutput,
    AIProviderUnavailable,
    AIQuotaExhausted,
    AIRateLimited,
    AITimeout,
    AIUnavailable,
)
from src.app.services.ai.prompts.checklist import build_checklist_request
from src.app.services.ai.router import JSON_REMINDER, AIRouter, build_router, get_router

from tests.unit.ai.fakes import BrokenCache, FakeCache, FakeClock, ai_result

REQUEST = build_checklist_request("Lisbonne", "Portugal", "erasmus", "fr")


class FakeProvider:
    def __init__(
        self,
        name: str,
        outcomes: list,
        *,
        background_only: bool = False,
        timeout_s: float = 60,
        clock: FakeClock | None = None,
        duration_s: float = 0,
    ):
        self.name = name
        self.outcomes = list(outcomes)
        self.background_only = background_only
        self.timeout_s = timeout_s
        self.clock = clock
        self.duration_s = duration_s
        self.calls: list[tuple] = []

    async def generate(self, request, *, timeout_s):
        self.calls.append((request, timeout_s))
        if self.clock:
            self.clock.advance(self.duration_s)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def cache(clock):
    return FakeCache(clock)


def _router(providers, cache, clock) -> AIRouter:
    return AIRouter(providers, cache=cache, clock=clock)


async def test_first_provider_answers(cache, clock):
    first = FakeProvider("mistral", [ai_result("mistral")])
    second = FakeProvider("groq", [ai_result("groq")])

    result = await _router([first, second], cache, clock).generate(REQUEST)

    assert result.provider == "mistral"
    assert second.calls == []


async def test_chain_order_on_failure(cache, clock):
    first = FakeProvider("mistral", [AIProviderUnavailable("down")])
    second = FakeProvider("groq", [ai_result("groq")])

    result = await _router([first, second], cache, clock).generate(REQUEST)

    assert result.provider == "groq"
    assert len(first.calls) == 1


async def test_sync_mode_skips_background_only_providers(cache, clock):
    ollama = FakeProvider("ollama", [ai_result("ollama")], background_only=True)
    mistral = FakeProvider("mistral", [ai_result("mistral")])

    result = await _router([ollama, mistral], cache, clock).generate(REQUEST, budget_s=8)

    assert result.provider == "mistral"
    assert ollama.calls == []


async def test_background_mode_uses_every_provider_with_its_own_timeout(cache, clock):
    ollama = FakeProvider("ollama", [ai_result("ollama")], background_only=True, timeout_s=300)

    result = await _router([ollama], cache, clock).generate(REQUEST)

    assert result.provider == "ollama"
    assert ollama.calls[0][1] == 300


async def test_sync_timeout_is_capped_by_the_remaining_budget(cache, clock):
    first = FakeProvider("mistral", [AITimeout("slow")], clock=clock, duration_s=5)
    second = FakeProvider("groq", [ai_result("groq")], timeout_s=60)

    await _router([first, second], cache, clock).generate(REQUEST, budget_s=8)

    assert first.calls[0][1] == 8
    assert second.calls[0][1] == pytest.approx(3)


async def test_provider_timeout_is_kept_when_shorter_than_the_budget(cache, clock):
    provider = FakeProvider("mistral", [ai_result()], timeout_s=4)

    await _router([provider], cache, clock).generate(REQUEST, budget_s=8)

    assert provider.calls[0][1] == 4


async def test_exhausted_budget_stops_the_chain(cache, clock):
    first = FakeProvider("mistral", [AIProviderUnavailable("down")], clock=clock, duration_s=7.5)
    second = FakeProvider("groq", [ai_result("groq")])

    with pytest.raises(AIUnavailable) as error:
        await _router([first, second], cache, clock).generate(REQUEST, budget_s=8)

    assert second.calls == []
    assert error.value.attempts[-1] == ("groq", "budget_exhausted")


async def test_invalid_output_is_retried_once_with_a_json_reminder(cache, clock):
    provider = FakeProvider("mistral", [AIInvalidOutput("schema"), ai_result("mistral")])

    result = await _router([provider], cache, clock).generate(REQUEST)

    assert result.provider == "mistral"
    assert provider.calls[0][0] == REQUEST
    assert provider.calls[1][0].user == REQUEST.user + JSON_REMINDER
    assert provider.calls[1][0].system == REQUEST.system
    assert "ai:cooldown:mistral" not in cache.store


async def test_second_invalid_output_moves_to_the_next_provider(cache, clock):
    first = FakeProvider("mistral", [AIInvalidOutput("schema"), AIInvalidOutput("invalid_json")])
    second = FakeProvider("groq", [ai_result("groq")])

    result = await _router([first, second], cache, clock).generate(REQUEST)

    assert result.provider == "groq"
    assert len(first.calls) == 2
    assert "ai:cooldown:mistral" not in cache.store


async def test_retry_needs_budget(cache, clock):
    provider = FakeProvider(
        "mistral", [AIInvalidOutput("schema"), ai_result()], clock=clock, duration_s=7.5
    )

    with pytest.raises(AIUnavailable) as error:
        await _router([provider], cache, clock).generate(REQUEST, budget_s=8)

    assert len(provider.calls) == 1
    assert error.value.attempts == [
        ("mistral", "invalid_output:schema"),
        ("mistral", "budget_exhausted"),
    ]


@pytest.mark.parametrize(
    ("error", "ttl"),
    [
        (AIQuotaExhausted("quota"), 3600),
        (AIQuotaExhausted("quota", retry_after=120.5), 121),
        (AIRateLimited("slow down"), 60),
        (AIRateLimited("slow down", retry_after=12), 12),
        (AIProviderUnavailable("down"), 30),
        (AITimeout("slow"), 30),
    ],
)
async def test_cooldown_after_failure(error, ttl, cache, clock):
    provider = FakeProvider("mistral", [error])

    with pytest.raises(AIUnavailable):
        await _router([provider], cache, clock).generate(REQUEST)

    assert cache.ttls["ai:cooldown:mistral"] == ttl


async def test_provider_in_cooldown_is_skipped_then_used_again(cache, clock):
    provider = FakeProvider("mistral", [AIQuotaExhausted("quota"), ai_result("mistral")])
    router = _router([provider], cache, clock)

    with pytest.raises(AIUnavailable):
        await router.generate(REQUEST)
    with pytest.raises(AIUnavailable) as error:
        await router.generate(REQUEST)

    assert error.value.attempts == [("mistral", "cooldown")]
    assert len(provider.calls) == 1

    clock.advance(3601)
    result = await router.generate(REQUEST)

    assert result.provider == "mistral"
    assert len(provider.calls) == 2


async def test_failure_backoff_doubles_up_to_600_seconds(cache, clock):
    provider = FakeProvider("mistral", [AIProviderUnavailable("down")] * 7)
    router = _router([provider], cache, clock)
    cooldowns = []

    for _ in range(7):
        with pytest.raises(AIUnavailable):
            await router.generate(REQUEST)
        cooldowns.append(cache.ttls["ai:cooldown:mistral"])
        await cache.delete("ai:cooldown:mistral")

    assert cooldowns == [30, 60, 120, 240, 480, 600, 600]
    assert cache.store["ai:fail:mistral"] == "7"


async def test_success_resets_the_failure_counter(cache, clock):
    provider = FakeProvider("mistral", [AIProviderUnavailable("down"), ai_result()])
    router = _router([provider], cache, clock)

    with pytest.raises(AIUnavailable):
        await router.generate(REQUEST)
    clock.advance(31)
    await router.generate(REQUEST)

    assert "ai:fail:mistral" not in cache.store


async def test_failure_counter_expires_after_its_window(cache, clock):
    provider = FakeProvider("mistral", [AIProviderUnavailable("down")] * 2)
    router = _router([provider], cache, clock)

    with pytest.raises(AIUnavailable):
        await router.generate(REQUEST)
    clock.advance(601)
    with pytest.raises(AIUnavailable):
        await router.generate(REQUEST)

    assert cache.ttls["ai:cooldown:mistral"] == 30


async def test_unavailable_lists_every_attempt(cache, clock):
    ollama = FakeProvider("ollama", [], background_only=True)
    mistral = FakeProvider("mistral", [AIQuotaExhausted("quota")])
    groq = FakeProvider("groq", [AIRateLimited("slow")])

    with pytest.raises(AIUnavailable) as error:
        await _router([ollama, mistral, groq], cache, clock).generate(REQUEST, budget_s=8)

    assert error.value.attempts == [
        ("ollama", "background_only"),
        ("mistral", "quota_exhausted"),
        ("groq", "rate_limited"),
    ]


async def test_unexpected_provider_errors_become_unavailable(cache, clock):
    provider = FakeProvider("mistral", [RuntimeError("boom")])

    with pytest.raises(AIUnavailable) as error:
        await _router([provider], cache, clock).generate(REQUEST)

    assert error.value.attempts == [("mistral", "RuntimeError")]
    assert cache.ttls["ai:cooldown:mistral"] == 30


async def test_no_provider(cache, clock):
    with pytest.raises(AIUnavailable) as error:
        await _router([], cache, clock).generate(REQUEST)

    assert error.value.attempts == []


async def test_cache_down_fails_open(clock, caplog):
    first = FakeProvider("mistral", [AIProviderUnavailable("down")])
    second = FakeProvider("groq", [AIQuotaExhausted("quota")])
    third = FakeProvider("ollama", [ai_result("ollama")])

    with caplog.at_level(logging.WARNING):
        result = await _router([first, second, third], BrokenCache(), clock).generate(REQUEST)

    assert result.provider == "ollama"
    assert any("cache unavailable" in r.getMessage() for r in caplog.records)


async def test_cache_down_still_raises_only_unavailable(clock):
    provider = FakeProvider("mistral", [AITimeout("slow")])

    with pytest.raises(AIUnavailable):
        await _router([provider], BrokenCache(), clock).generate(REQUEST)


def _settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


def test_build_router_follows_the_chain_and_skips_unconfigured_providers(caplog):
    config = _settings(
        AI_PROVIDER_CHAIN="groq, gemini, mistral, ollama",
        AI_GROQ_API_KEY="groq-key",
        AI_MISTRAL_API_KEY="",
    )

    with caplog.at_level(logging.WARNING):
        router = build_router(config)

    assert [p.name for p in router.providers] == ["groq", "ollama"]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "gemini" in warnings[0]


def test_build_router_without_ollama_base_url():
    router = build_router(_settings(AI_PROVIDER_CHAIN="ollama", AI_OLLAMA_BASE_URL=""))

    assert router.providers == []


def test_build_router_reads_provider_settings():
    config = _settings(
        AI_PROVIDER_CHAIN="ollama",
        AI_OLLAMA_MODEL="qwen-test",
        AI_OLLAMA_TIMEOUT_S=120,
        AI_OLLAMA_EXTRA_BODY='{"think": false}',
        AI_OLLAMA_BACKGROUND_ONLY=False,
    )

    (provider,) = build_router(config).providers

    assert (provider.name, provider.model, provider.timeout_s) == ("ollama", "qwen-test", 120)
    assert provider.background_only is False
    assert provider.config.extra_body == {"think": False}


def test_get_router_is_cached():
    get_router.cache_clear()
    try:
        assert get_router() is get_router()
    finally:
        get_router.cache_clear()
