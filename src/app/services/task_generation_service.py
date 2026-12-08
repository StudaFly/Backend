import json
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.app.core.config import settings
from src.app.core.exceptions import NotFoundError
from src.app.core.locale import DEFAULT_LOCALE
from src.app.models.destination import Destination
from src.app.models.mobility import Mobility
from src.app.models.task import Task
from src.app.schemas.task import ChecklistUpgrade
from src.app.services import ai_content_service
from src.app.services.ai.schemas import ChecklistPayload
from src.app.services.ai_content_service import parse_checklist
from src.app.services.entitlements import premium_for
from src.app.services.official_sources import (
    document_category_for,
    resolve_links,
    sources_for,
)
from src.app.services.task_refs import ai_ref, template_ref

TEMPLATES_PATH = Path(__file__).resolve().parents[1] / "data" / "task_templates.json"
VALID_CATEGORIES = {"admin", "finance", "housing", "health", "practical"}


@lru_cache(maxsize=1)
def load_templates() -> dict:
    with open(TEMPLATES_PATH, encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=1)
def templates_by_id() -> dict[str, dict]:
    return {template["id"]: template for template in load_templates()["tasks"]}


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
            source="template",
            content_ref=template_ref(template["id"]),
            document_category=template.get("document_category"),
        )
        for template in templates["tasks"]
        if _template_applies(template, mobility_type, zone)
    ]


def build_checklist_tasks(
    mobility: Mobility,
    destination: Destination,
    payload: ChecklistPayload,
    *,
    content_id: UUID | None = None,
    reference: ChecklistPayload | None = None,
    locale: str = DEFAULT_LOCALE,
    today: date | None = None,
) -> list[Task]:
    today = today or date.today()
    sources = sources_for(destination.country_code, mobility.type)
    titles = [task.title for task in (reference or payload).tasks]
    return [
        Task(
            mobility_id=mobility.id,
            title=item.title,
            description=item.description,
            category=item.category,
            deadline=compute_deadline(mobility.departure_date, item.days_before_departure, today),
            is_completed=False,
            priority=item.priority,
            source="ai",
            links=resolve_links(item.source_ids, sources, locale),
            document_category=document_category_for(item.source_ids, sources),
            content_ref=ai_ref(content_id, index, titles[index]) if content_id else None,
        )
        for index, item in enumerate(payload.tasks)
    ]


@dataclass(frozen=True)
class _AIChecklist:
    reference_id: UUID
    reference: ChecklistPayload
    payload: ChecklistPayload


async def _ai_checklist(
    db: AsyncSession, mobility: Mobility, destination: Destination, locale: str, user_id: UUID
) -> _AIChecklist | None:
    content = await ai_content_service.get_or_generate(
        db,
        kind="checklist",
        destination=destination,
        locale=locale,
        mobility_type=mobility.type,
        budget_s=settings.AI_SYNC_BUDGET_S,
        user_id=user_id,
    )
    reference = None if content is None else await ai_content_service.reference_of(db, content)
    if reference is None:
        return None
    payload = parse_checklist(content.payload, str(content.id))
    original = parse_checklist(reference.payload, str(reference.id))
    if payload is None or original is None:
        return None
    return _AIChecklist(reference_id=reference.id, reference=original, payload=payload)


def _checklist_tasks(
    mobility: Mobility, destination: Destination, checklist: _AIChecklist, locale: str
) -> list[Task]:
    return build_checklist_tasks(
        mobility,
        destination,
        checklist.payload,
        content_id=checklist.reference_id,
        reference=checklist.reference,
        locale=locale,
    )


async def build_tasks(
    db: AsyncSession,
    mobility: Mobility,
    destination: Destination,
    *,
    locale: str = DEFAULT_LOCALE,
    user_id: UUID,
    ai_access: bool,
) -> list[Task]:
    if ai_access:
        checklist = await _ai_checklist(db, mobility, destination, locale, user_id)
        if checklist is not None:
            return _checklist_tasks(mobility, destination, checklist, locale)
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
        db,
        mobility,
        mobility.destination,
        locale=locale,
        user_id=mobility.user_id,
        ai_access=(await premium_for(db, mobility.user_id)).active,
    )
    db.add_all(tasks)
    await db.commit()


async def upgrade_to_ai_checklist(
    db: AsyncSession, user_id: UUID, mobility_id: UUID, *, locale: str = DEFAULT_LOCALE
) -> ChecklistUpgrade:
    mobility = await db.scalar(
        select(Mobility)
        .options(selectinload(Mobility.destination))
        .where(Mobility.id == mobility_id, Mobility.user_id == user_id)
        .with_for_update(of=Mobility)
    )
    if mobility is None:
        raise NotFoundError("Mobility not found")
    tasks = (await db.scalars(select(Task).where(Task.mobility_id == mobility.id))).all()
    replaced = [task for task in tasks if task.source == "template" and not task.is_completed]
    if not replaced or any(task.source == "ai" for task in tasks):
        return ChecklistUpgrade(status="nothing_to_replace", removed=0, added=0)
    checklist = await _ai_checklist(db, mobility, mobility.destination, locale, user_id)
    if checklist is None:
        return ChecklistUpgrade(status="unavailable", removed=0, added=0)
    added = _checklist_tasks(mobility, mobility.destination, checklist, locale)
    for task in replaced:
        await db.delete(task)
    db.add_all(added)
    await db.commit()
    return ChecklistUpgrade(status="upgraded", removed=len(replaced), added=len(added))
