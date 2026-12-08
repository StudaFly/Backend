from datetime import UTC, date, datetime
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.exceptions import NotFoundError
from src.app.models.destination import Destination
from src.app.models.mobility import Mobility
from src.app.schemas.tips import DailyTip, DestinationTips
from src.app.services import ai_content_service
from src.app.services.ai.schemas import TipsPayload

EPOCH = date(1970, 1, 1)


async def _stored_tips(db: AsyncSession, destination_id: UUID, locale: str) -> TipsPayload | None:
    content = await ai_content_service.get_content(
        db, kind="tips", destination_id=destination_id, locale=locale
    )
    if content is None:
        return None
    try:
        return TipsPayload.model_validate(content.payload)
    except ValidationError:
        return None


async def get_tips(
    db: AsyncSession, destination_id: UUID, locale: str, *, ai_access: bool
) -> DestinationTips:
    if await db.get(Destination, destination_id) is None:
        raise NotFoundError("Destination not found")
    tips = await _stored_tips(db, destination_id, locale)
    if tips is None:
        return DestinationTips(locale=locale, saving=[], cultural=[])
    if not ai_access:
        return DestinationTips(
            locale=locale, saving=[], cultural=[], ai_locked=bool(tips.saving or tips.cultural)
        )
    return DestinationTips(locale=locale, saving=tips.saving, cultural=tips.cultural)


def pick_daily(tips: list[str], mobility_id: UUID, today: date) -> str:
    return tips[((today - EPOCH).days + mobility_id.int) % len(tips)]


async def get_daily_tip(
    db: AsyncSession,
    user_id: UUID,
    mobility_id: UUID,
    locale: str,
    *,
    ai_access: bool,
    today: date | None = None,
) -> DailyTip:
    destination_id = await db.scalar(
        select(Mobility.destination_id).where(
            Mobility.id == mobility_id, Mobility.user_id == user_id
        )
    )
    if destination_id is None:
        raise NotFoundError("Mobility not found")
    tips = await _stored_tips(db, destination_id, locale)
    if tips is None or not tips.daily:
        return DailyTip(locale=locale, tip=None)
    if not ai_access:
        return DailyTip(locale=locale, tip=None, ai_locked=True)
    return DailyTip(
        locale=locale, tip=pick_daily(tips.daily, mobility_id, today or datetime.now(UTC).date())
    )
