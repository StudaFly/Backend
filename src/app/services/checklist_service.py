from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.app.core.exceptions import NotFoundError
from src.app.core.locale import DEFAULT_LOCALE
from src.app.models.mobility import Mobility
from src.app.models.task import Task
from src.app.schemas.task import TaskCreate, TaskRead, TaskUpdate
from src.app.services import task_generation_service, task_locale_service


async def _get_mobility_for_user(db: AsyncSession, user_id: UUID, mobility_id: UUID) -> Mobility:
    result = await db.execute(
        select(Mobility)
        .options(selectinload(Mobility.destination))
        .where(Mobility.id == mobility_id, Mobility.user_id == user_id)
    )
    mobility = result.scalar_one_or_none()
    if not mobility:
        raise NotFoundError("Mobility not found")
    return mobility


async def _get_task_for_user(db: AsyncSession, user_id: UUID, task_id: UUID) -> Task:
    result = await db.execute(
        select(Task)
        .join(Mobility, Task.mobility_id == Mobility.id)
        .options(selectinload(Task.mobility))
        .where(Task.id == task_id, Mobility.user_id == user_id)
    )
    task = result.scalar_one_or_none()
    if not task:
        raise NotFoundError("Task not found")
    return task


async def list_tasks(
    db: AsyncSession, user_id: UUID, mobility_id: UUID, locale: str = DEFAULT_LOCALE
) -> list[TaskRead]:
    mobility = await _get_mobility_for_user(db, user_id, mobility_id)
    await task_generation_service.ensure_tasks(db, mobility, locale=locale)

    result = await db.execute(
        select(Task)
        .where(Task.mobility_id == mobility_id)
        .order_by(Task.priority.asc(), Task.deadline.asc().nulls_last())
    )
    tasks = result.scalars().all()
    await task_locale_service.localize_tasks(db, mobility, tasks, locale)
    return [TaskRead.model_validate(t) for t in tasks]


async def create_task(
    db: AsyncSession, user_id: UUID, mobility_id: UUID, payload: TaskCreate
) -> TaskRead:
    await _get_mobility_for_user(db, user_id, mobility_id)
    task = Task(
        mobility_id=mobility_id,
        title=payload.title,
        description=payload.description,
        category=payload.category,
        deadline=payload.deadline,
        is_completed=False,
        priority=payload.priority,
        source="custom",
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    return TaskRead.model_validate(task)


async def update_task(
    db: AsyncSession, user_id: UUID, task_id: UUID, payload: TaskUpdate
) -> TaskRead:
    task = await _get_task_for_user(db, user_id, task_id)
    changes = payload.model_dump(exclude_unset=True)
    if changes.get("title") not in (None, task.title):
        task.source = "custom"
    if any(
        field in changes and changes[field] != getattr(task, field)
        for field in ("title", "description")
    ):
        task.content_ref = None
    for field, value in changes.items():
        setattr(task, field, value)
    await db.commit()
    await db.refresh(task)
    return TaskRead.model_validate(task)


async def complete_task(db: AsyncSession, user_id: UUID, task_id: UUID) -> TaskRead:
    task = await _get_task_for_user(db, user_id, task_id)
    task.is_completed = not task.is_completed
    await db.commit()
    await db.refresh(task)
    return TaskRead.model_validate(task)


async def delete_task(db: AsyncSession, user_id: UUID, task_id: UUID) -> None:
    task = await _get_task_for_user(db, user_id, task_id)
    await db.delete(task)
    await db.commit()
