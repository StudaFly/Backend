import logging
import re
import time
from dataclasses import dataclass

import httpx
from pydantic import ValidationError

from src.app.core.config import Settings, parse_extra_body
from src.app.services.ai.errors import (
    AIError,
    AIInvalidOutput,
    AIProviderUnavailable,
    AIQuotaExhausted,
    AIRateLimited,
    AITimeout,
)
from src.app.services.ai.safety import check_content
from src.app.services.ai.types import AIRequest, AIResult

logger = logging.getLogger(__name__)

PROVIDER_REQUIRES_KEY = {"ollama": False, "mistral": True, "groq": True}

_QUOTA_429_WORDS = ("per day", "daily", "quota", "credit")
_QUOTA_WORDS = ("credit", "balance", "billing", "insufficient", "quota")
_QUOTA_RETRY_AFTER_S = 120

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_PREFIX = re.compile(r"^.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    base_url: str
    api_key: str
    model: str
    timeout_s: float
    response_format: str
    extra_body: dict
    background_only: bool
    requires_api_key: bool

    @property
    def configured(self) -> bool:
        if not self.base_url or not self.model:
            return False
        return bool(self.api_key) or not self.requires_api_key


def provider_configs(config: Settings) -> dict[str, ProviderConfig]:
    configs = {}
    for name, requires_key in PROVIDER_REQUIRES_KEY.items():
        prefix = f"AI_{name.upper()}_"
        configs[name] = ProviderConfig(
            name=name,
            base_url=getattr(config, f"{prefix}BASE_URL"),
            api_key=getattr(config, f"{prefix}API_KEY", ""),
            model=getattr(config, f"{prefix}MODEL"),
            timeout_s=getattr(config, f"{prefix}TIMEOUT_S"),
            response_format=getattr(config, f"{prefix}RESPONSE_FORMAT"),
            extra_body=parse_extra_body(
                f"{prefix}EXTRA_BODY", getattr(config, f"{prefix}EXTRA_BODY")
            ),
            background_only=getattr(config, f"{prefix}BACKGROUND_ONLY"),
            requires_api_key=requires_key,
        )
    return configs


@dataclass(frozen=True)
class RawCompletion:
    content: str
    finish_reason: str | None
    latency_ms: int
    prompt_tokens: int | None
    completion_tokens: int | None


def clean_content(content: str) -> str:
    text = _THINK_BLOCK.sub("", content)
    text = _THINK_PREFIX.sub("", text)
    fenced = _CODE_FENCE.search(text)
    if fenced:
        text = fenced.group(1)
    return text.strip()


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["retry-after"])
    except (KeyError, ValueError):
        return None


class OpenAICompatProvider:
    def __init__(self, config: ProviderConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.config = config
        self.name = config.name
        self.model = config.model
        self.background_only = config.background_only
        self.timeout_s = config.timeout_s
        self._transport = transport

    def _body(self, request: AIRequest) -> dict:
        body = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }
        if self.config.response_format == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": request.kind,
                    "schema": request.schema.model_json_schema(),
                },
            }
        elif self.config.response_format == "json_object":
            body["response_format"] = {"type": "json_object"}
        body.update(self.config.extra_body)
        return body

    def _headers(self) -> dict[str, str]:
        if not self.config.api_key:
            return {}
        return {"Authorization": f"Bearer {self.config.api_key}"}

    def _http_error(self, response: httpx.Response) -> AIError:
        status = response.status_code
        text = response.text.lower()
        retry_after = _retry_after(response)
        message = f"{self.name} returned HTTP {status}"
        if status == 429:
            if (retry_after is not None and retry_after > _QUOTA_RETRY_AFTER_S) or any(
                word in text for word in _QUOTA_429_WORDS
            ):
                return AIQuotaExhausted(message, retry_after)
            return AIRateLimited(message, retry_after)
        if status in (400, 402, 403) and any(word in text for word in _QUOTA_WORDS):
            return AIQuotaExhausted(message, retry_after)
        if status in (401, 403):
            logger.error("AI provider %s rejected the API key (HTTP %s)", self.name, status)
        return AIProviderUnavailable(message)

    async def complete(self, request: AIRequest, *, timeout_s: float) -> RawCompletion:
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=timeout_s, transport=self._transport) as client:
                response = await client.post(
                    f"{self.config.base_url.rstrip('/')}/chat/completions",
                    json=self._body(request),
                    headers=self._headers(),
                )
        except httpx.TimeoutException:
            raise AITimeout(f"{self.name} timed out after {timeout_s:.0f} s") from None
        except httpx.HTTPError as exc:
            raise AIProviderUnavailable(
                f"{self.name} is unreachable ({type(exc).__name__})"
            ) from None
        latency_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code >= 400:
            raise self._http_error(response)
        try:
            data = response.json()
            choice = data["choices"][0]
            content = choice["message"].get("content") or ""
            usage = data.get("usage") or {}
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise AIProviderUnavailable(f"{self.name} sent a malformed response") from None
        return RawCompletion(
            content=content,
            finish_reason=choice.get("finish_reason"),
            latency_ms=latency_ms,
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
        )

    def parse(self, request: AIRequest, raw: RawCompletion) -> AIResult:
        if raw.finish_reason == "length":
            raise AIInvalidOutput("length")
        text = clean_content(raw.content)
        if not text:
            raise AIInvalidOutput("empty")
        try:
            parsed = request.schema.model_validate_json(text)
        except ValidationError as exc:
            invalid_json = any(error["type"] == "json_invalid" for error in exc.errors())
            raise AIInvalidOutput("invalid_json" if invalid_json else "schema") from None
        check_content(parsed)
        return AIResult(
            parsed=parsed,
            provider=self.name,
            model=self.model,
            latency_ms=raw.latency_ms,
            prompt_tokens=raw.prompt_tokens,
            completion_tokens=raw.completion_tokens,
        )

    async def generate(self, request: AIRequest, *, timeout_s: float) -> AIResult:
        started = time.perf_counter()
        raw: RawCompletion | None = None
        try:
            raw = await self.complete(request, timeout_s=timeout_s)
            result = self.parse(request, raw)
        except AIError as exc:
            outcome = exc.reason if isinstance(exc, AIInvalidOutput) else type(exc).__name__
            self._log(request, raw, started, outcome)
            raise
        self._log(request, raw, started, "ok")
        return result

    def _log(
        self, request: AIRequest, raw: RawCompletion | None, started: float, outcome: str
    ) -> None:
        latency_ms = raw.latency_ms if raw else int((time.perf_counter() - started) * 1000)
        logger.info(
            "AI call provider=%s model=%s kind=%s latency_ms=%d "
            "prompt_tokens=%s completion_tokens=%s outcome=%s",
            self.name,
            self.model,
            request.kind,
            latency_ms,
            raw.prompt_tokens if raw else None,
            raw.completion_tokens if raw else None,
            outcome,
        )
