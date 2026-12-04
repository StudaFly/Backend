import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.exceptions import NotFoundError
from src.app.models.mobility import Mobility
from src.app.schemas.departure_plan import DeparturePlan, DeparturePlanSource, DeparturePlanStep
from src.app.services import ai_content_service
from src.app.services.ai.schemas import DeparturePlanPayload

TEMPLATES_PATH = Path(__file__).resolve().parents[1] / "data" / "departure_plan_templates.json"
REFERENCE_LOCALE = "en-GB"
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
            id=step_id(index, step["title"][REFERENCE_LOCALE]),
            title=step["title"][locale],
            description=step["description"][locale],
            category=step["category"],
            hours_before_departure=step["hours_before_departure"],
        )
        for index, step in enumerate(load_templates())
    ]


def ai_items(payload: DeparturePlanPayload) -> list[PlanItem]:
    return [
        PlanItem(
            id=step_id(index, step.title),
            title=step.title,
            description=step.description,
            category=step.category,
            hours_before_departure=step.hours_before_departure,
        )
        for index, step in enumerate(payload.steps)
    ]


def schedule(items: list[PlanItem], departure_date: date) -> list[DeparturePlanStep]:
    start = departure_moment(departure_date)
    steps = [
        DeparturePlanStep(
            **item._asdict(), due_at=start - timedelta(hours=item.hours_before_departure)
        )
        for item in items
    ]
    return sorted(steps, key=lambda step: step.due_at)


async def _stored_plan(
    db: AsyncSession, mobility: Mobility, locale: str
) -> DeparturePlanPayload | None:
    content = await ai_content_service.get_content(
        db,
        kind="departure_plan",
        destination_id=mobility.destination_id,
        locale=locale,
        mobility_type=mobility.type,
    )
    if content is None:
        return None
    try:
        return DeparturePlanPayload.model_validate(content.payload)
    except ValidationError:
        return None


async def get_departure_plan(
    db: AsyncSession, user_id: UUID, mobility_id: UUID, locale: str
) -> DeparturePlan:
    mobility = await db.scalar(
        select(Mobility).where(Mobility.id == mobility_id, Mobility.user_id == user_id)
    )
    if mobility is None:
        raise NotFoundError("Mobility not found")
    payload = await _stored_plan(db, mobility, locale)
    source: DeparturePlanSource = "template" if payload is None else "ai"
    items = template_items(locale) if payload is None else ai_items(payload)
    return DeparturePlan(
        locale=locale,
        source=source,
        departure_date=mobility.departure_date,
        departure_at=departure_moment(mobility.departure_date),
        steps=schedule(items, mobility.departure_date),
    )
