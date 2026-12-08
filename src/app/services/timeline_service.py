from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.app.core.exceptions import NotFoundError
from src.app.core.locale import DEFAULT_LOCALE
from src.app.models.mobility import Mobility
from src.app.models.task import Task
from src.app.schemas.task import TaskRead
from src.app.services import task_generation_service, task_locale_service


async def get_timeline(
    db: AsyncSession, user_id: UUID, mobility_id: UUID, locale: str = DEFAULT_LOCALE
) -> list[TaskRead]:
    result = await db.execute(
        select(Mobility)
        .options(selectinload(Mobility.destination))
        .where(Mobility.id == mobility_id, Mobility.user_id == user_id)
    )
    mobility = result.scalar_one_or_none()

    if not mobility:
        raise NotFoundError("Mobility not found")

    await task_generation_service.ensure_tasks(db, mobility, locale=locale)

    tasks_result = await db.execute(
        select(Task)
        .where(Task.mobility_id == mobility_id)
        .order_by(Task.deadline.asc().nulls_last(), Task.priority.asc())
    )
    tasks = tasks_result.scalars().all()
    await task_locale_service.localize_tasks(db, mobility, tasks, locale)
    return [TaskRead.model_validate(t) for t in tasks]
