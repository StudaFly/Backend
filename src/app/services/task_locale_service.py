from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.config import settings
from src.app.models.ai_content import AIContent
from src.app.models.mobility import Mobility
from src.app.models.task import Task
from src.app.services import ai_content_service
from src.app.services.ai.schemas import ChecklistPayload
from src.app.services.ai_content_service import parse_checklist
from src.app.services.entitlements import premium_for
from src.app.services.official_sources import resolve_links, sources_for
from src.app.services.task_generation_service import templates_by_id
from src.app.services.task_refs import AIRef, fingerprint, parse_ai_ref, parse_template_ref


def _apply(task: Task, title: str, description: str | None, links: list[dict] | None) -> bool:
    if (task.title, task.description, task.links) == (title, description, links):
        return False
    task.title, task.description, task.links = title, description, links
    return True


def _localize_templates(tasks: Sequence[Task], locale: str) -> bool:
    templates = templates_by_id()
    changed = False
    for task in tasks:
        template = templates.get(parse_template_ref(task.content_ref) or "")
        if template is not None:
            changed |= _apply(
                task, template["title"][locale], template["description"][locale], task.links
            )
    return changed


def _still_matches(original: ChecklistPayload, ref: AIRef) -> bool:
    return 0 <= ref.index < len(original.tasks) and (
        fingerprint(original.tasks[ref.index].title) == ref.fingerprint
    )


async def _variant(
    db: AsyncSession, mobility: Mobility, source: AIContent, locale: str
) -> ChecklistPayload | None:
    variant = await ai_content_service.content_in_locale(db, source, locale)
    if variant is None and (await premium_for(db, mobility.user_id)).active:
        variant = await ai_content_service.translate_now(
            db, source, locale, budget_s=settings.AI_SYNC_BUDGET_S, user_id=mobility.user_id
        )
    return None if variant is None else parse_checklist(variant.payload, str(variant.id))


async def _localize_ai_tasks(
    db: AsyncSession, mobility: Mobility, tasks: Sequence[Task], locale: str
) -> bool:
    groups: dict[UUID, list[tuple[Task, AIRef]]] = {}
    for task in tasks:
        ref = parse_ai_ref(task.content_ref)
        if ref is not None:
            groups.setdefault(ref.content_id, []).append((task, ref))
    if not groups:
        return False
    changed = False
    sources = sources_for(mobility.destination.country_code, mobility.type)
    for content_id, items in groups.items():
        source = await db.get(AIContent, content_id)
        original = None if source is None else parse_checklist(source.payload, str(content_id))
        matching = [
            (task, ref) for task, ref in items if original and _still_matches(original, ref)
        ]
        if not matching:
            continue
        variant = await _variant(db, mobility, source, locale)
        if variant is None:
            continue
        for task, ref in matching:
            item = variant.tasks[ref.index]
            links = resolve_links(item.source_ids, sources, locale)
            changed |= _apply(task, item.title, item.description, links)
    return changed


async def localize_tasks(
    db: AsyncSession, mobility: Mobility, tasks: Sequence[Task], locale: str
) -> None:
    changed = _localize_templates(tasks, locale)
    changed |= await _localize_ai_tasks(db, mobility, tasks, locale)
    if changed:
        await db.commit()
