"""Unit tests for the observation model and budget handling (M3)."""

from __future__ import annotations

import pytest

from webtest_agent.browser.observe import Observation, truncate_text


def test_truncate_text_keeps_short_text_unchanged() -> None:
    assert truncate_text("short", 10) == ("short", False)


def test_truncate_text_marks_and_caps_long_text() -> None:
    text, truncated = truncate_text("x" * 100, 30)

    assert truncated is True
    assert len(text) == 30
    assert text.endswith("... [truncated]")


def test_truncate_text_handles_a_budget_smaller_than_the_marker() -> None:
    text, truncated = truncate_text("abcdef", 3)

    assert (text, truncated) == ("abc", True)


def test_truncate_text_rejects_a_negative_limit() -> None:
    with pytest.raises(ValueError):
        truncate_text("text", -1)


def test_observation_rejects_a_non_positive_budget() -> None:
    with pytest.raises(ValueError):
        Observation(url="http://example.test", title="Example", aria="body", max_chars=0)


def test_observation_keeps_short_text_unchanged() -> None:
    observation = Observation(
        url="http://example.test",
        title="Example",
        aria='- heading "Hi"',
        max_chars=1000,
    )

    observation.fit()

    assert observation.truncated is False
    assert observation.to_text().endswith('- heading "Hi"')


def test_observation_truncates_aria_to_the_budget() -> None:
    observation = Observation(
        url="http://example.test",
        title="Example",
        aria="line\n" * 500,
        max_chars=300,
    )

    observation.fit()

    assert observation.truncated is True
    assert len(observation.to_text()) <= 300
    assert "truncated" in observation.aria


def test_observation_hard_caps_when_metadata_exceeds_the_budget() -> None:
    observation = Observation(
        url="http://example.test/" + "a" * 200,
        title="t" * 200,
        aria="body",
        alerts=["alert " * 100],
        max_chars=80,
    )

    observation.fit()

    assert observation.truncated is True
    assert len(observation.to_text()) <= 80


def test_observation_renders_all_sections() -> None:
    observation = Observation(
        url="http://example.test/login",
        title="Log in",
        aria='- textbox "Username"',
        alerts=["Username and password are required."],
        console_errors=["console.error: boom"],
        network_errors=["HTTP 404 GET http://example.test/missing"],
    )

    text = observation.to_text()

    assert text.startswith("URL: http://example.test/login\nTITLE: Log in")
    for section in ("ALERTS:", "CONSOLE ERRORS:", "NETWORK ERRORS:", "PAGE (ARIA):"):
        assert section in text
    assert "- textbox" in text


def test_observation_serialises_for_step_logs() -> None:
    observation = Observation(
        url="http://example.test",
        title="Example",
        aria="- heading",
        alerts=["saved"],
        max_chars=1000,
    )

    data = observation.as_dict()

    assert data["url"] == "http://example.test"
    assert data["alerts"] == ["saved"]
    assert data["truncated"] is False
    assert data["char_count"] == len(observation.to_text())
