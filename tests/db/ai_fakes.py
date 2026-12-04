"""Fake AI routers for the DB tests: no network, recorded requests."""

from src.app.services.ai.errors import AIUnavailable
from src.app.services.ai.schemas import (
    ChecklistPayload,
    DeparturePlanPayload,
    GuidePayload,
    TipsPayload,
)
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
        return _result(PAYLOADS[request.kind](), "fake")
