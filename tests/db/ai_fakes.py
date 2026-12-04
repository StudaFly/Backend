"""Fake AI routers for the DB tests: no network, recorded requests."""

from src.app.services.ai.errors import AIUnavailable
from src.app.services.ai.schemas import ChecklistPayload
from src.app.services.ai.types import AIResult

from tests.unit.ai.fakes import checklist_data


def checklist_result(count: int = 20, provider: str = "fake") -> AIResult:
    return AIResult(
        parsed=ChecklistPayload.model_validate(checklist_data(count)),
        provider=provider,
        model="fake-model",
        latency_ms=5,
        prompt_tokens=10,
        completion_tokens=20,
    )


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
        return checklist_result()
