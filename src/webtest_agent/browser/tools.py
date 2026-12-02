"""Browser action tools: a thin, deterministic wrapper around Playwright.

Every tool returns a :class:`ToolResult` instead of raising for ordinary
automation failures (element missing, timeout, bad selector). The agent loop
can therefore feed the error back to the LLM and decide what to do next, while
programmer errors such as a closed session still raise.

Tools never echo user input back in their result: ``fill`` deliberately omits
the value so a password can never reach a step log or a trace attribute.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from playwright.sync_api import Error as PlaywrightError

from webtest_agent.browser.session import BrowserSession, short_error

WaitState = Literal["attached", "detached", "hidden", "visible"]


@dataclass(slots=True)
class ToolResult:
    """The short, structured outcome of one browser tool call."""

    ok: bool
    url: str | None = None
    error: str | None = None
    duration_ms: int = 0
    data: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view, stable enough for step logs."""
        return asdict(self)


class BrowserTools:
    """Action tools bound to one :class:`BrowserSession` and its page."""

    def __init__(self, session: BrowserSession) -> None:
        self.session = session

    def _execute(self, action: Callable[[], dict[str, Any] | None]) -> ToolResult:
        started = time.perf_counter()
        try:
            data = action() or {}
        except (PlaywrightError, ValueError, OSError) as error:
            return ToolResult(
                ok=False,
                url=self.session.current_url,
                error=short_error(error),
                duration_ms=round((time.perf_counter() - started) * 1000),
            )
        return ToolResult(
            ok=True,
            url=self.session.current_url,
            duration_ms=round((time.perf_counter() - started) * 1000),
            data=data,
        )

    def navigate(self, url: str) -> ToolResult:
        """Navigate to an absolute URL or a path relative to ``base_url``."""
        target = self.session.resolve_url(url)
        page = self.session.page

        def action() -> dict[str, Any]:
            response = page.goto(target, wait_until="domcontentloaded")
            return {
                "title": page.title(),
                "status": response.status if response is not None else None,
            }

        return self._execute(action)

    def click(self, selector: str) -> ToolResult:
        """Click the first element matching ``selector``.

        Playwright waits for any navigation initiated by the click, so the
        result already carries the destination URL.
        """
        page = self.session.page

        def action() -> dict[str, Any]:
            page.click(selector)
            return {"title": page.title()}

        return self._execute(action)

    def fill(self, selector: str, value: str) -> ToolResult:
        """Replace the value of an input or textarea."""
        page = self.session.page

        def action() -> dict[str, Any]:
            page.fill(selector, value)
            # The value is intentionally not returned; it may be a secret.
            return {}

        return self._execute(action)

    def select(self, selector: str, value: str | list[str]) -> ToolResult:
        """Select one or more ``<option>`` values in a ``<select>``."""
        page = self.session.page

        def action() -> dict[str, Any]:
            selected = page.select_option(selector, value=value)
            return {"selected": selected}

        return self._execute(action)

    def press_key(self, key: str, selector: str | None = None) -> ToolResult:
        """Press ``key`` on an element, or on the page when no selector is given."""
        page = self.session.page

        def action() -> dict[str, Any]:
            if selector is None:
                page.keyboard.press(key)
            else:
                page.press(selector, key)
            return {"title": page.title()}

        return self._execute(action)

    def wait_for(
        self,
        selector: str,
        *,
        state: WaitState = "visible",
        timeout_ms: int | None = None,
    ) -> ToolResult:
        """Wait until ``selector`` reaches ``state`` within the timeout."""
        page = self.session.page

        def action() -> dict[str, Any]:
            page.wait_for_selector(selector, state=state, timeout=timeout_ms)
            return {}

        return self._execute(action)

    def screenshot(self, path: str | Path, *, full_page: bool = False) -> ToolResult:
        """Save a PNG screenshot to ``path`` (parent folders are created)."""
        page = self.session.page
        target = Path(path)

        def action() -> dict[str, Any]:
            target.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(target), full_page=full_page)
            return {"path": str(target), "full_page": full_page}

        return self._execute(action)
