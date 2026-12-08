import json

from pydantic import BaseModel

LANGUAGE_NAMES = {
    "en-GB": "British English",
    "fr": "French",
    "es": "Spanish (Spain)",
}

TONES = {
    "en-GB": 'Speak to the student directly as "you", informally, warmly and concretely.',
    "fr": 'Address the student with the informal "tu" (never "vous"), warmly and concretely.',
    "es": 'Address the student with the informal "tú" (never "usted"), warmly and concretely.',
}

MOBILITY_TYPE_NAMES = {
    "erasmus": "Erasmus exchange",
    "stage": "internship abroad",
    "semestre": "semester abroad",
    "double_diplome": "double degree programme",
}

COUNTRY_NAMES = {
    "AR": "Argentina",
    "AT": "Austria",
    "AU": "Australia",
    "BE": "Belgium",
    "CA": "Canada",
    "CN": "China",
    "CZ": "Czech Republic",
    "DE": "Germany",
    "DK": "Denmark",
    "ES": "Spain",
    "FI": "Finland",
    "FR": "France",
    "GB": "United Kingdom",
    "GR": "Greece",
    "HU": "Hungary",
    "IE": "Ireland",
    "IT": "Italy",
    "JP": "Japan",
    "KR": "South Korea",
    "MA": "Morocco",
    "MX": "Mexico",
    "NL": "Netherlands",
    "PL": "Poland",
    "PT": "Portugal",
    "SE": "Sweden",
    "SG": "Singapore",
    "US": "United States",
}

CONSTRAINTS = """Rules:
- Reply with one JSON object that matches the JSON schema below, and nothing else: no prose, \
no Markdown, no code fence.
- Plain text only in every string: no Markdown, no HTML, no bullet characters.
- Never include a link, a web address, an email address or a phone number.
- Never give a precise amount of money, visa duration or legal threshold: these change. When a \
rule depends on the situation, tell the student to check the official source or their \
university.
- Never invent the name of an organisation, a website or an app. Only name well-known official \
bodies or documents when you are sure they exist.
- Never write two items with the same title."""


def country_in_english(country: str, country_code: str | None) -> str:
    return COUNTRY_NAMES.get((country_code or "").upper(), country)


def build_system_prompt(
    *, role: str, locale: str, schema: type[BaseModel], example: dict, guidance: str
) -> str:
    language = LANGUAGE_NAMES[locale]
    return "\n\n".join(
        [
            role,
            f"Write every text value in {language}. {TONES[locale]}",
            guidance,
            CONSTRAINTS,
            "JSON schema:\n" + json.dumps(schema.model_json_schema(), separators=(",", ":")),
            f"Format example (shortened, in English; your answer must be in {language}):\n"
            + json.dumps(example, ensure_ascii=False),
        ]
    )


STUDENT_CONTEXT = (
    "Student: enrolled in a French higher-education institution and leaving from France. "
    "Their nationality is unknown."
)


def place_facts(city: str, country: str) -> str:
    return (
        f"{STUDENT_CONTEXT}\n"
        f"Destination city: {city} (the name may be written in French)\n"
        f"Destination country: {country}"
    )


def destination_facts(city: str, country: str, mobility_type: str) -> str:
    return f"{place_facts(city, country)}\nMobility: {MOBILITY_TYPE_NAMES[mobility_type]}"
