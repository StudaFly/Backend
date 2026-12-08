from typing import NamedTuple
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.exceptions import NotFoundError
from src.app.core.locale import DEFAULT_LOCALE
from src.app.models.destination import Destination
from src.app.schemas.guide import (
    GuideContent,
    GuidePartSource,
    GuideSection,
    GuideSource,
    GuideStep,
)
from src.app.services import ai_content_service
from src.app.services.ai.schemas import GuidePayload

CURATED_LOCALE = "fr"

SECTION_KEYS = ("overview", "housing", "transport", "health", "culture")

SECTION_TITLES = {
    "fr": {
        "overview": "Présentation",
        "housing": "Logement",
        "transport": "Transports",
        "health": "Santé",
        "culture": "Culture",
    },
    "en-GB": {
        "overview": "Overview",
        "housing": "Housing",
        "transport": "Transport",
        "health": "Health",
        "culture": "Culture",
    },
    "es": {
        "overview": "Presentación",
        "housing": "Alojamiento",
        "transport": "Transporte",
        "health": "Salud",
        "culture": "Cultura",
    },
}


async def _ai_guide(db: AsyncSession, destination_id: UUID, locale: str) -> GuidePayload | None:
    content = await ai_content_service.get_content(
        db, kind="guide", destination_id=destination_id, locale=locale
    )
    if content is None:
        return None
    try:
        return GuidePayload.model_validate(content.payload)
    except ValidationError:
        return None


async def has_guide(db: AsyncSession, destination: Destination) -> bool:
    if destination.guide_content:
        return True
    return await _ai_guide(db, destination.id, CURATED_LOCALE) is not None


def _curated_sections(curated: dict) -> dict[str, str]:
    return {
        key: curated[key]
        for key in SECTION_KEYS
        if isinstance(curated.get(key), str) and curated[key].strip()
    }


def _curated_steps(curated: dict) -> list[GuideStep]:
    return [
        GuideStep(title=step["title"], description=step["description"], timing=step["timing"])
        for step in curated.get("key_steps") or []
        if isinstance(step, dict) and {"title", "description", "timing"} <= step.keys()
    ]


def _ai_steps(ai: GuidePayload) -> list[GuideStep]:
    return [GuideStep(**step.model_dump()) for step in ai.key_steps]


def _source(used_curated: bool, used_ai: bool) -> GuideSource:
    if used_curated and used_ai:
        return "mixed"
    return "ai" if used_ai else "curated"


class MergedGuide(NamedTuple):
    sections: list[GuideSection]
    steps: list[GuideStep]
    steps_source: GuidePartSource | None
    source: GuideSource


def _merge(curated: dict, ai: GuidePayload | None, locale: str) -> MergedGuide:
    titles = SECTION_TITLES[locale]
    texts = {} if locale != CURATED_LOCALE else _curated_sections(curated)
    curated_steps = [] if locale != CURATED_LOCALE else _curated_steps(curated)
    used_curated = bool(texts or curated_steps)
    used_ai = False
    sections = []
    for key in SECTION_KEYS:
        if key in texts:
            sections.append(
                GuideSection(key=key, title=titles[key], content=texts[key], source="curated")
            )
        elif ai is not None:
            sections.append(
                GuideSection(
                    key=key, title=titles[key], content=getattr(ai, key).content, source="ai"
                )
            )
            used_ai = True
    steps = curated_steps
    steps_source: GuidePartSource | None = "curated" if steps else None
    if not steps and ai is not None:
        steps = _ai_steps(ai)
        steps_source = "ai" if steps else None
        used_ai = True
    return MergedGuide(sections, steps, steps_source, _source(used_curated, used_ai))


async def get_guide(
    db: AsyncSession, destination_id: UUID, locale: str = DEFAULT_LOCALE, *, ai_access: bool
) -> GuideContent:
    destination = await db.get(Destination, destination_id)
    if not destination:
        raise NotFoundError("Destination not found")
    curated = destination.guide_content or {}

    served = locale
    ai = await _ai_guide(db, destination.id, locale)
    if ai is None and locale != CURATED_LOCALE:
        served = CURATED_LOCALE
        ai = await _ai_guide(db, destination.id, CURATED_LOCALE)
    if not curated and ai is None:
        raise NotFoundError("No guide available for this destination")

    ai_locked = False
    if not ai_access:
        ai_locked = ai is not None and _merge(curated, ai, served).source != "curated"
        served, ai = CURATED_LOCALE, None
    merged = _merge(curated, ai, served)
    contacts = curated.get("useful_contacts") or {}
    return GuideContent(
        destination_id=destination.id,
        city=destination.city,
        country=destination.country,
        locale=served,
        source=merged.source,
        sections=merged.sections,
        tips=[tip for tip in curated.get("tips") or [] if isinstance(tip, str)]
        if served == CURATED_LOCALE
        else [],
        key_steps=merged.steps,
        key_steps_source=merged.steps_source,
        emergency_contacts={k: str(v) for k, v in contacts.items()},
        useful_apps=[app for app in curated.get("useful_apps") or [] if isinstance(app, str)],
        ai_locked=ai_locked,
    )
