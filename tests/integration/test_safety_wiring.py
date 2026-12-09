"""Integration tests for guardrail and redaction wiring (M4).

These drive the static fixture app with real Chromium. They prove that the
safety layer is not just unit-tested in isolation: navigation, destructive
clicks, placeholder substitution, observations and assertion evidence all pass
through it.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from webtest_agent.browser.assertions import Assertions
from webtest_agent.browser.observe import PageObserver
from webtest_agent.browser.session import BrowserSession
from webtest_agent.browser.tools import BrowserTools
from webtest_agent.models import ApprovalScope
from webtest_agent.safety.approval import (
    ApprovalDecision,
    ApprovalLedger,
    ApprovalRequest,
)
from webtest_agent.safety.guardrails import Guardrails
from webtest_agent.safety.redact import (
    PLACEHOLDER_PASSWORD,
    PLACEHOLDER_USERNAME,
    SecretRedactor,
)

pytestmark = pytest.mark.integration


def _guardrails_for(fixture_base_url: str) -> Guardrails:
    return Guardrails([urlsplit(fixture_base_url).netloc])


SITE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "site"


class _ScriptedApprover:
    """Return scripted decisions and keep the requests it was shown."""

    def __init__(self, *decisions: ApprovalDecision) -> None:
        self.decisions = list(decisions)
        self.requests: list[ApprovalRequest] = []

    def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(request)
        return self.decisions.pop(0)


class _RedirectingSite(SimpleHTTPRequestHandler):
    """Serve the fixture site, plus ``/redirect`` to a different hostname."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, directory=str(SITE_DIR), **kwargs)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        if self.path == "/redirect":
            port = self.server.server_address[1]
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{port}/index.html")
            self.end_headers()
            return
        super().do_GET()

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def _redirect_site() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectingSite)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_navigation_outside_the_allowlist_is_blocked(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    tools = BrowserTools(
        browser_session, guardrails=_guardrails_for(fixture_base_url)
    )

    result = tools.navigate("http://evil.test/")

    assert result.ok is False
    assert result.error is not None and "blocked" in result.error.lower()
    assert result.url in (None, "about:blank")
    assert browser_session.current_url in (None, "about:blank")


def test_redirect_to_a_disallowed_host_is_blocked_after_the_load(
    browser_session: BrowserSession,
) -> None:
    with _redirect_site() as redirect_base:
        tools = BrowserTools(
            browser_session,
            guardrails=Guardrails([urlsplit(redirect_base).netloc]),
        )

        result = tools.navigate(f"{redirect_base}/redirect")

        assert result.ok is False
        assert result.error is not None and "blocked" in result.error.lower()
        assert "localhost" not in (result.url or "")
        assert browser_session.current_url == "about:blank"


def test_click_that_navigates_to_a_disallowed_host_is_blocked(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    tools = BrowserTools(
        browser_session, guardrails=_guardrails_for(fixture_base_url)
    )
    tools.navigate("/index.html")
    port = urlsplit(fixture_base_url).port
    browser_session.page.set_content(
        f'<a id="offsite" href="http://localhost:{port}/index.html">offsite</a>'
    )

    result = tools.click("#offsite")

    assert result.ok is False
    assert result.error is not None and "blocked" in result.error.lower()
    assert "localhost" not in (result.url or "")
    assert browser_session.current_url == "about:blank"


def test_destructive_click_is_blocked(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    tools = BrowserTools(
        browser_session, guardrails=_guardrails_for(fixture_base_url)
    )
    tools.navigate("/index.html")
    browser_session.page.set_content(
        '<button id="action">Delete account</button>'
    )

    result = tools.click("#action")

    assert result.ok is False
    assert result.error is not None and "delete" in result.error.lower()
    assert browser_session.page.is_visible("#action") is True


def test_an_approved_destructive_click_runs_after_one_prompt(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    approver = _ScriptedApprover(ApprovalDecision(True, ApprovalScope.RUN))
    ledger = ApprovalLedger(approver=approver)
    tools = BrowserTools(
        browser_session,
        guardrails=Guardrails(
            [urlsplit(fixture_base_url).netloc], ledger=ledger
        ),
    )
    tools.navigate("/index.html")
    browser_session.page.set_content('<button id="action">Delete account</button>')

    result = tools.click("#action")

    assert result.ok is True
    assert result.denied is False
    assert len(approver.requests) == 1
    assert approver.requests[0].label == "delete"
    assert approver.requests[0].step == ledger.records[0].step
    assert [record.granted for record in ledger.records] == [True]
    assert ledger.records[0].scope is ApprovalScope.RUN


def test_a_denied_destructive_click_is_refused_and_reports_denial(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    approver = _ScriptedApprover(ApprovalDecision(False))
    ledger = ApprovalLedger(approver=approver)
    tools = BrowserTools(
        browser_session,
        guardrails=Guardrails(
            [urlsplit(fixture_base_url).netloc], ledger=ledger
        ),
    )
    tools.navigate("/index.html")
    browser_session.page.set_content('<button id="action">Delete account</button>')

    result = tools.click("#action")

    assert result.ok is False
    assert result.denied is True
    assert "denied by human" in (result.error or "")
    assert browser_session.page.is_visible("#action") is True
    assert ledger.records[0].granted is False
    assert ledger.records[0].tool == "click"


def test_placeholder_values_are_substituted_before_typing(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    redactor = SecretRedactor({PLACEHOLDER_PASSWORD: "correct horse"})
    tools = BrowserTools(browser_session, redactor=redactor)
    tools.navigate("/login.html")

    result = tools.fill("#password", PLACEHOLDER_PASSWORD)

    assert result.ok is True
    assert browser_session.page.input_value("#password") == "correct horse"
    assert "correct horse" not in str(result.data)


def test_observations_and_assertions_do_not_expose_credentials(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    redactor = SecretRedactor(
        {
            PLACEHOLDER_USERNAME: "alice",
            PLACEHOLDER_PASSWORD: "hunter2",
        }
    )
    tools = BrowserTools(browser_session, redactor=redactor)
    observer = PageObserver(browser_session, redactor=redactor)
    assertions = Assertions(browser_session, redactor=redactor)

    tools.navigate("/login.html")
    assert tools.fill("#username", PLACEHOLDER_USERNAME).ok is True
    assert tools.fill("#password", PLACEHOLDER_PASSWORD).ok is True
    assert tools.click("#login").ok is True

    observation = observer.observe()
    text = observation.to_text()
    assert "alice" not in text
    assert "hunter2" not in text
    assert PLACEHOLDER_USERNAME in text
    assert PLACEHOLDER_PASSWORD in text

    evidence = assertions.assert_visible("#welcome")
    assert evidence.passed is True
    assert "alice" not in evidence.evidence
    assert "hunter2" not in (evidence.url or "")
