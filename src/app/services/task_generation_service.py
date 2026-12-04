import json
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.locale import DEFAULT_LOCALE
from src.app.models.destination import Destination
from src.app.models.mobility import Mobility
from src.app.models.task import Task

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


async def build_tasks(mobility: Mobility, destination: Destination) -> list[Task]:
    return build_template_tasks(
        mobility_id=mobility.id,
        mobility_type=mobility.type,
        departure_date=mobility.departure_date,
        country=destination.country,
    )


async def ensure_tasks(db: AsyncSession, mobility: Mobility) -> None:
    count = await db.scalar(select(func.count(Task.id)).where(Task.mobility_id == mobility.id))
    if count:
        return
    db.add_all(await build_tasks(mobility, mobility.destination))
    await db.commit()
