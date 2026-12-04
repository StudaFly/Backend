"""ai-benchmark: pure aggregation, one simulated call per case and CLI arguments (no network)."""

import json
from dataclasses import replace

import httpx
import pytest
from src.app import cli
from src.app.services.ai.benchmark import (
    BenchmarkCase,
    BenchmarkRecord,
    format_summary,
    percentile,
    run_benchmark,
    run_case,
    slugify,
    summarize,
)
from src.app.services.ai.providers import OpenAICompatProvider, ProviderConfig

from tests.unit.ai.fakes import checklist_json

CONFIG = ProviderConfig(
    name="groq",
    base_url="https://ai.test/v1",
    api_key="key",
    model="test-model",
    timeout_s=30,
    response_format="json_schema",
    extra_body={},
    background_only=False,
    requires_api_key=True,
)
CASE = BenchmarkCase("Lisbonne", "Portugal", "erasmus", "fr", 1)


def _record(provider="groq", outcome="ok", **fields) -> BenchmarkRecord:
    return BenchmarkRecord(provider=provider, model=f"{provider}-model", outcome=outcome, **fields)


def test_percentile():
    assert percentile([], 0.5) is None
    assert percentile([7], 0.95) == 7
    assert percentile([40, 10, 30, 20], 0.5) == 20
    assert percentile(list(range(1, 101)), 0.95) == 95
    assert percentile(list(range(1, 101)), 0.5) == 50


def test_summarize():
    records = [
        _record(latency_ms=1000, completion_tokens=900, task_count=20),
        _record(latency_ms=3000, completion_tokens=1100, task_count=24, think_leak=True),
        _record(outcome="invalid_output", invalid_reason="schema", latency_ms=2000),
        _record(outcome="invalid_output", invalid_reason="schema", latency_ms=4000),
        _record(outcome="invalid_output", invalid_reason="unsafe_url", latency_ms=5000),
        _record(outcome="AITimeout"),
        _record(outcome="rate_limited"),
        _record(provider="mistral", latency_ms=800, completion_tokens=700, task_count=22),
    ]

    groq, mistral = summarize(records)

    assert (groq.provider, groq.model, groq.calls, groq.valid) == ("groq", "groq-model", 7, 2)
    assert groq.valid_rate == pytest.approx(2 / 7)
    assert groq.invalid_reasons == {"schema": 2, "unsafe_url": 1}
    assert groq.errors == {"AITimeout": 1, "rate_limited": 1}
    assert (groq.latency_p50_ms, groq.latency_p95_ms) == (3000, 5000)
    assert groq.avg_completion_tokens == 1000
    assert groq.avg_task_count == 22
    assert groq.think_leaks == 1
    assert (mistral.calls, mistral.valid, mistral.valid_rate) == (1, 1, 1.0)
    assert mistral.invalid_reasons == {} and mistral.errors == {}


def test_summarize_without_measures():
    (summary,) = summarize([_record(outcome="AIProviderUnavailable")])

    assert summary.latency_p50_ms is None
    assert summary.avg_completion_tokens is None
    assert summary.avg_task_count is None


def test_format_summary():
    text = format_summary(
        summarize(
            [
                _record(latency_ms=1000, completion_tokens=900, task_count=20),
                _record(outcome="invalid_output", invalid_reason="schema"),
            ]
        )
    )

    lines = text.splitlines()
    assert lines[0].split()[:4] == ["provider", "model", "calls", "valid"]
    assert "groq" in lines[1] and "1 (50%)" in lines[1] and "20.0" in lines[1]
    assert "groq: invalid output schema=1" in text
    assert "groq: errors -" in text


def test_slugify():
    assert slugify("Athènes") == "athenes"
    assert slugify("Buenos Aires") == "buenos-aires"


def _completion(content: str, finish_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
            "usage": {"prompt_tokens": 1500, "completion_tokens": 1200},
        },
    )


def _provider(*responses: httpx.Response) -> OpenAICompatProvider:
    queue = list(responses)
    return OpenAICompatProvider(CONFIG, transport=httpx.MockTransport(lambda _: queue.pop(0)))


def _written(tmp_path) -> dict:
    return json.loads((tmp_path / "groq" / "fr" / "lisbonne_erasmus_run1.json").read_text())


async def test_run_case_writes_the_raw_answer(tmp_path):
    content = f"<think>planning</think>{checklist_json(22)}"

    record = await run_case(_provider(_completion(content)), CASE, tmp_path)

    assert record.outcome == "ok"
    assert (record.task_count, record.completion_tokens) == (22, 1200)
    assert record.think_leak is True
    written = _written(tmp_path)
    assert written["rawContent"] == content
    assert written["outcome"] == "ok"
    assert written["destination"] == {"city": "Lisbonne", "country": "Portugal"}
    assert (written["locale"], written["mobilityType"], written["kind"]) == (
        "fr",
        "erasmus",
        "checklist",
    )
    assert len(written["payload"]["tasks"]) == 22


async def test_run_case_records_invalid_output(tmp_path):
    record = await run_case(_provider(_completion("{broken")), CASE, tmp_path)

    assert (record.outcome, record.invalid_reason) == ("invalid_output", "invalid_json")
    assert record.task_count is None
    assert record.think_leak is False
    written = _written(tmp_path)
    assert written["rawContent"] == "{broken"
    assert written["payload"] is None


async def test_run_case_waits_on_rate_limits(tmp_path):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    limited = httpx.Response(429, text="slow down", headers={"Retry-After": "90"})
    provider = _provider(limited, limited, _completion(checklist_json()))

    record = await run_case(provider, CASE, tmp_path, sleep=sleep)

    assert record.outcome == "ok"
    assert waits == [60, 60]


async def test_run_case_gives_up_after_repeated_rate_limits(tmp_path):
    async def sleep(seconds):
        return None

    limited = httpx.Response(429, text="slow down")
    record = await run_case(_provider(limited, limited, limited), CASE, tmp_path, sleep=sleep)

    assert record.outcome == "rate_limited"
    assert record.latency_ms is None
    assert _written(tmp_path)["rawContent"] is None


async def test_run_case_records_provider_errors(tmp_path):
    record = await run_case(_provider(httpx.Response(503)), CASE, tmp_path)

    assert record.outcome == "AIProviderUnavailable"


async def test_run_benchmark_calls_each_provider_alone(tmp_path):
    lines = []
    first = _provider(_completion(checklist_json()), _completion(checklist_json()))
    second = OpenAICompatProvider(
        replace(CONFIG, name="mistral"),
        transport=httpx.MockTransport(lambda _: httpx.Response(500)),
    )
    cases = [CASE, replace(CASE, locale="es")]

    records = await run_benchmark([first, second], cases, tmp_path, echo=lines.append)

    assert [(r.provider, r.outcome) for r in records] == [
        ("groq", "ok"),
        ("groq", "ok"),
        ("mistral", "AIProviderUnavailable"),
        ("mistral", "AIProviderUnavailable"),
    ]
    assert len(lines) == 4
    assert (tmp_path / "mistral" / "es" / "lisbonne_erasmus_run1.json").exists()


def test_cli_defaults(monkeypatch):
    monkeypatch.setattr(cli.settings, "AI_PROVIDER_CHAIN", "mistral,groq")

    args = cli.build_parser().parse_args(["ai-benchmark"])

    assert args.chain == ["mistral", "groq"]
    assert args.destinations == 3
    assert args.types == ["erasmus", "stage", "semestre", "double_diplome"]
    assert args.locales == ["en-GB", "fr", "es"]
    assert args.runs == 1
    assert args.out == "ai_benchmark_out"


def test_cli_options():
    args = cli.build_parser().parse_args(
        [
            "ai-benchmark",
            "--chain",
            "Ollama",
            "--destinations",
            "2",
            "--types",
            "stage,erasmus",
            "--locales",
            "en-gb,fr",
            "--runs",
            "3",
            "--out",
            "/tmp/bench",
        ]
    )

    assert args.chain == ["ollama"]
    assert args.destinations == 2
    assert args.types == ["stage", "erasmus"]
    assert args.locales == ["en-GB", "fr"]
    assert args.runs == 3
    assert args.out == "/tmp/bench"


@pytest.mark.parametrize(
    "arguments",
    [
        ["--chain", "gemini"],
        ["--chain", ""],
        ["--types", "holiday"],
        ["--locales", "de"],
        ["--destinations", "0"],
        ["--runs", "-1"],
        ["--runs", "many"],
    ],
)
def test_cli_rejects_invalid_options(arguments):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["ai-benchmark", *arguments])


def test_cli_refuses_an_unconfigured_provider(monkeypatch):
    monkeypatch.setattr(cli.settings, "AI_MISTRAL_API_KEY", "")

    with pytest.raises(SystemExit, match="AI provider mistral is not configured"):
        cli.main(["ai-benchmark", "--chain", "mistral"])
