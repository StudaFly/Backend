from src.app.services.ai.prompts.common import build_system_prompt, destination_facts
from src.app.services.ai.schemas import DeparturePlanPayload
from src.app.services.ai.types import AIRequest

DEPARTURE_PLAN_PROMPT_VERSION = 1

_ROLE = (
    "You help students prepare a study or work stay abroad. You write the step-by-step plan "
    "of their last 48 hours before departure and of their first hours on arrival."
)

_GUIDANCE = """Departure plan requirements:
- Between 10 and 14 steps, in chronological order.
- Cover: documents and money to keep on you, luggage, getting to the airport or the station, \
check-in, the arrival, and the first things to do on site (local transport, getting to the \
accommodation, a local SIM card or mobile data).
- Adapt the steps to the country (entry formalities, payment habits, transport from the \
airport) and to the type of mobility.
- title: a short action, at most 80 characters. description: one or two sentences explaining \
why and how, at most 300 characters.
- hours_before_departure: when the step should be done, in hours before the departure \
(between 0 and 48; 0 = at departure time or on arrival).
- Never give opening hours, prices or phone numbers, and never give an emergency number."""

_EXAMPLE = {
    "steps": [
        {
            "title": "Put your passport and travel documents in your hand luggage",
            "description": "Keep them on you with a paper copy of your acceptance letter, in "
            "case your luggage gets lost.",
            "category": "admin",
            "hours_before_departure": 24,
        }
    ]
}


def build_departure_plan_request(
    city: str, country: str, mobility_type: str, locale: str
) -> AIRequest:
    return AIRequest(
        kind="departure_plan",
        system=build_system_prompt(
            role=_ROLE,
            locale=locale,
            schema=DeparturePlanPayload,
            example=_EXAMPLE,
            guidance=_GUIDANCE,
        ),
        user=destination_facts(city, country, mobility_type)
        + "\n\nWrite the departure plan for this student.",
        schema=DeparturePlanPayload,
        max_tokens=5000,
    )
