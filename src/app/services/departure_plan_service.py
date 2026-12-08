import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.exceptions import NotFoundError
from src.app.models.departure_step_check import DepartureStepCheck
from src.app.models.mobility import Mobility
from src.app.schemas.departure_plan import DeparturePlan, DeparturePlanSource, DeparturePlanStep
from src.app.services import ai_content_service
from src.app.services.ai.schemas import DeparturePlanPayload

TEMPLATES_PATH = Path(__file__).resolve().parents[1] / "data" / "departure_plan_templates.json"
TEMPLATE_ID_LOCALE = "en-GB"
DEPARTURE_TIME = time(12, 0)


class PlanItem(NamedTuple):
    id: str
    title: str
    description: str
    category: str
    hours_before_departure: int


@lru_cache(maxsize=1)
def load_templates() -> list[dict]:
    with open(TEMPLATES_PATH, encoding="utf-8") as f:
        return json.load(f)["steps"]


def step_id(index: int, reference_title: str) -> str:
    return f"{index}-{hashlib.sha256(reference_title.encode()).hexdigest()[:8]}"


def departure_moment(departure_date: date) -> datetime:
    return datetime.combine(departure_date, DEPARTURE_TIME, tzinfo=UTC)


def template_items(locale: str) -> list[PlanItem]:
    return [
        PlanItem(
            id=step_id(index, step["title"][TEMPLATE_ID_LOCALE]),
            title=step["title"][locale],
            description=step["description"][locale],
            category=step["category"],
            hours_before_departure=step["hours_before_departure"],
        )
        for index, step in enumerate(load_templates())
    ]


def ai_items(
    payload: DeparturePlanPayload, reference: DeparturePlanPayload | None = None
) -> list[PlanItem]:
    source = reference if reference and len(reference.steps) == len(payload.steps) else payload
    return [
        PlanItem(
            id=step_id(index, source.steps[index].title),
            title=step.title,
            description=step.description,
            category=step.category,
            hours_before_departure=step.hours_before_departure,
        )
        for index, step in enumerate(payload.steps)
    ]


def schedule(
    items: list[PlanItem], departure_date: date, checked: set[str]
) -> list[DeparturePlanStep]:
    start = departure_moment(departure_date)
    steps = [
        DeparturePlanStep(
            **item._asdict(),
            due_at=start - timedelta(hours=item.hours_before_departure),
            checked=item.id in checked,
        )
        for item in items
    ]
    return sorted(steps, key=lambda step: step.due_at)


async def _stored_plan(db: AsyncSession, mobility: Mobility, locale: str) -> list[PlanItem] | None:
    content = await ai_content_service.get_content(
        db,
        kind="departure_plan",
        destination_id=mobility.destination_id,
        locale=locale,
        mobility_type=mobility.type,
    )
    if content is None:
        return None
    reference = await ai_content_service.reference_of(db, content) or content
    try:
        payload = DeparturePlanPayload.model_validate(content.payload)
        original = DeparturePlanPayload.model_validate(reference.payload)
    except ValidationError:
        return None
    return ai_items(payload, original)


async def _owned_mobility(db: AsyncSession, user_id: UUID, mobility_id: UUID) -> Mobility:
    mobility = await db.scalar(
        select(Mobility).where(Mobility.id == mobility_id, Mobility.user_id == user_id)
    )
    if mobility is None:
        raise NotFoundError("Mobility not found")
    return mobility


async def checked_step_ids(db: AsyncSession, mobility_id: UUID) -> set[str]:
    rows = await db.scalars(
        select(DepartureStepCheck.step_id).where(DepartureStepCheck.mobility_id == mobility_id)
    )
    return set(rows)


async def check_step(db: AsyncSession, user_id: UUID, mobility_id: UUID, step_id: str) -> None:
    await _owned_mobility(db, user_id, mobility_id)
    await db.execute(
        insert(DepartureStepCheck)
        .values(mobility_id=mobility_id, step_id=step_id)
        .on_conflict_do_nothing(constraint="uq_departure_step_check_key")
    )
    await db.commit()


async def uncheck_step(db: AsyncSession, user_id: UUID, mobility_id: UUID, step_id: str) -> None:
    await _owned_mobility(db, user_id, mobility_id)
    await db.execute(
        delete(DepartureStepCheck).where(
            DepartureStepCheck.mobility_id == mobility_id, DepartureStepCheck.step_id == step_id
        )
    )
    await db.commit()


async def get_departure_plan(
    db: AsyncSession, user_id: UUID, mobility_id: UUID, locale: str
) -> DeparturePlan:
    mobility = await _owned_mobility(db, user_id, mobility_id)
    stored = await _stored_plan(db, mobility, locale)
    source: DeparturePlanSource = "template" if stored is None else "ai"
    items = template_items(locale) if stored is None else stored
    return DeparturePlan(
        locale=locale,
        source=source,
        departure_date=mobility.departure_date,
        departure_at=departure_moment(mobility.departure_date),
        steps=schedule(items, mobility.departure_date, await checked_step_ids(db, mobility.id)),
    )
