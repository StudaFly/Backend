import asyncio
import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.app.core.locale import SUPPORTED_LOCALES
from src.app.models.ai_content import AIContent
from src.app.models.destination import Destination
from src.app.services.ai.errors import AIUnavailable
from src.app.services.ai.router import AIRouter
from src.app.services.ai.translation import REFERENCE_LOCALE, TRANSLATIONS
from src.app.services.ai_content_service import (
    KINDS,
    generate_reference,
    get_content,
    store_content,
    translate,
)

logger = logging.getLogger(__name__)

AI_CONTENT_DIR = Path(__file__).resolve().parents[1] / "data" / "ai_content"


@dataclass(frozen=True)
class Job:
    kind: str
    destination: Destination
    mobility_type: str
    locale: str

    @property
    def is_reference(self) -> bool:
        return self.locale == REFERENCE_LOCALE

    def label(self) -> str:
        action = "generate" if self.is_reference else "translate"
        parts = [action, self.kind, self.locale, self.destination.city, self.mobility_type]
        return " ".join(part for part in parts if part)


@dataclass
class PregenerateReport:
    planned: int = 0
    generated: int = 0
    translated: int = 0
    skipped: int = 0
    failed: int = 0
    unknown_destinations: list[str] = field(default_factory=list)
    duration_s: float = 0.0


@dataclass
class ImportReport:
    imported: int = 0
    skipped: int = 0
    invalid: int = 0
    untranslated: int = 0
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


async def _existing_keys(db: AsyncSession, kinds: Sequence[str]) -> dict[tuple, bool]:
    rows = await db.execute(
        select(
            AIContent.kind,
            AIContent.destination_id,
            AIContent.mobility_type,
            AIContent.locale,
            AIContent.prompt_version,
            AIContent.source_id,
        ).where(AIContent.kind.in_(kinds))
    )
    return {
        (kind, destination_id, mobility_type, locale): locale == REFERENCE_LOCALE
        or source_id is not None
        for kind, destination_id, mobility_type, locale, version, source_id in rows
        if version == KINDS[kind].prompt_version
    }


def _group_jobs(
    kind: str,
    destination: Destination,
    mobility_type: str,
    locales: Sequence[str],
    existing: dict[tuple, bool],
    force: bool,
) -> list[Job]:
    key = (kind, destination.id, mobility_type)
    reference_missing = (*key, REFERENCE_LOCALE) not in existing
    regenerate = reference_missing or (force and REFERENCE_LOCALE in locales)
    jobs = [Job(kind, destination, mobility_type, REFERENCE_LOCALE)] if regenerate else []
    for locale in locales:
        if locale != REFERENCE_LOCALE and (
            regenerate or force or not existing.get((*key, locale), False)
        ):
            jobs.append(Job(kind, destination, mobility_type, locale))
    return jobs


def _groups(
    kinds: Sequence[str],
    destinations: Sequence[Destination],
    types: Sequence[str],
    locales: Sequence[str],
    existing: dict[tuple, bool],
    force: bool,
) -> list[list[Job]]:
    groups = []
    for kind in kinds:
        kind_types = types if KINDS[kind].per_mobility_type else [""]
        for destination in destinations:
            for mobility_type in kind_types:
                groups.append(
                    _group_jobs(kind, destination, mobility_type, locales, existing, force)
                )
    return groups


def _truncate(groups: list[list[Job]], max_items: int | None) -> list[list[Job]]:
    if max_items is None:
        return groups
    kept, left = [], max_items
    for group in groups:
        if left <= 0:
            break
        kept.append(group[:left])
        left -= len(kept[-1])
    return kept


async def _run_job(
    db: AsyncSession, router: AIRouter | None, job: Job
) -> tuple[AIContent | None, str]:
    if job.is_reference:
        content = await generate_reference(
            db,
            kind=job.kind,
            destination=job.destination,
            mobility_type=job.mobility_type,
            budget_s=None,
            router=router,
        )
        return content, content.provider
    reference = await get_content(
        db,
        kind=job.kind,
        destination_id=job.destination.id,
        locale=REFERENCE_LOCALE,
        mobility_type=job.mobility_type,
    )
    if reference is None:
        return None, "no French reference"
    content = await translate(db, reference, job.locale, budget_s=None, router=router)
    return content, content.provider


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
        existing = await _existing_keys(db, kinds)
    groups = _groups(kinds, selected, types, locales, existing, force)
    requested = (
        sum(len(types if KINDS[kind].per_mobility_type else [""]) for kind in kinds)
        * len(selected)
        * len(locales)
    )
    planned_groups = [group for group in _truncate(groups, max_items) if group]
    report.planned = sum(len(group) for group in planned_groups)
    report.skipped = requested - sum(
        1 for group in groups for job in group if job.locale in locales
    )

    if dry_run:
        for group in planned_groups:
            for job in group:
                echo(f"planned {job.label()}")
        report.duration_s = time.monotonic() - started
        return report

    semaphore = asyncio.Semaphore(concurrency)

    async def run(group: list[Job]) -> None:
        async with semaphore:
            for position, job in enumerate(group):
                job_started = time.monotonic()
                try:
                    async with sessions() as db:
                        content, detail = await _run_job(db, router, job)
                except AIUnavailable as exc:
                    content, detail = None, str(exc)
                except Exception as exc:
                    logger.exception("Pre-generation failed for %s", job.label())
                    content, detail = None, type(exc).__name__
                if content is None:
                    report.failed += len(group) - position
                    echo(f"failed {job.label()}: {detail}")
                    return
                if job.is_reference:
                    report.generated += 1
                else:
                    report.translated += 1
                elapsed_ms = int((time.monotonic() - job_started) * 1000)
                echo(f"ok {job.label()} ({detail}, {elapsed_ms} ms)")

    await asyncio.gather(*(run(group) for group in planned_groups))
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
                    or_(AIContent.locale == REFERENCE_LOCALE, AIContent.source_id.is_not(None)),
                )
                .order_by(Destination.country, Destination.city, AIContent.mobility_type)
            )
            document = {
                "promptVersion": version,
                "kind": kind,
                "locale": locale,
                **({} if locale == REFERENCE_LOCALE else {"translatedFrom": REFERENCE_LOCALE}),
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


def _import_order(path: Path) -> tuple[bool, str]:
    return (not path.name.endswith(f".{REFERENCE_LOCALE}.json"), path.name)


async def _reference_for(
    db: AsyncSession, kind: str, destination_id: UUID, mobility_type: str, version: int
) -> AIContent | None:
    return await db.scalar(
        select(AIContent).where(
            AIContent.kind == kind,
            AIContent.destination_id == destination_id,
            AIContent.mobility_type == mobility_type,
            AIContent.locale == REFERENCE_LOCALE,
            AIContent.prompt_version == version,
        )
    )


async def _already_served(
    db: AsyncSession, kind: str, destination_id: UUID, mobility_type: str, locale: str, version: int
) -> bool:
    existing = await db.scalar(
        select(AIContent).where(
            AIContent.kind == kind,
            AIContent.destination_id == destination_id,
            AIContent.mobility_type == mobility_type,
            AIContent.locale == locale,
            AIContent.prompt_version == version,
        )
    )
    return existing is not None and (locale == REFERENCE_LOCALE or existing.source_id is not None)


async def import_content(db: AsyncSession, in_dir: Path, *, keep_existing: bool) -> ImportReport:
    report = ImportReport()
    destinations = {(d.city, d.country): d.id for d in await db.scalars(select(Destination))}
    for path in sorted(in_dir.glob("*.json"), key=_import_order):
        document = _read_document(path)
        if document is None:
            report.invalid += 1
            logger.warning("Skipped %s: not an AI content export", path.name)
            continue
        kind, locale, version = document["kind"], document["locale"], document["promptVersion"]
        is_reference = locale == REFERENCE_LOCALE
        if not is_reference and document.get("translatedFrom") != REFERENCE_LOCALE:
            report.untranslated += len(document["items"])
            logger.warning("Skipped %s: not translated from the French reference", path.name)
            continue
        schema = KINDS[kind].schema
        for item in document["items"]:
            try:
                place = item["destination"]
                key = (place["city"], place["country"])
                mobility_type = item.get("mobilityType", "")
                payload = schema.model_validate(item["payload"])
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
            if keep_existing and await _already_served(
                db, kind, destination_id, mobility_type, locale, version
            ):
                report.skipped += 1
                continue
            source_id = None
            if not is_reference:
                reference = await _reference_for(db, kind, destination_id, mobility_type, version)
                original = None if reference is None else schema.model_validate(reference.payload)
                payload = (
                    None if original is None else TRANSLATIONS[kind].rebuild(original, payload)
                )
                if payload is None:
                    report.untranslated += 1
                    continue
                source_id = reference.id
            await store_content(
                db,
                kind=kind,
                destination_id=destination_id,
                locale=locale,
                mobility_type=mobility_type,
                prompt_version=version,
                payload=payload.model_dump(mode="json"),
                provider=provider,
                model=model,
                source_id=source_id,
            )
            report.imported += 1
    return report
