import uuid
from typing import Literal

from src.app.core.locale import Locale
from src.app.schemas.common import StudaFlyBaseModel

GuideSource = Literal["curated", "mixed", "ai"]
GuidePartSource = Literal["curated", "ai"]


class GuideSection(StudaFlyBaseModel):
    key: str
    title: str
    content: str
    source: GuidePartSource


class GuideStep(StudaFlyBaseModel):
    title: str
    description: str
    timing: str


class GuideContent(StudaFlyBaseModel):
    destination_id: uuid.UUID
    city: str
    country: str
    locale: Locale
    source: GuideSource
    sections: list[GuideSection]
    tips: list[str] = []
    key_steps: list[GuideStep] = []
    key_steps_source: GuidePartSource | None = None
    emergency_contacts: dict[str, str] = {}
    useful_apps: list[str] = []
    ai_locked: bool = False
