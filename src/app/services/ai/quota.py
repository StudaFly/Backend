import logging
from datetime import UTC, datetime
from uuid import UUID

from src.app.core.config import settings
from src.app.services import cache_service

logger = logging.getLogger(__name__)

_DAY_S = 86400


def _today() -> str:
    return datetime.now(UTC).strftime("%Y%m%d")


async def _consume(key: str, limit: int) -> bool:
    try:
        count = await cache_service.incr(key, _DAY_S)
    except Exception as exc:
        logger.warning("AI quota not enforced, cache unavailable (%s)", type(exc).__name__)
        return True
    return count <= limit


async def consume_user_quota(user_id: UUID | str) -> bool:
    return await _consume(f"ai:quota:user:{user_id}:{_today()}", settings.AI_USER_DAILY_LIMIT)


async def consume_global_quota() -> bool:
    return await _consume(f"ai:quota:global:{_today()}", settings.AI_GLOBAL_DAILY_LIMIT)
