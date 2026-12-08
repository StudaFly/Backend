import asyncio
import json
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from src.app.services.ai.errors import AIError, AIInvalidOutput, AIRateLimited
from src.app.services.ai.prompts.checklist import build_checklist_request
from src.app.services.ai.providers import OpenAICompatProvider, RawCompletion
from src.app.services.official_sources import sources_for

RATE_LIMIT_RETRIES = 2
RATE_LIMIT_DEFAULT_WAIT_S = 10.0
RATE_LIMIT_MAX_WAIT_S = 60.0


@dataclass(frozen=True)
class BenchmarkRecord:
    provider: str
    model: str
    outcome: str
    invalid_reason: str | None = None
    latency_ms: int | None = None
    completion_tokens: int | None = None
    task_count: int | None = None
    think_leak: bool = False


@dataclass(frozen=True)
class ProviderSummary:
    provider: str
    model: str
    calls: int
    valid: int
    invalid_reasons: dict[str, int]
    errors: dict[str, int]
    latency_p50_ms: int | None
    latency_p95_ms: int | None
    avg_completion_tokens: float | None
    avg_task_count: float | None
    think_leaks: int

    @property
    def valid_rate(self) -> float:
        return self.valid / self.calls if self.calls else 0.0


def percentile(values: Sequence[int], fraction: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[rank - 1]


def _mean(values: Sequence[int]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize(records: Sequence[BenchmarkRecord]) -> list[ProviderSummary]:
    grouped: dict[str, list[BenchmarkRecord]] = {}
    for record in records:
        grouped.setdefault(record.provider, []).append(record)
    summaries = []
    for provider, items in grouped.items():
        latencies = [r.latency_ms for r in items if r.latency_ms is not None]
        tokens = [r.completion_tokens for r in items if r.completion_tokens is not None]
        tasks = [r.task_count for r in items if r.task_count is not None]
        summaries.append(
            ProviderSummary(
                provider=provider,
                model=items[0].model,
                calls=len(items),
                valid=sum(r.outcome == "ok" for r in items),
                invalid_reasons=dict(
                    Counter(r.invalid_reason for r in items if r.outcome == "invalid_output")
                ),
                errors=dict(
                    Counter(r.outcome for r in items if r.outcome not in ("ok", "invalid_output"))
                ),
                latency_p50_ms=percentile(latencies, 0.5),
                latency_p95_ms=percentile(latencies, 0.95),
                avg_completion_tokens=_mean(tokens),
                avg_task_count=_mean(tasks),
                think_leaks=sum(r.think_leak for r in items),
            )
        )
    return summaries


def _number(value: float | None, digits: int = 0) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def _counts(counts: dict[str, int]) -> str:
    return ", ".join(f"{key}={value}" for key, value in sorted(counts.items())) or "-"


def format_summary(summaries: Sequence[ProviderSummary]) -> str:
    header = (
        "provider",
        "model",
        "calls",
        "valid",
        "p50 ms",
        "p95 ms",
        "out tokens",
        "tasks",
        "<think>",
    )
    rows = [header]
    for s in summaries:
        rows.append(
            (
                s.provider,
                s.model,
                str(s.calls),
                f"{s.valid} ({s.valid_rate:.0%})",
                _number(s.latency_p50_ms),
                _number(s.latency_p95_ms),
                _number(s.avg_completion_tokens),
                _number(s.avg_task_count, 1),
                str(s.think_leaks),
            )
        )
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    lines = [
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True))
        for row in rows
    ]
    for s in summaries:
        lines.append(f"{s.provider}: invalid output {_counts(s.invalid_reasons)}")
        lines.append(f"{s.provider}: errors {_counts(s.errors)}")
    return "\n".join(lines)


def slugify(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.lower()).strip("-")


@dataclass(frozen=True)
class BenchmarkCase:
    city: str
    country: str
    mobility_type: str
    locale: str
    run: int
    country_code: str | None = None


async def run_case(
    provider: OpenAICompatProvider,
    case: BenchmarkCase,
    out_dir: Path,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> BenchmarkRecord:
    request = build_checklist_request(
        case.city,
        case.country,
        case.mobility_type,
        case.locale,
        sources_for(case.country_code, case.mobility_type),
    )
    raw: RawCompletion | None = None
    payload = None
    invalid_reason = None
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        raw = None
        try:
            raw = await provider.complete(request, timeout_s=provider.timeout_s)
            payload = provider.parse(request, raw).parsed
            outcome = "ok"
        except AIRateLimited as exc:
            outcome = "rate_limited"
            if attempt < RATE_LIMIT_RETRIES:
                wait_s = exc.retry_after or RATE_LIMIT_DEFAULT_WAIT_S
                await sleep(min(wait_s, RATE_LIMIT_MAX_WAIT_S))
                continue
        except AIInvalidOutput as exc:
            outcome, invalid_reason = "invalid_output", exc.reason
        except AIError as exc:
            outcome = type(exc).__name__
        break

    record = BenchmarkRecord(
        provider=provider.name,
        model=provider.model,
        outcome=outcome,
        invalid_reason=invalid_reason,
        latency_ms=raw.latency_ms if raw else None,
        completion_tokens=raw.completion_tokens if raw else None,
        task_count=len(payload.tasks) if payload is not None else None,
        think_leak=bool(raw and "<think" in raw.content.lower()),
    )
    target = (
        out_dir
        / provider.name
        / case.locale
        / f"{slugify(case.city)}_{case.mobility_type}_run{case.run}.json"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {
                "provider": provider.name,
                "model": provider.model,
                "kind": request.kind,
                "locale": case.locale,
                "destination": {"city": case.city, "country": case.country},
                "mobilityType": case.mobility_type,
                "run": case.run,
                "outcome": outcome,
                "invalidReason": invalid_reason,
                "latencyMs": record.latency_ms,
                "promptTokens": raw.prompt_tokens if raw else None,
                "completionTokens": record.completion_tokens,
                "finishReason": raw.finish_reason if raw else None,
                "thinkLeak": record.think_leak,
                "rawContent": raw.content if raw else None,
                "payload": payload.model_dump() if payload is not None else None,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return record


async def run_benchmark(
    providers: Sequence[OpenAICompatProvider],
    cases: Sequence[BenchmarkCase],
    out_dir: Path,
    *,
    echo: Callable[[str], None] = print,
) -> list[BenchmarkRecord]:
    records = []
    for provider in providers:
        for case in cases:
            record = await run_case(provider, case, out_dir)
            echo(
                f"{provider.name} {case.locale} {case.city} {case.mobility_type} "
                f"run {case.run}: {record.invalid_reason or record.outcome} "
                f"({_number(record.latency_ms)} ms)"
            )
            records.append(record)
    return records
