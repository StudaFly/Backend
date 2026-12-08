from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Category = Literal["admin", "finance", "housing", "health", "practical"]
Title = Annotated[str, Field(min_length=1, max_length=120)]
Description = Annotated[str, Field(min_length=1, max_length=400)]
Tip = Annotated[str, Field(min_length=1, max_length=220)]
TaskDescription = Annotated[str, Field(min_length=1, max_length=600)]
SourceId = Annotated[str, Field(min_length=1, max_length=60)]


class ContentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ChecklistTask(ContentModel):
    title: Title
    description: TaskDescription
    category: Category
    priority: int = Field(ge=1, le=3)
    days_before_departure: int = Field(ge=0, le=365)
    source_ids: list[SourceId] = Field(default_factory=list, max_length=3)

    @field_validator("source_ids")
    @classmethod
    def _unique_ids(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class ChecklistPayload(ContentModel):
    tasks: list[ChecklistTask] = Field(min_length=18, max_length=30)


class GuideSection(ContentModel):
    title: Title
    content: str = Field(min_length=1, max_length=1500)


class GuideStep(ContentModel):
    title: Title
    description: Description
    timing: str = Field(min_length=1, max_length=40)


class GuidePayload(ContentModel):
    overview: GuideSection
    housing: GuideSection
    transport: GuideSection
    health: GuideSection
    culture: GuideSection
    key_steps: list[GuideStep] = Field(min_length=3, max_length=10)


class TipsPayload(ContentModel):
    saving: list[Tip] = Field(min_length=6, max_length=10)
    cultural: list[Tip] = Field(min_length=6, max_length=10)
    daily: list[Tip] = Field(min_length=20, max_length=30)


class DepartureStep(ContentModel):
    title: Title
    description: Description
    category: Category
    hours_before_departure: int = Field(ge=0, le=72)


class DeparturePlanPayload(ContentModel):
    steps: list[DepartureStep] = Field(min_length=8, max_length=20)
