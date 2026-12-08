from src.app.core.locale import Locale
from src.app.schemas.common import StudaFlyBaseModel


class DestinationTips(StudaFlyBaseModel):
    locale: Locale
    saving: list[str]
    cultural: list[str]
    ai_locked: bool = False


class DailyTip(StudaFlyBaseModel):
    locale: Locale
    tip: str | None
    ai_locked: bool = False
