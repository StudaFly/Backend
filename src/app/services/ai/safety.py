import re
from collections.abc import Iterator

from pydantic import BaseModel

from src.app.services.ai.errors import AIInvalidOutput

_TLDS = (
    "com|org|net|edu|gov|int|info|io|app|dev|co|eu|uk|us|ca|au|nz|jp|kr|cn|sg|in|br|ar|mx|ma|"
    "fr|es|de|it|pt|nl|be|at|ch|dk|fi|se|no|ie|pl|cz|hu|gr|ro|bg|hr|si|sk|lt|lv|ee|lu|mt|cy|is"
)

_URL_PREFIX = re.compile(r"https?://|\bwww\.", re.IGNORECASE)
_DOMAIN = re.compile(rf"\b[A-Za-z0-9][A-Za-z0-9-]*(?:\.[A-Za-z0-9-]+)*\.(?:{_TLDS})\b")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DIGIT_RUN = re.compile(r"\+?\(?\d[\d\s().-]*\d")
_HTML = re.compile(r"<\s*/?\s*[a-zA-Z][^>]*>|&[a-zA-Z]+;|&#\d+;")
_MARKDOWN = re.compile(
    r"\*\*|__|`|\[[^\]]*\]\([^)]*\)|^\s*#{1,6}\s|^\s*[-*+]\s|^\s*\d+[.)]\s|^\s*>\s",
    re.MULTILINE,
)


def _has_phone_number(text: str) -> bool:
    return any(sum(c.isdigit() for c in match) >= 7 for match in _DIGIT_RUN.findall(text))


def _unsafe_reason(text: str) -> str | None:
    if _EMAIL.search(text):
        return "unsafe_email"
    if _URL_PREFIX.search(text) or _DOMAIN.search(text):
        return "unsafe_url"
    if _has_phone_number(text):
        return "unsafe_phone"
    if _HTML.search(text):
        return "unsafe_html"
    if _MARKDOWN.search(text):
        return "unsafe_markdown"
    return None


def _walk(value) -> Iterator[str | list]:
    if isinstance(value, BaseModel):
        for name in type(value).model_fields:
            yield from _walk(getattr(value, name))
    elif isinstance(value, list):
        yield value
        for item in value:
            yield from _walk(item)
    elif isinstance(value, str):
        yield value


def _list_keys(items: list) -> list[str]:
    keys = []
    for item in items:
        if isinstance(item, str):
            keys.append(item)
        elif isinstance(item, BaseModel) and isinstance(getattr(item, "title", None), str):
            keys.append(item.title)
    return [" ".join(key.casefold().split()) for key in keys]


def check_content(payload: BaseModel) -> None:
    for value in _walk(payload):
        if isinstance(value, list):
            keys = _list_keys(value)
            if len(keys) != len(set(keys)):
                raise AIInvalidOutput("duplicate")
            continue
        if not value.strip():
            raise AIInvalidOutput("empty_text")
        reason = _unsafe_reason(value)
        if reason:
            raise AIInvalidOutput(reason)
