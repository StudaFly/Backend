"""AI settings: provider chain and EXTRA_BODY parsing, safe defaults."""

import pytest
from pydantic import ValidationError
from src.app.core.config import Settings, parse_extra_body, parse_provider_chain
from src.app.services.ai.providers import provider_configs


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("groq,ollama", ["groq", "ollama"]),
        (" Ollama , GROQ ,, ollama ", ["ollama", "groq"]),
        ("groq,groq,ollama", ["groq", "ollama"]),
        ("", []),
        (" , ", []),
    ],
)
def test_parse_provider_chain(value, expected):
    assert parse_provider_chain(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("{}", {}),
        ("", {}),
        ('{"think": false}', {"think": False}),
        ('{"reasoning_effort": "none", "top_p": 0.9}', {"reasoning_effort": "none", "top_p": 0.9}),
    ],
)
def test_parse_extra_body(value, expected):
    assert parse_extra_body("AI_OLLAMA_EXTRA_BODY", value) == expected


@pytest.mark.parametrize("value", ["{think: false}", "[1, 2]", '"text"', "42"])
def test_invalid_extra_body_names_the_setting(value):
    with pytest.raises(ValueError, match="AI_GROQ_EXTRA_BODY must be a JSON object"):
        parse_extra_body("AI_GROQ_EXTRA_BODY", value)


def test_settings_reject_invalid_extra_body():
    with pytest.raises(ValidationError, match="AI_OLLAMA_EXTRA_BODY"):
        Settings(_env_file=None, AI_OLLAMA_EXTRA_BODY="{oops")


def test_settings_reject_unknown_response_format():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, AI_GROQ_RESPONSE_FORMAT="xml")


def test_defaults_need_no_key():
    config = Settings(_env_file=None)

    assert config.AI_ENABLED is False
    assert parse_provider_chain(config.AI_PROVIDER_CHAIN) == ["groq"]
    configs = provider_configs(config)
    assert set(configs) == {"ollama", "groq"}
    assert configs["ollama"].background_only is True
    assert configs["ollama"].configured is True
    assert configs["groq"].configured is False
    assert configs["ollama"].extra_body == {"max_tokens": 32768}
    assert configs["groq"].extra_body == {}
