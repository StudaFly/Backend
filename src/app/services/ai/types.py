from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel


@dataclass(frozen=True)
class AIRequest:
    kind: str
    system: str
    user: str
    schema: type[BaseModel]
    max_tokens: int
    temperature: float = 0.3


@dataclass(frozen=True)
class AIResult:
    parsed: BaseModel
    provider: str
    model: str
    latency_ms: int
    prompt_tokens: int | None
    completion_tokens: int | None


class AIProvider(Protocol):
    name: str
    background_only: bool
    timeout_s: float

    async def generate(self, request: AIRequest, *, timeout_s: float) -> AIResult:
        ...
