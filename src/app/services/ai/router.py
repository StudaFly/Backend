import logging
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import lru_cache
from types import ModuleType

from src.app.core.config import Settings, parse_provider_chain, settings
from src.app.services import cache_service
from src.app.services.ai.errors import (
    AIInvalidOutput,
    AIProviderUnavailable,
    AIQuotaExhausted,
    AIRateLimited,
    AIUnavailable,
)
from src.app.services.ai.providers import OpenAICompatProvider, provider_configs
from src.app.services.ai.types import AIProvider, AIRequest, AIResult

logger = logging.getLogger(__name__)

MIN_ATTEMPT_S = 1.0
QUOTA_COOLDOWN_S = 3600
RATE_LIMIT_COOLDOWN_S = 60
FAILURE_BASE_COOLDOWN_S = 30
FAILURE_MAX_COOLDOWN_S = 600
FAILURE_WINDOW_S = 600

JSON_REMINDER = (
    "\n\nYour previous answer was not valid. Reply with one JSON object that matches the "
    "schema exactly, with no other text."
)


def _cooldown_key(name: str) -> str:
    return f"ai:cooldown:{name}"


def _failure_key(name: str) -> str:
    return f"ai:fail:{name}"


class AIRouter:
    def __init__(
        self,
        providers: Sequence[AIProvider],
        *,
        cache: ModuleType | object = cache_service,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.providers = list(providers)
        self._cache = cache
        self._clock = clock

    async def _cache_call(self, operation: str, *args, **kwargs):
        try:
            return await getattr(self._cache, operation)(*args, **kwargs)
        except Exception as exc:
            logger.warning(
                "AI router cache unavailable (%s), cooldowns ignored", type(exc).__name__
            )
            return None

    async def _in_cooldown(self, name: str) -> bool:
        return await self._cache_call("get", _cooldown_key(name)) is not None

    async def _cool_down(self, name: str, seconds: float) -> None:
        logger.warning("AI provider %s paused for %d s", name, math.ceil(seconds))
        await self._cache_call("set", _cooldown_key(name), "1", ttl=max(1, math.ceil(seconds)))

    async def _record_failure(self, name: str) -> None:
        failures = await self._cache_call("incr", _failure_key(name), FAILURE_WINDOW_S)
        if failures is None:
            return
        seconds = min(FAILURE_BASE_COOLDOWN_S * 2 ** (int(failures) - 1), FAILURE_MAX_COOLDOWN_S)
        await self._cool_down(name, seconds)

    def _attempt_timeout(self, provider: AIProvider, deadline: float | None) -> float | None:
        if deadline is None:
            return provider.timeout_s
        remaining = deadline - self._clock()
        if remaining < MIN_ATTEMPT_S:
            return None
        return min(provider.timeout_s, remaining)

    async def generate(self, request: AIRequest, *, budget_s: float | None = None) -> AIResult:
        deadline = None if budget_s is None else self._clock() + budget_s
        attempts: list[tuple[str, str]] = []
        for provider in self.providers:
            name = provider.name
            if deadline is not None and provider.background_only:
                attempts.append((name, "background_only"))
                continue
            if await self._in_cooldown(name):
                attempts.append((name, "cooldown"))
                continue
            current = request
            for retry in (False, True):
                timeout_s = self._attempt_timeout(provider, deadline)
                if timeout_s is None:
                    attempts.append((name, "budget_exhausted"))
                    raise AIUnavailable(attempts)
                try:
                    result = await provider.generate(current, timeout_s=timeout_s)
                except AIInvalidOutput as exc:
                    attempts.append((name, f"invalid_output:{exc.reason}"))
                    if retry:
                        break
                    current = replace(request, user=request.user + JSON_REMINDER)
                    continue
                except AIQuotaExhausted as exc:
                    attempts.append((name, "quota_exhausted"))
                    await self._cool_down(name, exc.retry_after or QUOTA_COOLDOWN_S)
                    break
                except AIRateLimited as exc:
                    attempts.append((name, "rate_limited"))
                    await self._cool_down(name, exc.retry_after or RATE_LIMIT_COOLDOWN_S)
                    break
                except AIProviderUnavailable as exc:
                    attempts.append((name, type(exc).__name__))
                    await self._record_failure(name)
                    break
                except Exception as exc:
                    logger.error("AI provider %s failed: %s", name, type(exc).__name__)
                    attempts.append((name, type(exc).__name__))
                    await self._record_failure(name)
                    break
                await self._cache_call("delete", _failure_key(name))
                return result
        raise AIUnavailable(attempts)


def build_router(config: Settings = settings) -> AIRouter:
    configs = provider_configs(config)
    providers = []
    for name in parse_provider_chain(config.AI_PROVIDER_CHAIN):
        provider_config = configs.get(name)
        if provider_config is None:
            logger.warning("Unknown AI provider %r in AI_PROVIDER_CHAIN, ignored", name)
        elif not provider_config.configured:
            logger.info("AI provider %s is not configured, skipped", name)
        else:
            providers.append(OpenAICompatProvider(provider_config))
    return AIRouter(providers)


@lru_cache(maxsize=1)
def get_router() -> AIRouter:
    return build_router()
