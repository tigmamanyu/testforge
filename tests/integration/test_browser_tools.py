"""Integration tests for the browser session and action tools (M2).

These tests drive the static fixture app in ``tests/fixtures/site`` with real
Chromium. No LLM and no network access are involved.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from webtest_agent.browser.session import (
    BrowserManager,
    BrowserSession,
    BrowserSessionConfig,
)
from webtest_agent.browser.tools import BrowserTools
from webtest_agent.safety.human import HumanActionDecision, HumanActionRequest

pytestmark = pytest.mark.integration


def test_navigate_uses_base_url_and_reports_page(browser_session: BrowserSession) -> None:
    tools = BrowserTools(browser_session)

    result = tools.navigate("/index.html")

    assert result.ok is True
    assert result.error is None
    assert result.url is not None and result.url.endswith("/index.html")
    assert result.data["title"] == "WebTest Fixture"
    assert result.data["status"] == 200
    assert result.duration_ms >= 0
    assert browser_session.page.text_content("#intro") == (
        "A tiny static app used by the integration tests."
    )


def test_navigate_accepts_absolute_urls(tools: BrowserTools, fixture_base_url: str) -> None:
    result = tools.navigate(f"{fixture_base_url}/index.html")

    assert result.ok is True
    assert result.url == f"{fixture_base_url}/index.html"


def test_click_follows_a_link(tools: BrowserTools) -> None:
    tools.navigate("/index.html")

    result = tools.click("#login-link")

    assert result.ok is True
    assert result.url is not None and result.url.endswith("/login.html")
    assert tools.session.page.title() == "Log in - WebTest Fixture"


def test_fill_select_and_submit_the_login_form(tools: BrowserTools) -> None:
    tools.navigate("/login.html")
    assert tools.fill("#username", "alice").ok is True
    assert tools.fill("#password", "correct horse").ok is True
    assert tools.select("#role", "admin").ok is True

    result = tools.click("#login")

    assert result.ok is True
    assert result.url is not None
    assert "dashboard.html" in result.url
    assert "username=alice" in result.url
    assert "role=admin" in result.url
    assert tools.wait_for("#welcome").ok is True
    assert tools.session.page.text_content("#welcome") == "Welcome, alice"
    assert tools.session.page.text_content("#role-line") == "Role: admin"


def test_actions_accept_aria_snapshot_selectors(tools: BrowserTools) -> None:
    """A selector copied from the ARIA snapshot must work, not fail to parse."""
    tools.navigate("/login.html")

    assert tools.fill('textbox "Username"', "alice").ok is True
    assert tools.fill('textbox "Password"', "correct horse").ok is True
    assert tools.wait_for('combobox "Role"').ok is True
    assert tools.select('combobox "Role"', "admin").ok is True

    result = tools.click('button "Sign in"')

    assert result.ok is True
    assert result.error is None
    assert result.url is not None and "username=alice" in result.url
    assert tools.session.page.text_content("#welcome") == "Welcome, alice"


def test_press_key_submits_the_focused_form(tools: BrowserTools) -> None:
    tools.navigate("/login.html")
    tools.fill("#username", "bob")
    tools.fill("#password", "hunter2")

    result = tools.press_key("Enter", "#password")

    assert result.ok is True
    assert result.url is not None and "dashboard.html" in result.url
    assert "username=bob" in result.url


def test_wait_for_reports_a_timeout_without_raising(tools: BrowserTools) -> None:
    tools.navigate("/index.html")

    result = tools.wait_for("#does-not-exist", timeout_ms=250)

    assert result.ok is False
    assert result.error is not None and "Timeout" in result.error
    assert result.url is not None and result.url.endswith("/index.html")


def test_click_reports_a_bad_selector_without_raising(tools: BrowserTools) -> None:
    tools.navigate("/index.html")

    result = tools.click("[")

    assert result.ok is False
    assert result.error
    assert result.url is not None and result.url.endswith("/index.html")


def test_client_side_validation_error_is_visible(tools: BrowserTools) -> None:
    tools.navigate("/login.html")

    result = tools.click("#login")

    assert result.ok is True
    assert result.url is not None and result.url.endswith("/login.html")
    assert tools.wait_for("#error", state="visible").ok is True


def test_screenshot_writes_a_png(tools: BrowserTools, tmp_path: Path) -> None:
    tools.navigate("/index.html")
    target = tmp_path / "shots" / "index.png"

    result = tools.screenshot(target)

    assert result.ok is True
    assert result.data["path"] == str(target)
    assert target.is_file()
    assert target.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_close_writes_a_playwright_trace(
    browser_manager: BrowserManager, fixture_base_url: str, tmp_path: Path
) -> None:
    trace_path = tmp_path / "trace" / "trace.zip"
    session = browser_manager.new_session(
        BrowserSessionConfig(base_url=fixture_base_url, trace_path=trace_path)
    )

    with session:
        BrowserTools(session).navigate("/index.html")

    assert trace_path.is_file()
    assert zipfile.is_zipfile(trace_path)


def test_sessions_do_not_share_cookies(
    browser_manager: BrowserManager, fixture_base_url: str
) -> None:
    config = BrowserSessionConfig(base_url=fixture_base_url)
    with browser_manager.new_session(config) as first:
        first.page.goto(f"{fixture_base_url}/index.html")
        first.page.evaluate("document.cookie = 'probe=1; path=/'")
        assert "probe=1" in first.page.evaluate("document.cookie")

        with browser_manager.new_session(config) as second:
            second.page.goto(f"{fixture_base_url}/index.html")
            assert "probe=1" not in second.page.evaluate("document.cookie")


class RecordingHumanPrompt:
    """An interactive prompt that records requests and never touches a terminal."""

    def __init__(self) -> None:
        self.requests: list[HumanActionRequest] = []

    @property
    def interactive(self) -> bool:
        return True

    def ask(self, request: HumanActionRequest) -> HumanActionDecision:
        self.requests.append(request)
        return HumanActionDecision(done=True)


def test_wait_for_human_refuses_a_headless_session(
    browser_session: BrowserSession,
) -> None:
    prompt = RecordingHumanPrompt()
    tools = BrowserTools(browser_session, human_prompt=prompt)

    result = tools.wait_for_human("click upload")

    assert result.ok is False
    assert result.error is not None
    assert "headed browser" in result.error
    assert prompt.requests == []
