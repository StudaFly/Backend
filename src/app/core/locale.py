from typing import Literal, get_args

from fastapi import Depends, Header, Query

from src.app.core.dependencies import get_optional_user

Locale = Literal["en-GB", "fr", "es"]

SUPPORTED_LOCALES: tuple[str, ...] = get_args(Locale)
DEFAULT_LOCALE = "fr"

_LANGUAGES = {"en": "en-GB", "fr": "fr", "es": "es"}


def normalize_locale(value: str | None) -> str | None:
    if not value:
        return None
    language = value.strip().replace("_", "-").split("-", 1)[0].lower()
    return _LANGUAGES.get(language)


def _accept_language_tags(header: str | None) -> list[str]:
    if not header:
        return []
    return [part.split(";", 1)[0].strip() for part in header.split(",")]


def resolve_locale(
    *,
    explicit: str | None = None,
    user_locale: str | None = None,
    accept_language: str | None = None,
) -> str:
    for candidate in (explicit, user_locale, *_accept_language_tags(accept_language)):
        locale = normalize_locale(candidate)
        if locale:
            return locale
    return DEFAULT_LOCALE


async def get_request_locale(
    locale: str | None = Query(default=None),
    accept_language: str | None = Header(default=None),
    user=Depends(get_optional_user),
) -> str:
    return resolve_locale(
        explicit=locale,
        user_locale=user.locale if user else None,
        accept_language=accept_language,
    )


async def get_content_locale(
    locale: str | None = Query(default=None),
    user=Depends(get_optional_user),
) -> str:
    return resolve_locale(explicit=locale, user_locale=user.locale if user else None)
