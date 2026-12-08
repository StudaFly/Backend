from uuid import UUID

from fastapi import APIRouter, Depends, Path
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.dependencies import require_premium
from src.app.core.locale import get_request_locale
from src.app.db.session import get_db
from src.app.models.user import User
from src.app.schemas.common import ResponseBase
from src.app.schemas.departure_plan import STEP_ID_PATTERN, DeparturePlan
from src.app.services import departure_plan_service

router = APIRouter()


@router.get("/{mobility_id}/departure-plan", response_model=ResponseBase[DeparturePlan])
async def get_departure_plan(
    mobility_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_premium),
    locale: str = Depends(get_request_locale),
) -> ResponseBase[DeparturePlan]:
    plan = await departure_plan_service.get_departure_plan(db, current_user.id, mobility_id, locale)
    return ResponseBase(data=plan, message="OK")


@router.put("/{mobility_id}/departure-plan/checks/{step_id}", status_code=204)
async def check_departure_step(
    mobility_id: UUID,
    step_id: str = Path(pattern=STEP_ID_PATTERN),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_premium),
) -> None:
    await departure_plan_service.check_step(db, current_user.id, mobility_id, step_id)


@router.delete("/{mobility_id}/departure-plan/checks/{step_id}", status_code=204)
async def uncheck_departure_step(
    mobility_id: UUID,
    step_id: str = Path(pattern=STEP_ID_PATTERN),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_premium),
) -> None:
    await departure_plan_service.uncheck_step(db, current_user.id, mobility_id, step_id)
