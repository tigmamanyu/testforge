"""Integration tests for compact page observations (M3).

These tests drive the static fixture app with real Chromium. No LLM and no
external network access are involved.
"""

from __future__ import annotations

import pytest

from webtest_agent.browser.observe import DEFAULT_MAX_CHARS, PageObserver
from webtest_agent.browser.session import BrowserSession
from webtest_agent.browser.tools import BrowserTools

pytestmark = pytest.mark.integration


def test_observation_reports_url_title_and_aria(browser_session: BrowserSession) -> None:
    tools = BrowserTools(browser_session)
    observer = PageObserver(browser_session)

    tools.navigate("/index.html")
    observation = observer.observe()

    assert observation.url.endswith("/index.html")
    assert observation.title == "WebTest Fixture"
    assert 'heading "WebTest Fixture"' in observation.aria
    assert observation.truncated is False
    assert len(observation.to_text()) <= DEFAULT_MAX_CHARS


@pytest.mark.parametrize(
    "path",
    ["/index.html", "/login.html", "/dashboard.html?username=alice&role=admin"],
)
def test_observation_stays_under_budget_on_fixture_pages(
    browser_session: BrowserSession, path: str
) -> None:
    tools = BrowserTools(browser_session)
    observer = PageObserver(browser_session)

    tools.navigate(path)
    observation = observer.observe()

    assert len(observation.to_text()) <= DEFAULT_MAX_CHARS
    assert observation.truncated is False


def test_observation_includes_visible_alerts(browser_session: BrowserSession) -> None:
    tools = BrowserTools(browser_session)
    observer = PageObserver(browser_session)
    tools.navigate("/login.html")

    assert observer.observe().alerts == []

    tools.click("#login")
    tools.wait_for("#error", state="visible")
    observation = observer.observe()

    assert any("Username and password are required." in alert for alert in observation.alerts)


def test_observation_finds_visible_toasts_and_ignores_hidden_ones(
    browser_session: BrowserSession,
) -> None:
    browser_session.page.set_content(
        '<div class="toast" hidden>Hidden toast</div>'
        '<div class="toast">Saved successfully</div>'
    )
    observer = PageObserver(browser_session)

    assert observer.observe().alerts == ["Saved successfully"]


def test_observation_buffers_console_errors(browser_session: BrowserSession) -> None:
    tools = BrowserTools(browser_session)
    observer = PageObserver(browser_session)
    tools.navigate("/index.html")

    browser_session.page.evaluate("console.error('boom from the page')")
    browser_session.page.wait_for_timeout(100)
    observation = observer.observe()

    assert any("boom from the page" in error for error in observation.console_errors)
    assert any(error.startswith("console.error:") for error in observation.console_errors)


def test_observation_buffers_network_errors(browser_session: BrowserSession) -> None:
    tools = BrowserTools(browser_session)
    observer = PageObserver(browser_session)

    tools.navigate("/missing.html")
    observation = observer.observe()

    assert any("HTTP 404" in error for error in observation.network_errors)


def test_observation_truncates_large_pages(browser_session: BrowserSession) -> None:
    paragraphs = "".join(f"<p>Paragraph {index} with text.</p>" for index in range(400))
    browser_session.page.set_content(f"<main>{paragraphs}</main>")
    observer = PageObserver(browser_session, max_chars=400)

    observation = observer.observe()

    assert observation.truncated is True
    assert len(observation.to_text()) <= 400
    assert "truncated" in observation.aria


def test_clear_errors_forgets_buffered_errors(browser_session: BrowserSession) -> None:
    observer = PageObserver(browser_session)
    browser_session.page.evaluate("console.error('noise')")
    browser_session.page.wait_for_timeout(100)
    assert observer.observe().console_errors

    observer.clear_errors()

    assert observer.observe().console_errors == []
