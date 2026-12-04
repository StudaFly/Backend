from src.app.services.ai.prompts.common import build_system_prompt, destination_facts
from src.app.services.ai.schemas import ChecklistPayload
from src.app.services.ai.types import AIRequest

CHECKLIST_PROMPT_VERSION = 1

_ROLE = (
    "You help students prepare a study or work stay abroad. You write the checklist of "
    "everything a student must do before leaving, adapted to the destination country and to "
    "the type of mobility."
)

_GUIDANCE = """Checklist requirements:
- Between 20 and 26 tasks, covering the five categories: admin, finance, housing, health, \
practical (at least two tasks each).
- Adapt the tasks to the country (entry and residence rules, health cover, banking, phone, \
housing market) and to the type of mobility (learning agreement, internship agreement, \
credits, double degree paperwork...).
- title: a short action, at most 80 characters. description: one or two sentences explaining \
why and how, at most 300 characters.
- priority: 1 = critical or blocking, 2 = important, 3 = useful.
- days_before_departure: when the task should be done, in days before the departure day \
(0 = on the departure day). Tasks that take long (visa, passport, housing) come first."""

_EXAMPLE = {
    "tasks": [
        {
            "title": "Check your passport's expiry date",
            "description": "It must stay valid for your whole stay. A renewal can take several "
            "weeks, so check it now.",
            "category": "admin",
            "priority": 1,
            "days_before_departure": 150,
        }
    ]
}


def build_checklist_request(city: str, country: str, mobility_type: str, locale: str) -> AIRequest:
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
        + "\n\nWrite the preparation checklist for this student.",
        schema=ChecklistPayload,
        max_tokens=8000,
    )
