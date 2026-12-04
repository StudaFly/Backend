"""OpenAICompatProvider: request body, response cleaning, parsing and HTTP error mapping (no network)."""

import json
import logging
from dataclasses import replace

import httpx
import pytest
from src.app.services.ai.errors import (
    AIInvalidOutput,
    AIProviderUnavailable,
    AIQuotaExhausted,
    AIRateLimited,
    AITimeout,
)
from src.app.services.ai.prompts.checklist import build_checklist_request
from src.app.services.ai.providers import (
    OpenAICompatProvider,
    ProviderConfig,
    clean_content,
)
from src.app.services.ai.schemas import ChecklistPayload

from tests.unit.ai.fakes import checklist_data, checklist_json

API_KEY = "sk-test-secret-key"
CONFIG = ProviderConfig(
    name="mistral",
    base_url="https://ai.test/v1/",
    api_key=API_KEY,
    model="test-model",
    timeout_s=30,
    response_format="json_schema",
    extra_body={},
    background_only=False,
    requires_api_key=True,
)
REQUEST = build_checklist_request("Lisbonne", "Portugal", "erasmus", "fr")


def _completion(content: str | None, finish_reason: str = "stop", status: int = 200):
    return httpx.Response(
        status,
        json={
            "choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 900},
        },
    )


class Recorder:
    def __init__(self, response: httpx.Response | Exception):
        self.response = response
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    @property
    def body(self) -> dict:
        return json.loads(self.requests[-1].content)


def _provider(handler, **overrides) -> OpenAICompatProvider:
    return OpenAICompatProvider(
        replace(CONFIG, **overrides), transport=httpx.MockTransport(handler)
    )


async def test_json_schema_success():
    recorder = Recorder(_completion(checklist_json()))

    result = await _provider(recorder).generate(REQUEST, timeout_s=5)

    sent = recorder.requests[0]
    assert str(sent.url) == "https://ai.test/v1/chat/completions"
    assert sent.headers["Authorization"] == f"Bearer {API_KEY}"
    body = recorder.body
    assert body["model"] == "test-model"
    assert body["messages"] == [
        {"role": "system", "content": REQUEST.system},
        {"role": "user", "content": REQUEST.user},
    ]
    assert body["temperature"] == REQUEST.temperature
    assert body["max_tokens"] == REQUEST.max_tokens
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "checklist", "schema": ChecklistPayload.model_json_schema()},
    }
    assert isinstance(result.parsed, ChecklistPayload)
    assert len(result.parsed.tasks) == 20
    assert (result.provider, result.model) == ("mistral", "test-model")
    assert (result.prompt_tokens, result.completion_tokens) == (1200, 900)
    assert result.latency_ms >= 0


async def test_json_object_format():
    recorder = Recorder(_completion(checklist_json()))

    await _provider(recorder, response_format="json_object").generate(REQUEST, timeout_s=5)

    assert recorder.body["response_format"] == {"type": "json_object"}


async def test_no_response_format():
    recorder = Recorder(_completion(checklist_json()))

    await _provider(recorder, response_format="none").generate(REQUEST, timeout_s=5)

    assert "response_format" not in recorder.body


async def test_extra_body_is_merged():
    recorder = Recorder(_completion(checklist_json()))

    await _provider(recorder, extra_body={"think": False, "temperature": 0}).generate(
        REQUEST, timeout_s=5
    )

    assert recorder.body["think"] is False
    assert recorder.body["temperature"] == 0


async def test_no_authorization_header_without_key():
    recorder = Recorder(_completion(checklist_json()))

    await _provider(recorder, name="ollama", api_key="", requires_api_key=False).generate(
        REQUEST, timeout_s=5
    )

    assert "Authorization" not in recorder.requests[0].headers


@pytest.mark.parametrize(
    "content",
    [
        f"```json\n{checklist_json()}\n```",
        f"Here you go:\n```\n{checklist_json()}\n```\nGood luck!",
        f"<think>The student goes to Lisbon.</think>\n{checklist_json()}",
        f"<think>\nreasoning\n</think>```json\n{checklist_json()}```",
        f"reasoning without an opening tag</think>{checklist_json()}",
    ],
)
async def test_code_fences_and_think_blocks_are_removed(content):
    result = await _provider(Recorder(_completion(content))).generate(REQUEST, timeout_s=5)

    assert len(result.parsed.tasks) == 20


def test_clean_content_keeps_plain_json():
    assert clean_content('  {"a": 1}  ') == '{"a": 1}'


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (_completion(checklist_json(), finish_reason="length"), "length"),
        (_completion("{not json"), "invalid_json"),
        (_completion(""), "empty"),
        (_completion(None), "empty"),
        (_completion("<think>only thoughts</think>"), "empty"),
        (_completion(checklist_json(count=5)), "schema"),
        (_completion(json.dumps({**checklist_data(), "extra": 1})), "schema"),
    ],
)
async def test_invalid_outputs(response, reason):
    with pytest.raises(AIInvalidOutput) as error:
        await _provider(Recorder(response)).generate(REQUEST, timeout_s=5)

    assert error.value.reason == reason


async def test_safety_filters_run_after_validation():
    data = checklist_data()
    data["tasks"][3]["description"] = "Book it on www.example.com before you go."

    with pytest.raises(AIInvalidOutput) as error:
        await _provider(Recorder(_completion(json.dumps(data)))).generate(REQUEST, timeout_s=5)

    assert error.value.reason == "unsafe_url"


def _error(status: int, text: str = "", retry_after: str | None = None) -> httpx.Response:
    headers = {"Retry-After": retry_after} if retry_after else {}
    return httpx.Response(status, text=text, headers=headers)


@pytest.mark.parametrize(
    ("response", "expected", "retry_after"),
    [
        (_error(429, "Rate limit reached: requests per minute", "30"), AIRateLimited, 30),
        (_error(429, "Too many requests"), AIRateLimited, None),
        (_error(429, "Slow down", "3600"), AIQuotaExhausted, 3600),
        (_error(429, "Rate limit reached on tokens per day (TPD)"), AIQuotaExhausted, None),
        (_error(429, "Daily limit exceeded"), AIQuotaExhausted, None),
        (_error(429, "You exceeded your current quota"), AIQuotaExhausted, None),
        (_error(429, "No credit left"), AIQuotaExhausted, None),
        (_error(400, "Your credit balance is too low"), AIQuotaExhausted, None),
        (_error(402, "Billing required"), AIQuotaExhausted, None),
        (_error(403, "Insufficient funds"), AIQuotaExhausted, None),
        (_error(400, "Invalid request: unknown parameter"), AIProviderUnavailable, None),
        (_error(404, "Model not found"), AIProviderUnavailable, None),
        (_error(401, "Invalid API key"), AIProviderUnavailable, None),
        (_error(403, "Forbidden"), AIProviderUnavailable, None),
        (_error(500, "Internal error"), AIProviderUnavailable, None),
        (_error(503, "Overloaded"), AIProviderUnavailable, None),
    ],
)
async def test_http_errors(response, expected, retry_after):
    with pytest.raises(expected) as error:
        await _provider(Recorder(response)).generate(REQUEST, timeout_s=5)

    assert type(error.value) is expected
    if expected in (AIRateLimited, AIQuotaExhausted):
        assert error.value.retry_after == retry_after


@pytest.mark.parametrize("status", [401, 403])
async def test_rejected_key_is_logged_as_an_error(status, caplog):
    with caplog.at_level(logging.INFO), pytest.raises(AIProviderUnavailable):
        await _provider(Recorder(_error(status, "Unauthorized"))).generate(REQUEST, timeout_s=5)

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "mistral" in errors[0].getMessage()


async def test_timeout():
    with pytest.raises(AITimeout):
        await _provider(Recorder(httpx.ReadTimeout("too slow"))).generate(REQUEST, timeout_s=5)


async def test_network_error():
    with pytest.raises(AIProviderUnavailable) as error:
        await _provider(Recorder(httpx.ConnectError("refused"))).generate(REQUEST, timeout_s=5)

    assert not isinstance(error.value, AITimeout)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>gateway</html>"),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"error": "nope"}),
    ],
)
async def test_malformed_success_response(response):
    with pytest.raises(AIProviderUnavailable):
        await _provider(Recorder(response)).generate(REQUEST, timeout_s=5)


@pytest.mark.parametrize(
    "response",
    [
        _completion(checklist_json()),
        _completion("{not json"),
        _error(401, "Invalid API key"),
        _error(429, "Too many requests"),
    ],
)
async def test_logs_hold_no_key_prompt_or_content(response, caplog):
    with caplog.at_level(logging.DEBUG):
        try:
            await _provider(Recorder(response)).generate(REQUEST, timeout_s=5)
        except Exception:
            pass

    logged = "\n".join(r.getMessage() for r in caplog.records)
    calls = [r for r in caplog.records if r.getMessage().startswith("AI call ")]
    assert len(calls) == 1
    assert "provider=mistral model=test-model kind=checklist" in calls[0].getMessage()
    assert API_KEY not in logged
    assert "Lisbonne" not in logged
    assert "Prepare step" not in logged
    assert "checklist of" not in logged


def test_configured_providers():
    assert CONFIG.configured
    assert not replace(CONFIG, api_key="").configured
    assert not replace(CONFIG, base_url="").configured
    ollama = replace(CONFIG, name="ollama", api_key="", requires_api_key=False)
    assert ollama.configured
    assert not replace(ollama, base_url="").configured
