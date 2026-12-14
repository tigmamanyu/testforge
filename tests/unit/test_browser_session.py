"""Unit tests for browser session configuration and URL resolution (M2)."""

from __future__ import annotations

import pytest

from webtest_agent.browser.session import (
    BrowserManager,
    BrowserSession,
    BrowserSessionConfig,
    BrowserSessionError,
)


def test_config_has_safe_defaults() -> None:
    config = BrowserSessionConfig()

    assert config.headless is True
    assert config.step_timeout_s == 15.0
    assert config.base_url is None
    assert config.trace_path is None
    assert config.locale == "en-US"


@pytest.mark.parametrize(
    "overrides",
    [
        {"step_timeout_s": 0},
        {"viewport_width": 0},
        {"viewport_height": -1},
        {"slow_mo_ms": -5},
        {"locale": ""},
    ],
)
def test_config_rejects_invalid_values(overrides: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        BrowserSessionConfig(**overrides)  # type: ignore[arg-type]


@pytest.mark.parametrize("locale", ["", "  "])
def test_config_rejects_a_blank_locale(locale: str) -> None:
    with pytest.raises(ValueError, match="locale"):
        BrowserSessionConfig(locale=locale)


def test_config_strips_a_locale() -> None:
    assert BrowserSessionConfig(locale=" en-GB ").locale == "en-GB"


def test_manager_rejects_a_blank_locale() -> None:
    with pytest.raises(ValueError, match="locale"):
        BrowserManager(locale="")


@pytest.mark.parametrize(
    "bad_url",
    ["ftp://example.test", "localhost:5173", "http://user:pass@example.test"],
)
def test_config_rejects_bad_base_urls(bad_url: str) -> None:
    with pytest.raises(ValueError):
        BrowserSessionConfig(base_url=bad_url)


def test_resolve_url_joins_paths_to_the_base_url() -> None:
    session = BrowserSession(BrowserSessionConfig(base_url="http://localhost:5173/app/"))

    assert session.resolve_url("login") == "http://localhost:5173/app/login"
    assert session.resolve_url("/login") == "http://localhost:5173/login"


def test_resolve_url_keeps_absolute_urls_and_fragments() -> None:
    session = BrowserSession(BrowserSessionConfig(base_url="http://localhost:5173"))

    assert session.resolve_url("https://example.test/a#b") == "https://example.test/a#b"


def test_resolve_url_requires_a_base_url_for_relative_paths() -> None:
    with pytest.raises(BrowserSessionError, match="base_url"):
        BrowserSession().resolve_url("/login")


@pytest.mark.parametrize("bad_url", ["", "   ", "javascript:alert(1)"])
def test_resolve_url_rejects_unsafe_targets(bad_url: str) -> None:
    session = BrowserSession(BrowserSessionConfig(base_url="http://localhost:5173"))

    with pytest.raises(BrowserSessionError):
        session.resolve_url(bad_url)


def test_closed_session_has_no_url_and_refuses_page_access() -> None:
    session = BrowserSession()

    assert session.current_url is None
    with pytest.raises(BrowserSessionError, match="not started"):
        _ = session.page
