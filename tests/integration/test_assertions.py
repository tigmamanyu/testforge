"""Integration tests for deterministic assertions (M3)."""

from __future__ import annotations

import pytest

from webtest_agent.browser.assertions import Assertions
from webtest_agent.browser.session import BrowserSession
from webtest_agent.browser.tools import BrowserTools
from webtest_agent.safety.redact import SecretRedactor

pytestmark = pytest.mark.integration


def test_assert_url_contains_equals_and_regex(browser_session: BrowserSession) -> None:
    tools = BrowserTools(browser_session)
    assertions = Assertions(browser_session)
    tools.navigate("/index.html")
    actual = browser_session.current_url
    assert actual is not None

    assert assertions.assert_url("index.html").passed is True
    assert assertions.assert_url(actual, mode="equals").passed is True
    assert assertions.assert_url(r"/index\.html$", mode="regex").passed is True

    failed = assertions.assert_url("dashboard.html")
    assert failed.passed is False
    assert failed.error is None
    assert "does not match" in failed.evidence


def test_assertions_accept_aria_snapshot_selectors(browser_session: BrowserSession) -> None:
    """Selectors copied from the ARIA snapshot must work, not fail to parse."""
    tools = BrowserTools(browser_session)
    assertions = Assertions(browser_session)
    tools.navigate("/login.html")

    visible = assertions.assert_visible('heading "Log in"')

    assert visible.passed is True
    assert visible.error is None
    assert assertions.assert_text('button "Sign in"', "Sign in").passed is True
    alert = 'alert "Username and password are required."'
    assert assertions.assert_not_visible(alert).passed is True


def test_assert_url_rejects_bad_patterns(browser_session: BrowserSession) -> None:
    assertions = Assertions(browser_session)

    bad_regex = assertions.assert_url("[", mode="regex")
    assert bad_regex.passed is False
    assert bad_regex.error is not None

    bad_mode = assertions.assert_url("anything", mode="starts-with")  # type: ignore[arg-type]
    assert bad_mode.passed is False
    assert bad_mode.error is not None


def test_assert_visible_and_not_visible(browser_session: BrowserSession) -> None:
    tools = BrowserTools(browser_session)
    assertions = Assertions(browser_session)
    tools.navigate("/login.html")

    assert assertions.assert_visible("#login").passed is True

    hidden = assertions.assert_visible("#error")
    assert hidden.passed is False
    assert hidden.error is None
    assert "not visible" in hidden.evidence

    assert assertions.assert_not_visible("#error").passed is True
    assert assertions.assert_not_visible("#missing").passed is True

    tools.click("#login")
    tools.wait_for("#error", state="visible")

    assert assertions.assert_visible("#error").passed is True
    assert assertions.assert_not_visible("#error").passed is False


def test_assert_visible_accepts_any_visible_match(browser_session: BrowserSession) -> None:
    browser_session.page.set_content(
        '<p class="item" hidden>hidden</p><p class="item">shown</p>'
    )
    assertions = Assertions(browser_session)

    assert assertions.assert_visible(".item").passed is True
    assert assertions.assert_not_visible(".item").passed is False


def test_assert_url_substitutes_placeholder_expected(
    browser_session: BrowserSession,
) -> None:
    redactor = SecretRedactor({"{{REGISTRATION_PIN}}": "4821"})
    tools = BrowserTools(browser_session, redactor=redactor)
    assertions = Assertions(browser_session, redactor=redactor)
    tools.navigate("/dashboard.html?pin=4821&role=admin")

    result = assertions.assert_url("{{REGISTRATION_PIN}}")

    assert result.passed is True
    assert "4821" not in result.evidence
    assert "{{REGISTRATION_PIN}}" in result.evidence


def test_assert_text_substitutes_placeholder_expected(
    browser_session: BrowserSession,
) -> None:
    browser_session.page.set_content("<div id='status'>Approved with pin 4821</div>")
    redactor = SecretRedactor({"{{REGISTRATION_PIN}}": "4821"})
    assertions = Assertions(browser_session, redactor=redactor)

    result = assertions.assert_text("#status", "{{REGISTRATION_PIN}}")

    assert result.passed is True
    assert "4821" not in result.evidence
    assert "{{REGISTRATION_PIN}}" in result.evidence


def test_assert_text_contains_equals_and_regex(browser_session: BrowserSession) -> None:
    tools = BrowserTools(browser_session)
    assertions = Assertions(browser_session)
    tools.navigate("/dashboard.html?username=alice&role=admin")

    assert assertions.assert_text("#welcome", "Welcome, alice").passed is True
    assert assertions.assert_text("#welcome", "Welcome, alice", mode="equals").passed is True
    assert assertions.assert_text("#welcome", r"Welcome, \w+", mode="regex").passed is True

    failed = assertions.assert_text("#welcome", "Welcome, bob")
    assert failed.passed is False
    assert failed.error is None
    assert "does not match" in failed.evidence


def test_assert_text_reports_missing_elements_and_bad_selectors(
    browser_session: BrowserSession,
) -> None:
    browser_session.page.set_content("<h1>Ready</h1>")
    assertions = Assertions(browser_session)

    missing = assertions.assert_text("#missing", "anything")
    assert missing.passed is False
    assert missing.error is None
    assert "no element matches" in missing.evidence

    bad = assertions.assert_text("[", "anything")
    assert bad.passed is False
    assert bad.error is not None


def test_assert_count(browser_session: BrowserSession) -> None:
    tools = BrowserTools(browser_session)
    assertions = Assertions(browser_session)
    tools.navigate("/index.html")

    assert assertions.assert_count("a", 1).passed is True
    assert assertions.assert_count("body", 1).passed is True

    failed = assertions.assert_count("a", 2)
    assert failed.passed is False
    assert failed.error is None
    assert "found 1" in failed.evidence


def test_assert_checked_reports_checked_state(browser_session: BrowserSession) -> None:
    tools = BrowserTools(browser_session)
    assertions = Assertions(browser_session)
    tools.navigate("/login.html")

    unchecked = assertions.assert_checked("#remember", expected=False)
    assert unchecked.passed is True
    assert unchecked.error is None

    failed = assertions.assert_checked("#remember")
    assert failed.passed is False
    assert failed.error is None
    assert "0 of 1" in failed.evidence

    tools.click("#remember")

    assert assertions.assert_checked("#remember").passed is True
    assert assertions.assert_checked('checkbox "Remember me"').passed is True
    now_checked = assertions.assert_checked("#remember", expected=False)
    assert now_checked.passed is False
    assert now_checked.error is None


def test_assert_checked_reports_non_checkable_and_missing_selectors(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions = Assertions(browser_session)
    tools.navigate("/login.html")

    non_checkable = assertions.assert_checked("#username")
    assert non_checkable.passed is False
    assert non_checkable.error is not None
    assert "not match a checkbox or radio" in non_checkable.error

    missing = assertions.assert_checked("#missing")
    assert missing.passed is False
    assert missing.error is None
    assert "no element matches" in missing.evidence


def test_assert_checked_polls_for_late_state(browser_session: BrowserSession) -> None:
    page = browser_session.page
    page.set_content("<input id='agree' type='checkbox' />")
    page.evaluate(
        "setTimeout(() => { document.getElementById('agree').checked = true; }, 100)"
    )
    assertions = Assertions(browser_session)

    result = assertions.assert_checked("#agree", timeout_ms=2000)

    assert result.passed is True
    assert result.duration_ms >= 100


def test_assertions_poll_for_late_content(browser_session: BrowserSession) -> None:
    page = browser_session.page
    page.set_content("<div id='target'></div>")
    page.evaluate(
        "setTimeout(() => { document.getElementById('target').textContent = 'ready'; }, 100)"
    )
    assertions = Assertions(browser_session)

    result = assertions.assert_text("#target", "ready", timeout_ms=2000)

    assert result.passed is True
    assert result.duration_ms >= 100


def test_assertions_stop_polling_after_the_timeout(browser_session: BrowserSession) -> None:
    browser_session.page.set_content("<div id='target'>nope</div>")
    assertions = Assertions(browser_session)

    result = assertions.assert_text("#target", "ready", timeout_ms=300)

    assert result.passed is False
    assert result.error is None
