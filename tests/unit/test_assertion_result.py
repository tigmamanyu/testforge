"""Unit tests for assertion result handling (M3)."""

from __future__ import annotations

import pytest

from webtest_agent.browser.assertions import AssertionResult, Assertions
from webtest_agent.browser.session import BrowserSession


def test_assertions_reject_a_negative_default_timeout() -> None:
    with pytest.raises(ValueError):
        Assertions(BrowserSession(), default_timeout_ms=-1)


def test_assertion_result_serialises_for_step_logs() -> None:
    result = AssertionResult(
        assertion="assert_visible",
        passed=True,
        evidence="'#welcome' is visible",
        url="http://localhost:5173/dashboard.html",
        duration_ms=4,
    )

    assert result.as_dict() == {
        "assertion": "assert_visible",
        "passed": True,
        "evidence": "'#welcome' is visible",
        "url": "http://localhost:5173/dashboard.html",
        "duration_ms": 4,
        "error": None,
    }
