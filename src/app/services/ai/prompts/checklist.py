from collections.abc import Sequence

from src.app.services.ai.prompts.common import build_system_prompt, destination_facts
from src.app.services.ai.schemas import ChecklistPayload
from src.app.services.ai.types import AIRequest
from src.app.services.official_sources import OfficialSource

CHECKLIST_PROMPT_VERSION = 2

_ROLE = (
    "You help students prepare a study or work stay abroad. You write the checklist of "
    "everything a student must do before leaving, adapted to the destination country and to "
    "the type of mobility. Each task must really help: the student should know what to do, "
    "how to do it and where to check, without searching elsewhere first."
)

_GUIDANCE = """Checklist requirements:
- Between 20 and 26 tasks, covering the five categories: admin, finance, housing, health, \
practical (at least two tasks each).
- Adapt the tasks to the country (entry and residence rules, health cover, banking, phone, \
housing market) and to the type of mobility (learning agreement, internship agreement, \
credits, double degree paperwork...). The student leaves from France: include the French \
side too (French health insurance, grants, documents to get before leaving).
- title: a short action, at most 80 characters.
- description: two to four short sentences, at most 450 characters. Say why the task matters, \
then how to do it concretely: which document, which office or person (the university's \
international office, the host company, the consulate, the town hall...), in which order. \
End with where to check when the rule depends on the situation.
- Never state a fee, a processing time, an amount, a threshold or a legal duration as a \
fact: they change. Tell the student where to check it instead.
- When you are not sure how a rule applies to this country, do not guess: say what to check \
and with whom.
- When a step depends on the student's nationality (visa, passport, residence), say so in \
a few words.
- source_ids: up to three ids taken only from the official sources listed in the request, the \
most useful first, and only when the page directly helps with the task. Never invent an id; \
leave the list empty when no source fits. The links are shown under the description, so never \
write them in the text.
- priority: 1 = critical or blocking, 2 = important, 3 = useful.
- days_before_departure: when the task should be done, in days before the departure day \
(0 = on the departure day). Tasks that take long (visa, passport, housing) come first."""

_EXAMPLE = {
    "tasks": [
        {
            "title": "Check your passport's expiry date",
            "description": "Some countries ask for a passport valid well beyond your stay, and "
            "a renewal takes time. Check the date now and book a town hall appointment if "
            "needed, with your ID photo and proof of address. The rule for your destination "
            "is in the travel advice page below.",
            "category": "admin",
            "priority": 1,
            "days_before_departure": 150,
            "source_ids": ["fr-passport"],
        }
    ]
}


def _sources_block(sources: Sequence[OfficialSource]) -> str:
    if not sources:
        return "Official sources you may cite: none. Leave every source_ids list empty."
    lines = [f"- {source.id}: {source.about}" for source in sources]
    return "Official sources you may cite (id: what the page covers):\n" + "\n".join(lines)


def build_checklist_request(
    city: str,
    country: str,
    mobility_type: str,
    locale: str,
    sources: Sequence[OfficialSource] = (),
) -> AIRequest:
    return AIRequest(
        kind="checklist",
        system=build_system_prompt(
            role=_ROLE,
            locale=locale,
            schema=ChecklistPayload,
            example=_EXAMPLE,
            guidance=_GUIDANCE,
        ),
        user=destination_facts(city, country, mobility_type)
        + "\n\n"
        + _sources_block(sources)
        + "\n\nWrite the preparation checklist for this student.",
        schema=ChecklistPayload,
        max_tokens=10000,
    )
