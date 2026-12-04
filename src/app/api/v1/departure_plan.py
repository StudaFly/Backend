from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.dependencies import get_current_user
from src.app.core.locale import get_request_locale
from src.app.db.session import get_db
from src.app.models.user import User
from src.app.schemas.common import ResponseBase
from src.app.schemas.departure_plan import DeparturePlan
from src.app.services import departure_plan_service

router = APIRouter()


@router.get("/{mobility_id}/departure-plan", response_model=ResponseBase[DeparturePlan])
async def get_departure_plan(
    mobility_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    locale: str = Depends(get_request_locale),
) -> ResponseBase[DeparturePlan]:
    plan = await departure_plan_service.get_departure_plan(db, current_user.id, mobility_id, locale)
    return ResponseBase(data=plan, message="OK")
