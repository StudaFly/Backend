from src.app.services.ai.prompts.common import build_system_prompt, place_facts
from src.app.services.ai.schemas import TipsPayload
from src.app.services.ai.types import AIRequest

TIPS_PROMPT_VERSION = 2

_ROLE = (
    "You help students prepare a study or work stay abroad. You write short, practical tips "
    "about their destination city."
)

_GUIDANCE = """Tips requirements:
- saving: 6 to 10 tips to spend less in this city as a student (food, housing, transport, \
leisure, banking, student discounts), without prices.
- cultural: 6 to 10 tips about local customs, etiquette, language and social life that help a \
newcomer fit in.
- daily: 20 to 30 varied tips, each one readable on its own as the tip of the day, mixing \
preparation, budget, culture and everyday life in this destination.
- Each tip is one or two sentences, at most 200 characters. No two tips say the same thing.
- Each tip is specific to this city or country and says what to do, not just what to think \
about: a generic tip that would fit any destination is not wanted.
- No prices, rates or figures that change; when a rule depends on the situation, say where \
to check (the university, the town hall, the official body).
- Never recommend or name an app, a website or a private company."""

_EXAMPLE = {
    "saving": ["Cook with your flatmates and shop at local markets near closing time."],
    "cultural": ["People greet each other with two kisses on the cheek, starting on the right."],
    "daily": ["Learn a few words of the local language before you leave: people appreciate it."],
}


def build_tips_request(city: str, country: str, locale: str) -> AIRequest:
    return AIRequest(
        kind="tips",
        system=build_system_prompt(
            role=_ROLE,
            locale=locale,
            schema=TipsPayload,
            example=_EXAMPLE,
            guidance=_GUIDANCE,
        ),
        user=place_facts(city, country) + "\n\nWrite the tips for this student.",
        schema=TipsPayload,
        max_tokens=5000,
    )
