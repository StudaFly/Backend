from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, Field, create_model

from src.app.services.ai.schemas import (
    ChecklistPayload,
    ContentModel,
    DeparturePlanPayload,
    Description,
    GuidePayload,
    GuideSection,
    GuideStep,
    TaskDescription,
    Tip,
    TipsPayload,
    Title,
)

REFERENCE_LOCALE = "fr"


class _TaskText(ContentModel):
    title: Title
    description: TaskDescription


class _StepText(ContentModel):
    title: Title
    description: Description


def _exactly(count: int):
    return Field(min_length=count, max_length=count)


def _checklist_schema(original: ChecklistPayload) -> type[ContentModel]:
    return create_model(
        "ChecklistTranslation",
        __base__=ContentModel,
        tasks=(list[_TaskText], _exactly(len(original.tasks))),
    )


def _checklist_texts(original: ChecklistPayload) -> dict:
    return {"tasks": [{"title": t.title, "description": t.description} for t in original.tasks]}


def _checklist_merge(original: ChecklistPayload, texts: BaseModel) -> ChecklistPayload:
    return ChecklistPayload(
        tasks=[
            task.model_copy(update={"title": text.title, "description": text.description})
            for task, text in zip(original.tasks, texts.tasks, strict=True)
        ]
    )


def _plan_schema(original: DeparturePlanPayload) -> type[ContentModel]:
    return create_model(
        "DeparturePlanTranslation",
        __base__=ContentModel,
        steps=(list[_StepText], _exactly(len(original.steps))),
    )


def _plan_texts(original: DeparturePlanPayload) -> dict:
    return {"steps": [{"title": s.title, "description": s.description} for s in original.steps]}


def _plan_merge(original: DeparturePlanPayload, texts: BaseModel) -> DeparturePlanPayload:
    return DeparturePlanPayload(
        steps=[
            step.model_copy(update={"title": text.title, "description": text.description})
            for step, text in zip(original.steps, texts.steps, strict=True)
        ]
    )


def _guide_schema(original: GuidePayload) -> type[ContentModel]:
    return create_model(
        "GuideTranslation",
        __base__=ContentModel,
        overview=(GuideSection, ...),
        housing=(GuideSection, ...),
        transport=(GuideSection, ...),
        health=(GuideSection, ...),
        culture=(GuideSection, ...),
        key_steps=(list[GuideStep], _exactly(len(original.key_steps))),
    )


def _whole(original: BaseModel) -> dict:
    return original.model_dump(mode="json")


def _guide_merge(original: GuidePayload, texts: BaseModel) -> GuidePayload:
    return GuidePayload.model_validate(texts.model_dump(mode="json"))


def _tips_schema(original: TipsPayload) -> type[ContentModel]:
    return create_model(
        "TipsTranslation",
        __base__=ContentModel,
        saving=(list[Tip], _exactly(len(original.saving))),
        cultural=(list[Tip], _exactly(len(original.cultural))),
        daily=(list[Tip], _exactly(len(original.daily))),
    )


def _tips_merge(original: TipsPayload, texts: BaseModel) -> TipsPayload:
    return TipsPayload.model_validate(texts.model_dump(mode="json"))


@dataclass(frozen=True)
class TranslationSpec:
    label: str
    example: dict
    schema: Callable[[BaseModel], type[ContentModel]]
    texts: Callable[[BaseModel], dict]
    merge: Callable[[BaseModel, BaseModel], BaseModel]

    def rebuild(self, original: BaseModel, translated: BaseModel) -> BaseModel | None:
        try:
            texts = self.schema(original).model_validate(self.texts(translated))
        except ValueError:
            return None
        return self.merge(original, texts)


TRANSLATIONS: dict[str, TranslationSpec] = {
    "checklist": TranslationSpec(
        label="preparation checklist",
        example={
            "tasks": [
                {
                    "title": "Check your passport's expiry date",
                    "description": "Some countries ask for a passport valid well beyond your "
                    "stay. Check the date now and renew it if needed.",
                }
            ]
        },
        schema=_checklist_schema,
        texts=_checklist_texts,
        merge=_checklist_merge,
    ),
    "departure_plan": TranslationSpec(
        label="departure-day plan",
        example={
            "steps": [
                {
                    "title": "Print your boarding pass",
                    "description": "Keep a paper copy as well as the one on your phone.",
                }
            ]
        },
        schema=_plan_schema,
        texts=_plan_texts,
        merge=_plan_merge,
    ),
    "guide": TranslationSpec(
        label="destination guide",
        example={
            "overview": {"title": "Overview", "content": "A lively student city by the sea."},
            "key_steps": [
                {
                    "title": "Open a local bank account",
                    "description": "Bring your passport and your enrolment certificate.",
                    "timing": "First week",
                }
            ],
        },
        schema=_guide_schema,
        texts=_whole,
        merge=_guide_merge,
    ),
    "tips": TranslationSpec(
        label="saving, cultural and daily tips",
        example={
            "saving": ["Buy a monthly transport pass instead of single tickets."],
            "cultural": ["Lunch is usually eaten later than in France."],
            "daily": ["Note your deadlines in one place today."],
        },
        schema=_tips_schema,
        texts=_whole,
        merge=_tips_merge,
    ),
}
