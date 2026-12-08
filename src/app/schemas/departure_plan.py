from datetime import date, datetime
from typing import Literal

from src.app.core.locale import Locale
from src.app.schemas.common import StudaFlyBaseModel
from src.app.schemas.task import TaskCategory

DeparturePlanSource = Literal["ai", "template"]
STEP_ID_PATTERN = r"^\d{1,3}-[0-9a-f]{8}$"


class DeparturePlanStep(StudaFlyBaseModel):
    id: str
    title: str
    description: str
    category: TaskCategory
    hours_before_departure: int
    due_at: datetime
    checked: bool


class DeparturePlan(StudaFlyBaseModel):
    locale: Locale
    source: DeparturePlanSource
    departure_date: date
    departure_at: datetime
    steps: list[DeparturePlanStep]
