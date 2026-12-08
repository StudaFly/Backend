import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.config import settings
from src.app.db.session import AsyncSessionLocal
from src.app.models.ai_content import AIContent
from src.app.models.destination import Destination
from src.app.services import cache_service
from src.app.services.ai import quota
from src.app.services.ai.errors import AIUnavailable
from src.app.services.ai.prompts.checklist import CHECKLIST_PROMPT_VERSION, build_checklist_request
from src.app.services.ai.prompts.common import country_in_english
from src.app.services.ai.prompts.departure_plan import (
    DEPARTURE_PLAN_PROMPT_VERSION,
    build_departure_plan_request,
)
from src.app.services.ai.prompts.guide import GUIDE_PROMPT_VERSION, build_guide_request
from src.app.services.ai.prompts.tips import TIPS_PROMPT_VERSION, build_tips_request
from src.app.services.ai.prompts.translation import build_translation_request
from src.app.services.ai.router import AIRouter, get_router
from src.app.services.ai.schemas import (
    ChecklistPayload,
    ContentModel,
    DeparturePlanPayload,
    GuidePayload,
    TipsPayload,
)
from src.app.services.ai.translation import REFERENCE_LOCALE, TRANSLATIONS
from src.app.services.ai.types import AIRequest
from src.app.services.official_sources import sources_for

logger = logging.getLogger(__name__)

LOCK_TTL_S = 600


@dataclass(frozen=True)
class ContentKind:
    prompt_version: int
    schema: type[ContentModel]
    build_request: Callable[[Destination, str, str], AIRequest]
    per_mobility_type: bool


def _country(destination: Destination) -> str:
    return country_in_english(destination.country, destination.country_code)


def _checklist_request(destination: Destination, mobility_type: str, locale: str) -> AIRequest:
    return build_checklist_request(
        destination.city,
        _country(destination),
        mobility_type,
        locale,
        sources_for(destination.country_code, mobility_type),
    )


def _guide_request(destination: Destination, mobility_type: str, locale: str) -> AIRequest:
    return build_guide_request(destination.city, _country(destination), locale)


def _tips_request(destination: Destination, mobility_type: str, locale: str) -> AIRequest:
    return build_tips_request(destination.city, _country(destination), locale)


def _departure_plan_request(destination: Destination, mobility_type: str, locale: str) -> AIRequest:
    return build_departure_plan_request(
        destination.city, _country(destination), mobility_type, locale
    )


KINDS: dict[str, ContentKind] = {
    "checklist": ContentKind(
        prompt_version=CHECKLIST_PROMPT_VERSION,
        schema=ChecklistPayload,
        build_request=_checklist_request,
        per_mobility_type=True,
    ),
    "guide": ContentKind(
        prompt_version=GUIDE_PROMPT_VERSION,
        schema=GuidePayload,
        build_request=_guide_request,
        per_mobility_type=False,
    ),
    "tips": ContentKind(
        prompt_version=TIPS_PROMPT_VERSION,
        schema=TipsPayload,
        build_request=_tips_request,
        per_mobility_type=False,
    ),
    "departure_plan": ContentKind(
        prompt_version=DEPARTURE_PLAN_PROMPT_VERSION,
        schema=DeparturePlanPayload,
        build_request=_departure_plan_request,
        per_mobility_type=True,
    ),
}

_background_tasks: set[asyncio.Task] = set()


async def get_content(
    db: AsyncSession, *, kind: str, destination_id: UUID, locale: str, mobility_type: str = ""
) -> AIContent | None:
    return await db.scalar(
        select(AIContent).where(
            AIContent.kind == kind,
            AIContent.destination_id == destination_id,
            AIContent.mobility_type == mobility_type,
            AIContent.locale == locale,
            AIContent.prompt_version == KINDS[kind].prompt_version,
            or_(AIContent.locale == REFERENCE_LOCALE, AIContent.source_id.is_not(None)),
        )
    )


async def store_content(
    db: AsyncSession,
    *,
    kind: str,
    destination_id: UUID,
    locale: str,
    mobility_type: str,
    prompt_version: int,
    payload: dict,
    provider: str,
    model: str,
    source_id: UUID | None = None,
) -> AIContent:
    statement = (
        insert(AIContent)
        .values(
            id=uuid.uuid4(),
            kind=kind,
            destination_id=destination_id,
            mobility_type=mobility_type,
            locale=locale,
            prompt_version=prompt_version,
            payload=payload,
            provider=provider,
            model=model,
            source_id=source_id,
        )
        .on_conflict_do_update(
            constraint="uq_ai_content_key",
            set_={
                "payload": payload,
                "provider": provider,
                "model": model,
                "source_id": source_id,
                "created_at": func.now(),
            },
        )
        .returning(AIContent)
    )
    content = await db.scalar(statement, execution_options={"populate_existing": True})
    await db.execute(delete(AIContent).where(AIContent.source_id == content.id))
    await db.commit()
    return content


async def generate_reference(
    db: AsyncSession,
    *,
    kind: str,
    destination: Destination,
    mobility_type: str,
    budget_s: float | None,
    router: AIRouter | None = None,
) -> AIContent:
    spec = KINDS[kind]
    result = await (router or get_router()).generate(
        spec.build_request(destination, mobility_type, REFERENCE_LOCALE), budget_s=budget_s
    )
    return await store_content(
        db,
        kind=kind,
        destination_id=destination.id,
        locale=REFERENCE_LOCALE,
        mobility_type=mobility_type,
        prompt_version=spec.prompt_version,
        payload=result.parsed.model_dump(mode="json"),
        provider=result.provider,
        model=result.model,
    )


async def translate(
    db: AsyncSession,
    reference: AIContent,
    locale: str,
    *,
    budget_s: float | None,
    router: AIRouter | None = None,
) -> AIContent:
    original = KINDS[reference.kind].schema.model_validate(reference.payload)
    result = await (router or get_router()).generate(
        build_translation_request(reference.kind, original, locale), budget_s=budget_s
    )
    translated = TRANSLATIONS[reference.kind].merge(original, result.parsed)
    return await store_content(
        db,
        kind=reference.kind,
        destination_id=reference.destination_id,
        locale=locale,
        mobility_type=reference.mobility_type,
        prompt_version=reference.prompt_version,
        payload=translated.model_dump(mode="json"),
        provider=result.provider,
        model=result.model,
        source_id=reference.id,
    )


def _remaining(budget_s: float | None, started: float) -> float | None:
    return None if budget_s is None else max(0.0, budget_s - (time.monotonic() - started))


async def _produce(
    db: AsyncSession,
    *,
    kind: str,
    destination: Destination,
    locale: str,
    mobility_type: str,
    budget_s: float | None,
) -> AIContent:
    started = time.monotonic()
    reference = await get_content(
        db,
        kind=kind,
        destination_id=destination.id,
        locale=REFERENCE_LOCALE,
        mobility_type=mobility_type,
    )
    if reference is None:
        reference = await generate_reference(
            db, kind=kind, destination=destination, mobility_type=mobility_type, budget_s=budget_s
        )
    if locale == REFERENCE_LOCALE:
        return reference
    return await translate(db, reference, locale, budget_s=_remaining(budget_s, started))


async def get_or_generate(
    db: AsyncSession,
    *,
    kind: str,
    destination: Destination,
    locale: str,
    mobility_type: str = "",
    budget_s: float | None,
    user_id: UUID | None = None,
) -> AIContent | None:
    content = await get_content(
        db, kind=kind, destination_id=destination.id, locale=locale, mobility_type=mobility_type
    )
    if content is not None or not settings.AI_ENABLED:
        return content
    if user_id is not None and not await quota.consume_user_quota(user_id):
        return None
    if not await quota.consume_global_quota():
        return None
    try:
        return await _produce(
            db,
            kind=kind,
            destination=destination,
            locale=locale,
            mobility_type=mobility_type,
            budget_s=budget_s,
        )
    except AIUnavailable as exc:
        logger.warning("No AI %s for destination %s: %s", kind, destination.id, exc)
    await schedule_generation(
        kind=kind, destination_id=destination.id, locale=locale, mobility_type=mobility_type
    )
    return None


async def generate_in_background(
    *, kind: str, destination_id: UUID, locale: str, mobility_type: str = ""
) -> AIContent | None:
    try:
        async with AsyncSessionLocal() as db:
            existing = await get_content(
                db,
                kind=kind,
                destination_id=destination_id,
                locale=locale,
                mobility_type=mobility_type,
            )
            if existing is not None:
                return existing
            destination = await db.get(Destination, destination_id)
            if destination is None:
                return None
            return await _produce(
                db,
                kind=kind,
                destination=destination,
                locale=locale,
                mobility_type=mobility_type,
                budget_s=None,
            )
    except AIUnavailable as exc:
        logger.warning("Background AI %s failed for destination %s: %s", kind, destination_id, exc)
    except Exception:
        logger.exception("Background AI %s failed for destination %s", kind, destination_id)
    return None


async def _run_once(lock: str, start: Callable[[], Coroutine]) -> None:
    try:
        acquired = await cache_service.incr(lock, LOCK_TTL_S) == 1
    except Exception as exc:
        logger.warning("AI generation not scheduled, cache unavailable (%s)", type(exc).__name__)
        return
    if not acquired:
        return
    task = asyncio.create_task(start())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def schedule_generation(
    *, kind: str, destination_id: UUID, locale: str, mobility_type: str = ""
) -> None:
    await _run_once(
        f"ai:lock:{kind}:{destination_id}:{mobility_type}:{locale}",
        lambda: generate_in_background(
            kind=kind, destination_id=destination_id, locale=locale, mobility_type=mobility_type
        ),
    )


def parse_checklist(payload: dict, label: str) -> ChecklistPayload | None:
    try:
        return ChecklistPayload.model_validate(payload)
    except ValidationError:
        logger.warning("Stored checklist %s does not match the schema", label)
        return None


async def reference_of(db: AsyncSession, content: AIContent) -> AIContent | None:
    if content.source_id is None:
        return content if content.locale == REFERENCE_LOCALE else None
    return await db.get(AIContent, content.source_id)


async def content_in_locale(db: AsyncSession, content: AIContent, locale: str) -> AIContent | None:
    if content.locale == locale:
        return content
    reference = await reference_of(db, content)
    if reference is None or reference.locale == locale:
        return reference
    return await db.scalar(
        select(AIContent).where(AIContent.source_id == reference.id, AIContent.locale == locale)
    )


async def translate_now(
    db: AsyncSession, content: AIContent, locale: str, *, budget_s: float | None, user_id: UUID
) -> AIContent | None:
    reference = await reference_of(db, content)
    if reference is None or not settings.AI_ENABLED:
        return None
    if not await quota.consume_user_quota(user_id):
        return None
    if not await quota.consume_global_quota():
        return None
    try:
        return await translate(db, reference, locale, budget_s=budget_s)
    except AIUnavailable as exc:
        logger.warning("No %s translation of %s %s: %s", locale, reference.kind, reference.id, exc)
    await _run_once(
        f"ai:lock:translation:{reference.id}:{locale}",
        lambda: translate_in_background(reference_id=reference.id, locale=locale),
    )
    return None


async def translate_in_background(*, reference_id: UUID, locale: str) -> AIContent | None:
    try:
        async with AsyncSessionLocal() as db:
            reference = await db.get(AIContent, reference_id)
            if reference is None:
                return None
            existing = await content_in_locale(db, reference, locale)
            if existing is not None:
                return existing
            return await translate(db, reference, locale, budget_s=None)
    except AIUnavailable as exc:
        logger.warning("Background translation of %s failed: %s", reference_id, exc)
    except Exception:
        logger.exception("Background translation of %s failed", reference_id)
    return None
