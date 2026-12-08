from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.dependencies import get_ai_access, get_current_user
from src.app.core.locale import get_request_locale
from src.app.db.session import get_db
from src.app.models.user import User
from src.app.schemas.common import ResponseBase
from src.app.schemas.tips import DailyTip, DestinationTips
from src.app.services import tips_service

destination_router = APIRouter()
mobility_router = APIRouter()


@destination_router.get("/{destination_id}/tips", response_model=ResponseBase[DestinationTips])
async def get_tips(
    destination_id: UUID,
    db: AsyncSession = Depends(get_db),
    locale: str = Depends(get_request_locale),
    ai_access: bool = Depends(get_ai_access),
) -> ResponseBase[DestinationTips]:
    tips = await tips_service.get_tips(db, destination_id, locale, ai_access=ai_access)
    return ResponseBase(data=tips, message="OK")


@mobility_router.get("/{mobility_id}/daily-tip", response_model=ResponseBase[DailyTip])
async def get_daily_tip(
    mobility_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    locale: str = Depends(get_request_locale),
    ai_access: bool = Depends(get_ai_access),
) -> ResponseBase[DailyTip]:
    tip = await tips_service.get_daily_tip(
        db, current_user.id, mobility_id, locale, ai_access=ai_access
    )
    return ResponseBase(data=tip, message="OK")
