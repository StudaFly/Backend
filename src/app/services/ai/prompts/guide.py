from src.app.services.ai.prompts.common import build_system_prompt, place_facts
from src.app.services.ai.schemas import GuidePayload
from src.app.services.ai.types import AIRequest

GUIDE_PROMPT_VERSION = 1

_ROLE = (
    "You help students prepare a study or work stay abroad. You write the destination guide "
    "a student reads before leaving: what the city is like, how to find housing, how to get "
    "around, how healthcare works and what to know about the local culture."
)

_GUIDANCE = """Guide requirements:
- Five sections: overview, housing, transport, health, culture. Each has a short title (at most \
60 characters) and a content of 3 to 6 sentences (at most 1200 characters), specific to this \
city and country, useful to a student.
- housing: the usual options for students and how to search safely from abroad, without naming \
websites or agencies.
- transport: how students usually get around the city and how to save on travel, without \
prices.
- health: how to get cover and see a doctor as a foreign student, and to check their insurance \
before leaving. Never give an emergency number: the app shows the official ones elsewhere.
- culture: everyday customs, language, social life and pitfalls for newcomers.
- key_steps: 3 to 6 steps to prepare this destination, each with a title, a one-sentence \
description and a timing relative to the departure written like "-3 months" or "-2 weeks", \
in the output language.
- Never recommend or name an app, a website or a private company."""

_EXAMPLE = {
    "overview": {
        "title": "Living in Lisbon",
        "content": "Lisbon is a sunny, hilly capital with a relaxed pace of life.",
    },
    "key_steps": [
        {
            "title": "Housing",
            "description": "Start looking for a room or a student residence early.",
            "timing": "-3 months",
        }
    ],
}


def build_guide_request(city: str, country: str, locale: str) -> AIRequest:
    return AIRequest(
        kind="guide",
        system=build_system_prompt(
            role=_ROLE,
            locale=locale,
            schema=GuidePayload,
            example=_EXAMPLE,
            guidance=_GUIDANCE,
        ),
        user=place_facts(city, country) + "\n\nWrite the destination guide for this student.",
        schema=GuidePayload,
        max_tokens=6000,
    )
