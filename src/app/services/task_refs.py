import hashlib
from dataclasses import dataclass
from uuid import UUID

TEMPLATE_PREFIX = "template:"
AI_PREFIX = "ai:"


@dataclass(frozen=True)
class AIRef:
    content_id: UUID
    index: int
    fingerprint: str


def fingerprint(title: str) -> str:
    return hashlib.sha256(title.encode("utf-8")).hexdigest()[:12]


def template_ref(template_id: str) -> str:
    return f"{TEMPLATE_PREFIX}{template_id}"


def ai_ref(content_id: UUID, index: int, title: str) -> str:
    return f"{AI_PREFIX}{content_id}:{index}:{fingerprint(title)}"


def parse_template_ref(ref: str | None) -> str | None:
    if not ref or not ref.startswith(TEMPLATE_PREFIX):
        return None
    return ref.removeprefix(TEMPLATE_PREFIX) or None


def parse_ai_ref(ref: str | None) -> AIRef | None:
    if not ref or not ref.startswith(AI_PREFIX):
        return None
    try:
        content_id, index, digest = ref.removeprefix(AI_PREFIX).split(":")
        return AIRef(UUID(content_id), int(index), digest)
    except ValueError:
        return None
