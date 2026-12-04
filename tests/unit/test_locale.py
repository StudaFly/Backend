"""Content language: normalization and resolution order (explicit, profile, header, default)."""

from types import SimpleNamespace

import pytest
from src.app.core.locale import (
    DEFAULT_LOCALE,
    SUPPORTED_LOCALES,
    get_request_locale,
    normalize_locale,
    resolve_locale,
)


def test_supported_locales():
    assert SUPPORTED_LOCALES == ("en-GB", "fr", "es")
    assert DEFAULT_LOCALE == "fr"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("en", "en-GB"),
        ("en-US", "en-GB"),
        ("en-GB", "en-GB"),
        ("en_gb", "en-GB"),
        ("EN-au", "en-GB"),
        ("fr", "fr"),
        ("fr-CA", "fr"),
        (" FR-fr ", "fr"),
        ("es", "es"),
        ("es-MX", "es"),
        ("de", None),
        ("de-DE", None),
        ("*", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_locale(value, expected):
    assert normalize_locale(value) == expected


def test_explicit_locale_comes_first():
    assert resolve_locale(explicit="es", user_locale="en-GB", accept_language="fr") == "es"


def test_user_locale_comes_second():
    assert resolve_locale(user_locale="en-GB", accept_language="es") == "en-GB"


def test_accept_language_comes_third():
    assert resolve_locale(accept_language="es-ES,es;q=0.9") == "es"


def test_default_locale():
    assert resolve_locale() == "fr"


def test_unknown_values_fall_through():
    assert resolve_locale(explicit="de", user_locale="it", accept_language="en-US") == "en-GB"


def test_first_recognized_accept_language_tag():
    assert resolve_locale(accept_language="de-DE,de;q=0.9,es;q=0.8,en;q=0.7") == "es"


def test_nothing_recognized_gives_the_default():
    assert resolve_locale(explicit="xx", user_locale=None, accept_language="de,it;q=0.5") == "fr"


async def test_request_dependency_reads_query_user_and_header():
    user = SimpleNamespace(locale="en-GB")

    assert await get_request_locale(locale="es", accept_language="fr", user=user) == "es"
    assert await get_request_locale(locale=None, accept_language="es", user=user) == "en-GB"
    assert await get_request_locale(locale=None, accept_language="es", user=None) == "es"
    assert await get_request_locale(locale=None, accept_language=None, user=None) == "fr"
    no_preference = SimpleNamespace(locale=None)
    assert await get_request_locale(locale=None, accept_language="en", user=no_preference) == (
        "en-GB"
    )
