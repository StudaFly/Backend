import json
import logging
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.config import settings
from src.app.core.locale import DEFAULT_LOCALE
from src.app.models.destination import Destination
from src.app.models.mobility import Mobility
from src.app.models.task import Task
from src.app.services import ai_content_service
from src.app.services.ai.schemas import ChecklistPayload

logger = logging.getLogger(__name__)

TEMPLATES_PATH = Path(__file__).resolve().parents[1] / "data" / "task_templates.json"
VALID_CATEGORIES = {"admin", "finance", "housing", "health", "practical"}


@lru_cache(maxsize=1)
def load_templates() -> dict:
    with open(TEMPLATES_PATH, encoding="utf-8") as f:
        return json.load(f)


def compute_deadline(departure_date: date, days_before_departure: int, today: date) -> date:
    deadline = departure_date - timedelta(days=days_before_departure)
    if days_before_departure > 0 and deadline < today <= departure_date:
        return today
    return deadline


def _destination_zone(country: str, zones: dict[str, list[str]]) -> str:
    return "eu" if country in zones.get("eu", []) else "non_eu"


def _template_applies(template: dict, mobility_type: str, zone: str) -> bool:
    types = template.get("mobility_types")
    if types and mobility_type not in types:
        return False
    template_zone = template.get("zone")
    return template_zone is None or template_zone == zone


def build_template_tasks(
    mobility_id: UUID,
    mobility_type: str,
    departure_date: date,
    country: str,
    today: date | None = None,
    locale: str = DEFAULT_LOCALE,
) -> list[Task]:
    today = today or date.today()
    templates = load_templates()
    zone = _destination_zone(country, templates.get("zones", {}))
    return [
        Task(
            mobility_id=mobility_id,
            title=template["title"][locale],
            description=template["description"][locale],
            category=template["category"],
            deadline=compute_deadline(departure_date, template["days_before_departure"], today),
            is_completed=False,
            priority=template["priority"],
        )
        for template in templates["tasks"]
        if _template_applies(template, mobility_type, zone)
    ]


def build_checklist_tasks(
    mobility_id: UUID,
    departure_date: date,
    payload: ChecklistPayload,
    today: date | None = None,
) -> list[Task]:
    today = today or date.today()
    return [
        Task(
            mobility_id=mobility_id,
            title=item.title,
            description=item.description,
            category=item.category,
            deadline=compute_deadline(departure_date, item.days_before_departure, today),
            is_completed=False,
            priority=item.priority,
        )
        for item in payload.tasks
    ]


async def build_tasks(
    db: AsyncSession,
    mobility: Mobility,
    destination: Destination,
    *,
    locale: str = DEFAULT_LOCALE,
    user_id: UUID | None = None,
) -> list[Task]:
    content = await ai_content_service.get_or_generate(
        db,
        kind="checklist",
        destination=destination,
        locale=locale,
        mobility_type=mobility.type,
        budget_s=settings.AI_SYNC_BUDGET_S,
        user_id=user_id,
    )
    if content is not None:
        try:
            payload = ChecklistPayload.model_validate(content.payload)
        except ValidationError:
            logger.warning(
                "Stored checklist %s does not match the schema, using templates", content.id
            )
        else:
            return build_checklist_tasks(mobility.id, mobility.departure_date, payload)
    return build_template_tasks(
        mobility_id=mobility.id,
        mobility_type=mobility.type,
        departure_date=mobility.departure_date,
        country=destination.country,
        locale=locale,
    )


async def ensure_tasks(
    db: AsyncSession, mobility: Mobility, *, locale: str = DEFAULT_LOCALE
) -> None:
    count = await db.scalar(select(func.count(Task.id)).where(Task.mobility_id == mobility.id))
    if count:
        return
    tasks = await build_tasks(
        db, mobility, mobility.destination, locale=locale, user_id=mobility.user_id
    )
    db.add_all(tasks)
    await db.commit()
