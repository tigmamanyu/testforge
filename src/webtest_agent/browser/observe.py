"""Compact page observations for the agent's decision step (M3).

The LLM never sees a raw DOM or a screenshot by default. It sees a short,
budgeted text view of the page: the URL, title, a truncated ARIA snapshot,
visible alerts/toasts, and recent console or network errors. That is enough to
choose the next action without blowing the prompt budget (PLAN.md §6, M3).

Console, page and network errors are buffered from the moment the observer is
created, so an error raised by the action that just ran is still visible in the
next observation. Screenshots are deliberately *not* part of an observation;
the harness captures one only on request or on failure (M6).

The observer is bound to one :class:`~webtest_agent.browser.session.BrowserSession`
and must be created after the session has started::

    with browser.new_session(config) as session:
        observer = PageObserver(session)
        BrowserTools(session).navigate("/login")
        print(observer.observe().to_text())
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from webtest_agent.browser.session import BrowserSession

if TYPE_CHECKING:
    from playwright.sync_api import ConsoleMessage, Page, Request, Response

    from webtest_agent.safety.redact import SecretRedactor

DEFAULT_MAX_CHARS = 6000
DEFAULT_MAX_ENTRIES = 10
DEFAULT_ENTRY_CHARS = 300

# Role-based alert selectors plus the class/test-id conventions used by common
# toast and alert components. The list is intentionally modest: broad matches
# on every page would bury the useful message in noise.
DEFAULT_ALERT_SELECTOR = (
    '[role="alert"], [role="status"], [aria-live]:not([aria-live="off"]), '
    ".toast, .alert, [data-testid*='toast'], [data-testid*='alert']"
)

_TRUNCATION_MARKER = "... [truncated]"
_MAX_ALERT_CANDIDATES = 50


def truncate_text(text: str, limit: int) -> tuple[str, bool]:
    """Return ``text`` capped at ``limit`` characters and whether it was cut.

    The head of the text is kept, because page structure and error messages
    usually matter more than their tail. A marker is appended when there is
    room for it so the LLM knows the view is incomplete.
    """
    if limit < 0:
        raise ValueError("limit must not be negative")
    if len(text) <= limit:
        return text, False
    if limit <= len(_TRUNCATION_MARKER):
        return text[:limit], True
    return text[: limit - len(_TRUNCATION_MARKER)] + _TRUNCATION_MARKER, True


def _one_line(value: object) -> str:
    """Collapse arbitrary text to a single, trimmed line."""
    return " ".join(str(value).split())


@dataclass(slots=True)
class Observation:
    """A compact, budgeted view of the current page.

    ``to_text()`` is the form sent to the LLM. ``as_dict()`` is the form stored
    in step logs and traces. ``fit()`` trims the ARIA snapshot until the whole
    rendered observation fits ``max_chars``; fixed metadata (URL, alerts,
    errors) wins over the page snapshot.
    """

    url: str
    title: str
    aria: str
    alerts: list[str] = field(default_factory=list)
    console_errors: list[str] = field(default_factory=list)
    network_errors: list[str] = field(default_factory=list)
    truncated: bool = False
    max_chars: int = DEFAULT_MAX_CHARS

    def __post_init__(self) -> None:
        if self.max_chars < 1:
            raise ValueError("max_chars must be greater than zero")
        self.fit()

    def _render(self) -> str:
        lines = [f"URL: {self.url}", f"TITLE: {self.title}"]
        if self.alerts:
            lines.append("ALERTS:")
            lines.extend(f"  - {item}" for item in self.alerts)
        if self.console_errors:
            lines.append("CONSOLE ERRORS:")
            lines.extend(f"  - {item}" for item in self.console_errors)
        if self.network_errors:
            lines.append("NETWORK ERRORS:")
            lines.extend(f"  - {item}" for item in self.network_errors)
        lines.append("PAGE (ARIA):")
        if self.aria:
            lines.append(self.aria)
        else:
            lines.append("(truncated)" if self.truncated else "(empty)")
        return "\n".join(lines)

    def to_text(self) -> str:
        """Render the observation, hard-capped at ``max_chars`` characters."""
        text = self._render()
        if len(text) <= self.max_chars:
            return text
        clipped, _ = truncate_text(text, self.max_chars)
        return clipped

    def fit(self) -> Observation:
        """Trim the ARIA snapshot so the rendered observation fits the budget.

        This runs automatically when an :class:`Observation` is created; calling
        it again is harmless.
        """
        rendered = self._render()
        if len(rendered) <= self.max_chars:
            return self

        # Everything except the ARIA body is fixed metadata; give the snapshot
        # whatever budget is left, even if that means dropping it entirely.
        overhead = len(rendered) - len(self.aria)
        available = max(self.max_chars - overhead, 0)
        self.aria, _ = truncate_text(self.aria, available)
        self.truncated = True
        return self

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view for step logs and traces."""
        return {
            "url": self.url,
            "title": self.title,
            "aria": self.aria,
            "alerts": list(self.alerts),
            "console_errors": list(self.console_errors),
            "network_errors": list(self.network_errors),
            "truncated": self.truncated,
            "char_count": len(self.to_text()),
        }


class PageObserver:
    """Build observations and buffer page errors for one browser session."""

    def __init__(
        self,
        session: BrowserSession,
        *,
        max_chars: int = DEFAULT_MAX_CHARS,
        alert_selector: str = DEFAULT_ALERT_SELECTOR,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        entry_chars: int = DEFAULT_ENTRY_CHARS,
        redactor: SecretRedactor | None = None,
    ) -> None:
        if max_chars < 1:
            raise ValueError("max_chars must be greater than zero")
        if max_entries < 1:
            raise ValueError("max_entries must be greater than zero")
        if entry_chars < 1:
            raise ValueError("entry_chars must be greater than zero")

        self.session = session
        self.max_chars = max_chars
        self.alert_selector = alert_selector
        self.max_entries = max_entries
        self.entry_chars = entry_chars
        self.redactor = redactor
        self._console_errors: deque[str] = deque(maxlen=max_entries)
        self._network_errors: deque[str] = deque(maxlen=max_entries)
        self._attach(session.page)

    def observe(self) -> Observation:
        """Capture the current page as a budgeted, secret-free :class:`Observation`."""
        page = self.session.page
        return Observation(
            url=self._redact(self.session.current_url or ""),
            title=self._redact(self._safe_title(page)),
            aria=self._redact(self._aria_snapshot(page)),
            alerts=[self._redact(item) for item in self._visible_alerts(page)],
            console_errors=[self._redact(item) for item in self._console_errors],
            network_errors=[self._redact(item) for item in self._network_errors],
            max_chars=self.max_chars,
        )

    def _redact(self, text: str) -> str:
        return self.redactor.redact(text) if self.redactor is not None else text

    def clear_errors(self) -> None:
        """Forget buffered console and network errors."""
        self._console_errors.clear()
        self._network_errors.clear()

    def _attach(self, page: Page) -> None:
        page.on("console", self._on_console)
        page.on("pageerror", self._on_page_error)
        page.on("response", self._on_response)
        page.on("requestfailed", self._on_request_failed)

    def _on_console(self, message: ConsoleMessage) -> None:
        try:
            if message.type != "error":
                return
            text = _one_line(message.text)
        except Exception:  # an event handler must never break the session
            return
        self._record(self._console_errors, f"console.error: {text}")

    def _on_page_error(self, error: object) -> None:
        try:
            text = _one_line(error)
        except Exception:  # an event handler must never break the session
            return
        self._record(self._console_errors, f"pageerror: {text}")

    def _on_response(self, response: Response) -> None:
        try:
            status = response.status
            if status < 400:
                return
            request = response.request
            message = f"HTTP {status} {request.method} {_one_line(response.url)}"
        except Exception:  # an event handler must never break the session
            return
        self._record(self._network_errors, message)

    def _on_request_failed(self, request: Request) -> None:
        try:
            failure = request.failure or "request failed"
            message = (
                f"{request.method} {_one_line(request.url)} ({_one_line(failure)})"
            )
        except Exception:  # an event handler must never break the session
            return
        self._record(self._network_errors, message)

    def _record(self, buffer: deque[str], message: str) -> None:
        text = _one_line(message)
        if not text:
            return
        clipped, _ = truncate_text(text, self.entry_chars)
        if clipped not in buffer:
            buffer.append(clipped)

    @staticmethod
    def _safe_title(page: Page) -> str:
        try:
            return _one_line(page.title())
        except Exception:  # a crashed or closing page may be unreadable
            return ""

    @staticmethod
    def _aria_snapshot(page: Page) -> str:
        try:
            snapshot = page.locator("body").aria_snapshot()
        except Exception:
            # Fall back to rendered text when ARIA is unavailable, e.g. on a
            # non-HTML document or a page that is mid-navigation.
            try:
                snapshot = page.inner_text("body")
            except Exception:
                return ""
        return str(snapshot).strip()

    def _visible_alerts(self, page: Page) -> list[str]:
        try:
            locator = page.locator(self.alert_selector)
            count = min(locator.count(), _MAX_ALERT_CANDIDATES)
        except Exception:
            return []

        seen: set[str] = set()
        alerts: list[str] = []
        for index in range(count):
            try:
                element = locator.nth(index)
                if not element.is_visible():
                    continue
                text = _one_line(element.inner_text())
            except Exception:
                continue
            if not text or text in seen:
                continue
            seen.add(text)
            clipped, _ = truncate_text(text, self.entry_chars)
            alerts.append(clipped)
            if len(alerts) >= self.max_entries:
                break
        return alerts
