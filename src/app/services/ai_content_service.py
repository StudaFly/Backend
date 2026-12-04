import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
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
from src.app.services.ai.router import get_router
from src.app.services.ai.schemas import (
    ChecklistPayload,
    ContentModel,
    DeparturePlanPayload,
    GuidePayload,
    TipsPayload,
)
from src.app.services.ai.types import AIRequest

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
    return build_checklist_request(destination.city, _country(destination), mobility_type, locale)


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
        )
        .on_conflict_do_update(
            constraint="uq_ai_content_key",
            set_={
                "payload": payload,
                "provider": provider,
                "model": model,
                "created_at": func.now(),
            },
        )
        .returning(AIContent)
    )
    content = await db.scalar(statement, execution_options={"populate_existing": True})
    await db.commit()
    return content


async def _generate(
    db: AsyncSession,
    *,
    kind: str,
    destination: Destination,
    locale: str,
    mobility_type: str,
    budget_s: float | None,
) -> AIContent:
    spec = KINDS[kind]
    result = await get_router().generate(
        spec.build_request(destination, mobility_type, locale), budget_s=budget_s
    )
    return await store_content(
        db,
        kind=kind,
        destination_id=destination.id,
        locale=locale,
        mobility_type=mobility_type,
        prompt_version=spec.prompt_version,
        payload=result.parsed.model_dump(mode="json"),
        provider=result.provider,
        model=result.model,
    )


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
        return await _generate(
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
            return await _generate(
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


async def schedule_generation(
    *, kind: str, destination_id: UUID, locale: str, mobility_type: str = ""
) -> None:
    lock = f"ai:lock:{kind}:{destination_id}:{mobility_type}:{locale}"
    try:
        acquired = await cache_service.incr(lock, LOCK_TTL_S) == 1
    except Exception as exc:
        logger.warning("AI generation not scheduled, cache unavailable (%s)", type(exc).__name__)
        return
    if not acquired:
        return
    task = asyncio.create_task(
        generate_in_background(
            kind=kind, destination_id=destination_id, locale=locale, mobility_type=mobility_type
        )
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
