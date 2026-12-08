"""Content language: normalization and resolution order (explicit, profile, default)."""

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
    assert resolve_locale(explicit="es", user_locale="en-GB") == "es"


def test_user_locale_comes_second():
    assert resolve_locale(user_locale="en-GB") == "en-GB"


def test_default_locale():
    assert resolve_locale() == "fr"


def test_unknown_values_fall_through():
    assert resolve_locale(explicit="de", user_locale="en-US") == "en-GB"


def test_nothing_recognized_gives_the_default():
    assert resolve_locale(explicit="xx", user_locale="it") == "fr"


async def test_request_dependency_reads_query_then_user():
    user = SimpleNamespace(locale="en-GB")

    assert await get_request_locale(locale="es", user=user) == "es"
    assert await get_request_locale(locale=None, user=user) == "en-GB"
    assert await get_request_locale(locale=None, user=SimpleNamespace(locale=None)) == "fr"
    assert await get_request_locale(locale=None, user=None) == "fr"
