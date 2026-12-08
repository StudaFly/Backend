"""Fake AI routers for the DB tests (no network, recorded requests) and linked content storage."""

import json

from src.app.services import ai_content_service
from src.app.services.ai.errors import AIUnavailable
from src.app.services.ai.schemas import (
    ChecklistPayload,
    DeparturePlanPayload,
    GuidePayload,
    TipsPayload,
)
from src.app.services.ai.translation import REFERENCE_LOCALE
from src.app.services.ai.types import AIResult

from tests.unit.ai.fakes import checklist_data, departure_plan_data, guide_data, tips_data


def _result(parsed, provider: str) -> AIResult:
    return AIResult(
        parsed=parsed,
        provider=provider,
        model="fake-model",
        latency_ms=5,
        prompt_tokens=10,
        completion_tokens=20,
    )


def checklist_result(count: int = 20, provider: str = "fake") -> AIResult:
    return _result(ChecklistPayload.model_validate(checklist_data(count)), provider)


def translated_title(title: str, language: str) -> str:
    return f"[{language}] {title}"


def _translated(value, language: str):
    if isinstance(value, str):
        return translated_title(value, language)
    if isinstance(value, list):
        return [_translated(item, language) for item in value]
    return {key: _translated(item, language) for key, item in value.items()}


def _translation(request):
    source = json.loads(request.user.split("\n", 1)[1])
    language = request.system.split("Write every text value in ", 1)[1].split(".", 1)[0]
    return request.schema.model_validate(_translated(source, language))


PAYLOADS = {
    "checklist": lambda: ChecklistPayload.model_validate(checklist_data()),
    "guide": lambda: GuidePayload.model_validate(guide_data()),
    "tips": lambda: TipsPayload.model_validate(tips_data()),
    "departure_plan": lambda: DeparturePlanPayload.model_validate(departure_plan_data()),
}


class FakeRouter:
    def __init__(self, fail_when: str | None = None, always_fail: bool = False):
        self.fail_when = fail_when
        self.always_fail = always_fail
        self.calls: list[tuple] = []
        self.providers = ["fake"]

    async def generate(self, request, *, budget_s=None):
        self.calls.append((request, budget_s))
        if self.always_fail or (self.fail_when and self.fail_when in request.user):
            raise AIUnavailable([("fake", "AIProviderUnavailable")])
        if request.kind.endswith("_translation"):
            return _result(_translation(request), "fake")
        return _result(PAYLOADS[request.kind](), "fake")


async def store_ai_content(
    db,
    *,
    kind: str,
    destination_id,
    locale: str,
    payload: dict,
    mobility_type: str = "",
    provider: str = "ollama",
    model: str = "small",
):
    values = {
        "kind": kind,
        "destination_id": destination_id,
        "mobility_type": mobility_type,
        "prompt_version": ai_content_service.KINDS[kind].prompt_version,
        "provider": provider,
        "model": model,
    }
    source_id = None
    if locale != REFERENCE_LOCALE:
        reference = await ai_content_service.get_content(
            db,
            kind=kind,
            destination_id=destination_id,
            locale=REFERENCE_LOCALE,
            mobility_type=mobility_type,
        )
        if reference is None:
            reference = await ai_content_service.store_content(
                db, locale=REFERENCE_LOCALE, payload=payload, **values
            )
        source_id = reference.id
    return await ai_content_service.store_content(
        db, locale=locale, payload=payload, source_id=source_id, **values
    )
