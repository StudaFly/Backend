import json

from pydantic import BaseModel

from src.app.services.ai.prompts.common import LANGUAGE_NAMES, build_system_prompt
from src.app.services.ai.translation import REFERENCE_LOCALE, TRANSLATIONS
from src.app.services.ai.types import AIRequest

_GUIDANCE = """Translation requirements:
- Translate every text value of the request and keep the exact same JSON structure: same \
keys, same lists in the same order, and exactly as many items in each list as the request.
- Write the names of official bodies and documents the way they are usually written in the \
target language, or keep their original name when there is no usual translation.
- Keep every text within the length limits of the JSON schema.
- Add nothing and remove nothing: no new advice, no new figure, no link."""


def build_translation_request(kind: str, original: BaseModel, locale: str) -> AIRequest:
    spec = TRANSLATIONS[kind]
    schema = spec.schema(original)
    source_language = LANGUAGE_NAMES[REFERENCE_LOCALE]
    role = (
        f"You translate the {spec.label} written in {source_language} for a student who goes "
        "abroad. You keep the meaning, the advice and the level of detail of every item, and "
        "you write natural text, not a word-for-word translation."
    )
    return AIRequest(
        kind=f"{kind}_translation",
        system=build_system_prompt(
            role=role, locale=locale, schema=schema, example=spec.example, guidance=_GUIDANCE
        ),
        user=f"Content to translate from {source_language}:\n"
        + json.dumps(spec.texts(original), ensure_ascii=False),
        schema=schema,
        max_tokens=10000,
        temperature=0.2,
    )
