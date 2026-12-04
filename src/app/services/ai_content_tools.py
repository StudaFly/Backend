import asyncio
import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.app.core.locale import SUPPORTED_LOCALES
from src.app.models.ai_content import AIContent
from src.app.models.destination import Destination
from src.app.services.ai.errors import AIUnavailable
from src.app.services.ai.router import AIRouter
from src.app.services.ai_content_service import KINDS, store_content

logger = logging.getLogger(__name__)

AI_CONTENT_DIR = Path(__file__).resolve().parents[1] / "data" / "ai_content"


@dataclass(frozen=True)
class Job:
    kind: str
    destination: Destination
    mobility_type: str
    locale: str

    def label(self) -> str:
        parts = [self.kind, self.locale, self.destination.city, self.mobility_type]
        return " ".join(part for part in parts if part)


@dataclass
class PregenerateReport:
    planned: int = 0
    generated: int = 0
    skipped: int = 0
    failed: int = 0
    unknown_destinations: list[str] = field(default_factory=list)
    duration_s: float = 0.0


@dataclass
class ImportReport:
    imported: int = 0
    skipped: int = 0
    invalid: int = 0
    unknown_destinations: list[str] = field(default_factory=list)


def _destination_label(city: str, country: str) -> str:
    return f"{city}, {country}"


async def _select_destinations(
    db: AsyncSession, wanted: Sequence[tuple[str, str]] | None, report: PregenerateReport
) -> list[Destination]:
    query = select(Destination).order_by(Destination.country, Destination.city)
    if wanted:
        query = query.where(tuple_(Destination.city, Destination.country).in_(list(wanted)))
    destinations = list(await db.scalars(query))
    found = {(d.city, d.country) for d in destinations}
    report.unknown_destinations = [
        _destination_label(*pair) for pair in wanted or [] if pair not in found
    ]
    return destinations


async def _existing_keys(db: AsyncSession, kinds: Sequence[str]) -> set[tuple]:
    rows = await db.execute(
        select(
            AIContent.kind,
            AIContent.destination_id,
            AIContent.mobility_type,
            AIContent.locale,
            AIContent.prompt_version,
        ).where(AIContent.kind.in_(kinds))
    )
    return {
        (kind, destination_id, mobility_type, locale)
        for kind, destination_id, mobility_type, locale, version in rows
        if version == KINDS[kind].prompt_version
    }


def _jobs(
    kinds: Sequence[str],
    destinations: Sequence[Destination],
    types: Sequence[str],
    locales: Sequence[str],
) -> list[Job]:
    jobs = []
    for kind in kinds:
        kind_types = types if KINDS[kind].per_mobility_type else [""]
        for destination in destinations:
            for mobility_type in kind_types:
                for locale in locales:
                    jobs.append(Job(kind, destination, mobility_type, locale))
    return jobs


async def pregenerate(
    sessions: async_sessionmaker[AsyncSession],
    router: AIRouter | None,
    *,
    kinds: Sequence[str],
    locales: Sequence[str],
    types: Sequence[str],
    destinations: Sequence[tuple[str, str]] | None = None,
    concurrency: int = 1,
    max_items: int | None = None,
    force: bool = False,
    dry_run: bool = False,
    echo: Callable[[str], None] = print,
) -> PregenerateReport:
    started = time.monotonic()
    report = PregenerateReport()
    async with sessions() as db:
        selected = await _select_destinations(db, destinations, report)
        existing = set() if force else await _existing_keys(db, kinds)
    jobs = []
    for job in _jobs(kinds, selected, types, locales):
        key = (job.kind, job.destination.id, job.mobility_type, job.locale)
        if key in existing:
            report.skipped += 1
        else:
            jobs.append(job)
    if max_items is not None:
        jobs = jobs[:max_items]
    report.planned = len(jobs)

    if dry_run:
        for job in jobs:
            echo(f"planned {job.label()}")
        report.duration_s = time.monotonic() - started
        return report

    semaphore = asyncio.Semaphore(concurrency)

    async def run(job: Job) -> None:
        async with semaphore:
            spec = KINDS[job.kind]
            try:
                result = await router.generate(
                    spec.build_request(job.destination, job.mobility_type, job.locale)
                )
                async with sessions() as db:
                    await store_content(
                        db,
                        kind=job.kind,
                        destination_id=job.destination.id,
                        locale=job.locale,
                        mobility_type=job.mobility_type,
                        prompt_version=spec.prompt_version,
                        payload=result.parsed.model_dump(mode="json"),
                        provider=result.provider,
                        model=result.model,
                    )
            except AIUnavailable as exc:
                report.failed += 1
                echo(f"failed {job.label()}: {exc}")
                return
            except Exception as exc:
                report.failed += 1
                logger.exception("Pre-generation failed for %s", job.label())
                echo(f"failed {job.label()}: {type(exc).__name__}")
                return
            report.generated += 1
            echo(f"ok {job.label()} ({result.provider}, {result.latency_ms} ms)")

    await asyncio.gather(*(run(job) for job in jobs))
    report.duration_s = time.monotonic() - started
    return report


async def export_content(
    db: AsyncSession, out_dir: Path, *, kinds: Sequence[str], locales: Sequence[str]
) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for kind in kinds:
        version = KINDS[kind].prompt_version
        for locale in locales:
            rows = await db.execute(
                select(AIContent, Destination)
                .join(Destination, Destination.id == AIContent.destination_id)
                .where(
                    AIContent.kind == kind,
                    AIContent.locale == locale,
                    AIContent.prompt_version == version,
                )
                .order_by(Destination.country, Destination.city, AIContent.mobility_type)
            )
            document = {
                "promptVersion": version,
                "kind": kind,
                "locale": locale,
                "items": [
                    {
                        "destination": {"city": destination.city, "country": destination.country},
                        "mobilityType": content.mobility_type,
                        "provider": content.provider,
                        "model": content.model,
                        "payload": content.payload,
                    }
                    for content, destination in rows.all()
                ],
            }
            path = out_dir / f"{kind}.{locale}.json"
            path.write_text(
                json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            written.append(path)
    return written


def _read_document(path: Path) -> dict | None:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(document, dict):
        return None
    if document.get("kind") not in KINDS or document.get("locale") not in SUPPORTED_LOCALES:
        return None
    if not isinstance(document.get("promptVersion"), int):
        return None
    if not isinstance(document.get("items"), list):
        return None
    return document


async def import_content(db: AsyncSession, in_dir: Path, *, keep_existing: bool) -> ImportReport:
    report = ImportReport()
    destinations = {(d.city, d.country): d.id for d in await db.scalars(select(Destination))}
    for path in sorted(in_dir.glob("*.json")):
        document = _read_document(path)
        if document is None:
            report.invalid += 1
            logger.warning("Skipped %s: not an AI content export", path.name)
            continue
        kind, locale, version = document["kind"], document["locale"], document["promptVersion"]
        schema = KINDS[kind].schema
        for item in document["items"]:
            try:
                place = item["destination"]
                key = (place["city"], place["country"])
                mobility_type = item.get("mobilityType", "")
                payload = schema.model_validate(item["payload"]).model_dump(mode="json")
                provider, model = item["provider"], item["model"]
            except (KeyError, TypeError, ValidationError):
                report.invalid += 1
                continue
            destination_id = destinations.get(key)
            if destination_id is None:
                label = _destination_label(*key)
                if label not in report.unknown_destinations:
                    report.unknown_destinations.append(label)
                continue
            if keep_existing:
                existing = await db.scalar(
                    select(AIContent.id).where(
                        AIContent.kind == kind,
                        AIContent.destination_id == destination_id,
                        AIContent.mobility_type == mobility_type,
                        AIContent.locale == locale,
                        AIContent.prompt_version == version,
                    )
                )
                if existing is not None:
                    report.skipped += 1
                    continue
            await store_content(
                db,
                kind=kind,
                destination_id=destination_id,
                locale=locale,
                mobility_type=mobility_type,
                prompt_version=version,
                payload=payload,
                provider=provider,
                model=model,
            )
            report.imported += 1
    return report
