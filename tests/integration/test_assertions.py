"""Integration tests for deterministic assertions (M3)."""

from __future__ import annotations

import pytest

from webtest_agent.browser.assertions import Assertions
from webtest_agent.browser.network import NetworkCapture
from webtest_agent.browser.session import BrowserSession
from webtest_agent.browser.tools import BrowserTools
from webtest_agent.safety.redact import SecretRedactor

pytestmark = pytest.mark.integration


def validation_assertions(browser_session: BrowserSession) -> Assertions:
    """Assertions bound to the fixture session for the validation pages."""
    return Assertions(browser_session)


def no_request_assertions(
    browser_session: BrowserSession,
) -> tuple[Assertions, NetworkCapture]:
    """Assertions plus a capture bound to the fixture session."""
    capture = NetworkCapture(browser_session)
    return Assertions(browser_session, network=capture), capture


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


def test_assert_validation_message_passes_for_required_text(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions = validation_assertions(browser_session)
    tools.navigate("/validation.html")

    tools.click("#create")
    result = assertions.assert_validation_message(
        "Please fill out this field.", field="#product-name"
    )

    assert result.passed is True
    assert result.error is None
    assert "product_name" in result.evidence
    assert "Please fill out this field." in result.evidence
    assert "validity.valid=false" in result.evidence


def test_assert_validation_message_rejects_a_wrong_message(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions = validation_assertions(browser_session)
    tools.navigate("/validation.html")
    tools.click("#create")

    result = assertions.assert_validation_message(
        "This field is required.", field="#product-name"
    )

    assert result.passed is False
    assert result.error is None


def test_assert_validation_message_rejects_a_wrong_field(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions = validation_assertions(browser_session)
    tools.navigate("/validation.html")
    tools.click("#create")

    result = assertions.assert_validation_message(
        "Please fill out this field.", field="#sku"
    )

    assert result.passed is False
    assert result.error is None
    assert "does not match" in result.evidence


def test_assert_validation_message_fails_without_focus(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions = validation_assertions(browser_session)
    tools.navigate("/validation.html")

    result = assertions.assert_validation_message("Please fill out this field.")

    assert result.passed is False
    assert result.error is None
    assert "no form field is focused" in result.evidence


def test_assert_validation_message_passes_before_submit(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions = validation_assertions(browser_session)
    tools.navigate("/validation.html")

    tools.click("#product-name")
    result = assertions.assert_validation_message(
        "Please fill out this field.", field="#product-name"
    )

    # Chromium exposes the message before a submit is attempted, so this pass
    # alone cannot prove that submission was blocked.
    assert result.passed is True
    assert result.error is None


def test_assert_validation_message_tracks_focus_after_submit(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions = validation_assertions(browser_session)
    tools.navigate("/validation.html")
    tools.fill("#product-name", "Widget")

    tools.click("#create")
    stale = assertions.assert_validation_message(
        "Please fill out this field.", field="#product-name"
    )
    current = assertions.assert_validation_message(
        "Please fill out this field.", field="#sku"
    )

    assert stale.passed is False
    assert stale.error is None
    assert current.passed is True
    assert current.error is None


def test_assert_validation_message_reports_bad_selectors(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions = validation_assertions(browser_session)
    tools.navigate("/validation.html")
    tools.click("#create")

    result = assertions.assert_validation_message(
        "Please fill out this field.", field="/^[/"
    )

    assert result.passed is False
    assert result.error is not None


def test_assert_request_passes_when_the_post_and_status_are_observed(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/post-form.html")
    assertions.mark_network()

    tools.click("#send")
    result = assertions.assert_request("POST", "/vendor/products", status=501)

    assert result.passed is True
    assert result.error is None
    assert "POST" in result.evidence
    assert "/vendor/products" in result.evidence
    assert "HTTP 501" in result.evidence


def test_assert_request_fails_when_no_matching_request_was_sent(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/validation.html")
    assertions.mark_network()

    tools.click("#create")
    result = assertions.assert_request("POST", "/vendor/products")

    assert result.passed is False
    assert result.error is None
    assert "no POST request matching" in result.evidence


def test_assert_request_fails_when_the_status_does_not_match(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/post-form.html")
    assertions.mark_network()

    tools.click("#send")
    result = assertions.assert_request("POST", "/vendor/products", status=201)

    assert result.passed is False
    assert result.error is None
    assert "HTTP 501" in result.evidence
    assert "no response had status 201" in result.evidence


def test_assert_request_supports_regex_matching(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/post-form.html")
    assertions.mark_network()

    tools.click("#send")
    result = assertions.assert_request(
        "POST", r"/vendor/products$", mode="regex", status=501
    )

    assert result.passed is True
    assert result.error is None


def test_assert_request_requires_a_marked_action(
    browser_session: BrowserSession,
) -> None:
    _, capture = no_request_assertions(browser_session)
    assertions = Assertions(browser_session, network=capture)

    result = assertions.assert_request("POST", "/vendor/products")

    assert result.passed is False
    assert result.error is not None
    assert "no action has been marked" in result.error


def test_assert_request_requires_a_capture(browser_session: BrowserSession) -> None:
    assertions = Assertions(browser_session)

    result = assertions.assert_request("POST", "/vendor/products")

    assert result.passed is False
    assert result.error is not None
    assert "network capture is not configured" in result.error


def test_assert_request_rejects_an_invalid_status(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/post-form.html")
    assertions.mark_network()

    result = assertions.assert_request("POST", "/vendor/products", status=99)

    assert result.passed is False
    assert result.error is not None
    assert "status must be an HTTP status code" in result.error


def test_assert_no_request_fails_when_the_post_was_sent(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/post-form.html")
    assertions.mark_network()

    tools.click("#send")
    result = assertions.assert_no_request("POST", "/vendor/products")

    assert result.passed is False
    assert result.error is None
    assert "POST" in result.evidence
    assert "/vendor/products" in result.evidence
    assert "was sent" in result.evidence


def test_assert_no_request_filters_by_method(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/post-form.html")
    assertions.mark_network()
    tools.click("#send")

    result = assertions.assert_no_request("GET", "/vendor/products")

    assert result.passed is True
    assert result.error is None
    assert "observed" in result.evidence
    assert "request(s)" in result.evidence


def test_assert_no_request_normalises_a_lower_case_method(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/post-form.html")
    assertions.mark_network()
    tools.click("#send")

    result = assertions.assert_no_request("post", "/vendor/products")

    assert result.passed is False
    assert result.error is None
    assert "POST" in result.evidence


def test_assert_no_request_passes_when_native_validation_blocks_the_submit(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/validation.html")
    assertions.mark_network()

    tools.click("#create")
    result = assertions.assert_no_request("POST", "/vendor/products")

    assert result.passed is True
    assert result.error is None
    assert "observed 0 request(s)" in result.evidence


def test_assert_no_request_requires_a_marked_action(
    browser_session: BrowserSession,
) -> None:
    _, capture = no_request_assertions(browser_session)
    assertions = Assertions(browser_session, network=capture)

    result = assertions.assert_no_request("POST", "/vendor/products")

    assert result.passed is False
    assert result.error is not None
    assert "no action has been marked" in result.error


def test_assert_no_request_requires_a_capture(browser_session: BrowserSession) -> None:
    assertions = Assertions(browser_session)

    result = assertions.assert_no_request("POST", "/vendor/products")

    assert result.passed is False
    assert result.error is not None
    assert "network capture is not configured" in result.error
    assert "observed" not in result.evidence


def test_assert_no_request_supports_regex_matching(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/post-form.html")
    assertions.mark_network()
    tools.click("#send")

    matched = assertions.assert_no_request(
        "POST", r"/vendor/products$", mode="regex"
    )

    assert matched.passed is False
    assert matched.error is None
    assert "/vendor/products" in matched.evidence


def test_assert_no_request_rejects_an_invalid_regex(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/post-form.html")
    assertions.mark_network()

    result = assertions.assert_no_request("POST", "[", mode="regex")

    assert result.passed is False
    assert result.error is not None
    assert "invalid regular expression" in result.error


def test_assert_no_request_evidence_never_mentions_bodies_or_headers(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/post-form.html")
    assertions.mark_network()
    tools.click("#send")

    result = assertions.assert_no_request("POST", "/vendor/products")

    assert result.passed is False
    assert "post_data" not in result.evidence
    assert "headers" not in result.evidence


def test_assert_no_request_clamps_a_zero_timeout_for_a_late_request(
    browser_session: BrowserSession,
) -> None:
    tools = BrowserTools(browser_session)
    assertions, _ = no_request_assertions(browser_session)
    tools.navigate("/post-form.html")
    assertions.mark_network()
    browser_session.page.evaluate(
        "setTimeout(() => { fetch('/vendor/products', { method: 'POST' }); }, 100)"
    )

    result = assertions.assert_no_request("POST", "/vendor/products", timeout_ms=0)

    assert result.passed is False
    assert result.error is None
    assert "was sent" in result.evidence
