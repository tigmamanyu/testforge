"""Unit tests for the Gemini client factory (M5)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from webtest_agent.agent.llm import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_REQUEST_TIMEOUT_S,
    LLMConfigError,
    build_chat_model,
)
from webtest_agent.config import SECRET_ENV_PREFIX, ConfigError, Settings

API_KEY = "fake-api-key-for-tests"


@pytest.fixture
def isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run in an empty directory with no Gemini env vars set."""
    monkeypatch.chdir(tmp_path)
    for key in ("GOOGLE_API_KEY", "GEMINI_MODEL"):
        monkeypatch.delenv(key, raising=False)
    for key in [name for name in os.environ if name.startswith(SECRET_ENV_PREFIX)]:
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def make_settings(**overrides: str) -> Settings:
    env = {"GOOGLE_API_KEY": API_KEY, "GEMINI_MODEL": "gemini-2.5-flash"}
    env.update(overrides)
    return Settings.from_env(env=env)


def test_builds_a_configured_gemini_model(isolated_cwd: Path) -> None:
    model = build_chat_model(make_settings())

    assert model.model == "gemini-2.5-flash"
    assert model.temperature == 0.0
    assert model.max_retries == DEFAULT_MAX_RETRIES
    assert model.timeout == DEFAULT_REQUEST_TIMEOUT_S


def test_temperature_can_be_overridden(isolated_cwd: Path) -> None:
    model = build_chat_model(make_settings(), temperature=0.7)

    assert model.temperature == 0.7


def test_output_cap_and_thinking_budget_are_forwarded(isolated_cwd: Path) -> None:
    model = build_chat_model(make_settings(), max_output_tokens=1024, thinking_budget=0)

    assert model.max_output_tokens == 1024
    assert model.thinking_budget == 0


def test_thinking_budget_is_not_set_by_default(isolated_cwd: Path) -> None:
    model = build_chat_model(make_settings())

    assert model.thinking_budget is None


def test_api_key_is_never_echoed(isolated_cwd: Path) -> None:
    model = build_chat_model(make_settings())

    assert API_KEY not in repr(model)
    assert API_KEY not in model.model_dump_json()


def test_missing_model_is_a_config_error(isolated_cwd: Path) -> None:
    with pytest.raises(LLMConfigError, match="GEMINI_MODEL"):
        build_chat_model(make_settings(GEMINI_MODEL=""))


def test_missing_api_key_is_a_config_error(isolated_cwd: Path) -> None:
    with pytest.raises(LLMConfigError, match="GOOGLE_API_KEY"):
        build_chat_model(make_settings(GOOGLE_API_KEY=""))


def test_llm_config_error_is_catchable_as_config_error() -> None:
    assert issubclass(LLMConfigError, ConfigError)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"temperature": -0.1}, "temperature"),
        ({"temperature": 2.5}, "temperature"),
        ({"max_output_tokens": 0}, "max_output_tokens"),
        ({"max_retries": -1}, "max_retries"),
        ({"timeout": 0}, "timeout"),
    ],
)
def test_invalid_options_are_rejected(
    isolated_cwd: Path, kwargs: dict[str, float], match: str
) -> None:
    with pytest.raises(LLMConfigError, match=match):
        build_chat_model(make_settings(), **kwargs)
