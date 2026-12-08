from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.dependencies import get_current_user, require_premium
from src.app.core.locale import get_request_locale
from src.app.db.session import get_db
from src.app.models.user import User
from src.app.schemas.common import ResponseBase
from src.app.schemas.task import ChecklistUpgrade, TaskCreate, TaskRead, TaskUpdate
from src.app.services import checklist_service, task_generation_service

mobility_router = APIRouter()

task_router = APIRouter()


@mobility_router.get("/{mobility_id}/tasks", response_model=ResponseBase[list[TaskRead]])
async def list_tasks(
    mobility_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    locale: str = Depends(get_request_locale),
) -> ResponseBase[list[TaskRead]]:
    tasks = await checklist_service.list_tasks(
        db, user_id=current_user.id, mobility_id=mobility_id, locale=locale
    )
    return ResponseBase(data=tasks, message="Tasks retrieved successfully")


@mobility_router.post(
    "/{mobility_id}/tasks", response_model=ResponseBase[TaskRead], status_code=201
)
async def create_task(
    mobility_id: UUID,
    payload: TaskCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ResponseBase[TaskRead]:
    task = await checklist_service.create_task(
        db, user_id=current_user.id, mobility_id=mobility_id, payload=payload
    )
    return ResponseBase(data=task, message="Task created successfully")


@mobility_router.post(
    "/{mobility_id}/tasks/ai-upgrade", response_model=ResponseBase[ChecklistUpgrade]
)
async def upgrade_to_ai_checklist(
    mobility_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_premium),
    locale: str = Depends(get_request_locale),
) -> ResponseBase[ChecklistUpgrade]:
    result = await task_generation_service.upgrade_to_ai_checklist(
        db, user_id=current_user.id, mobility_id=mobility_id, locale=locale
    )
    return ResponseBase(data=result, message="OK")


@task_router.patch("/tasks/{task_id}", response_model=ResponseBase[TaskRead])
async def update_task(
    task_id: UUID,
    payload: TaskUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ResponseBase[TaskRead]:
    task = await checklist_service.update_task(
        db, user_id=current_user.id, task_id=task_id, payload=payload
    )
    return ResponseBase(data=task, message="Task updated successfully")


@task_router.patch("/tasks/{task_id}/complete", response_model=ResponseBase[TaskRead])
async def complete_task(
    task_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ResponseBase[TaskRead]:
    task = await checklist_service.complete_task(db, user_id=current_user.id, task_id=task_id)
    return ResponseBase(data=task, message="Task marked as completed")


@task_router.delete("/tasks/{task_id}", status_code=204)
async def delete_task(
    task_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    await checklist_service.delete_task(db, user_id=current_user.id, task_id=task_id)
