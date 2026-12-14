"""Browser action tools: a thin, deterministic wrapper around Playwright.

Every tool returns a :class:`ToolResult` instead of raising for ordinary
automation failures (element missing, timeout, bad selector). The agent loop
can therefore feed the error back to the LLM and decide what to do next, while
programmer errors such as a closed session still raise.

Tools never echo user input back in their result: ``fill`` deliberately omits
the value so a password can never reach a step log or a trace attribute.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from playwright.sync_api import Error as PlaywrightError

from webtest_agent.browser.selectors import to_locator
from webtest_agent.browser.session import BrowserSession, short_error
from webtest_agent.safety.guardrails import (
    ActionDeniedError,
    Guardrails,
    GuardrailViolation,
)
from webtest_agent.safety.human import (
    HumanActionDecision,
    HumanActionPrompt,
    HumanActionRequest,
    NonInteractiveHumanActionPrompt,
)
from webtest_agent.safety.redact import SecretRedactor

WaitState = Literal["attached", "detached", "hidden", "visible"]


@dataclass(slots=True)
class ToolResult:
    """The short, structured outcome of one browser tool call."""

    ok: bool
    url: str | None = None
    error: str | None = None
    duration_ms: int = 0
    data: dict[str, Any] = field(default_factory=dict)
    denied: bool = False

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view, stable enough for step logs."""
        return asdict(self)


class BrowserTools:
    """Action tools bound to one :class:`BrowserSession` and its page.

    Passing ``guardrails`` makes every navigation check the host allowlist
    before *and after* the page loads (so redirects cannot escape) and makes
    every interactive tool refuse destructive action patterns. Passing a
    ``redactor`` substitutes ``{{TEST_*}}`` placeholders immediately before a
    value is typed and masks secrets in every result, error and URL.

    Both are optional for the standalone M2 tests, but the harness wires them
    from ``Settings`` so a run cannot accidentally bypass them.

    ``human_prompt`` is the terminal channel used by :meth:`wait_for_human`;
    without one, a human-only action is refused instead of hanging in CI.
    """

    def __init__(
        self,
        session: BrowserSession,
        *,
        guardrails: Guardrails | None = None,
        redactor: SecretRedactor | None = None,
        human_prompt: HumanActionPrompt | None = None,
    ) -> None:
        self.session = session
        self.guardrails = guardrails
        self.human_prompt = human_prompt or NonInteractiveHumanActionPrompt()
        if redactor is not None:
            self.redactor = redactor
        elif guardrails is not None:
            self.redactor = guardrails.redactor
        else:
            self.redactor = SecretRedactor()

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

    def _scrub(self, result: ToolResult) -> ToolResult:
        """Mask secrets in every field that can end up in a log or trace."""
        if result.error is not None:
            result.error = self.redactor.redact(result.error)
        if result.url is not None:
            result.url = self.redactor.redact(result.url)
        result.data = self.redactor.redact_data(result.data)
        return result

    def _violation(self, error: GuardrailViolation) -> ToolResult:
        return self._scrub(
            ToolResult(
                ok=False,
                url=self.session.current_url,
                error=str(error),
                denied=isinstance(error, ActionDeniedError),
            )
        )

    def _guard_navigation(self, url: str) -> ToolResult | None:
        if self.guardrails is None:
            return None
        try:
            self.guardrails.check_navigation(url)
        except GuardrailViolation as error:
            return self._violation(error)
        return None

    def _guard_action(
        self, tool: str, arguments: Mapping[str, Any]
    ) -> ToolResult | None:
        if self.guardrails is None:
            return None
        try:
            self.guardrails.check_action(tool, arguments)
        except GuardrailViolation as error:
            return self._violation(error)
        return None

    def _leave_page(self) -> None:
        """Move away from a disallowed page after a redirect."""
        try:
            self.session.page.goto("about:blank")
        except Exception:  # leaving an unsafe page must never raise
            pass

    def _enforce_final_url(self, result: ToolResult) -> ToolResult:
        """Check where an action ended up and leave the page if it is unsafe."""
        if result.ok and self.guardrails is not None:
            try:
                self.guardrails.check_navigation(result.url or "")
            except GuardrailViolation as error:
                self._leave_page()
                return self._violation(error)
        return self._scrub(result)

    def _element_label(self, selector: str) -> str:
        """Best-effort label for a control, used only by the action guard.

        A destructive button may have an opaque id such as ``#action``; its
        visible text (or aria-label, title, value, name, href) is what the
        blocked-pattern check actually needs. Failures are ignored: the guard
        still sees the selector.
        """
        try:
            locator = to_locator(self.session.page, selector)
            if locator.count() == 0:
                return ""
            element = locator.first
            values = [
                element.inner_text(timeout=1000),
                element.get_attribute("aria-label"),
                element.get_attribute("title"),
                element.get_attribute("value"),
                element.get_attribute("name"),
                element.get_attribute("href"),
                element.get_attribute("formaction"),
            ]
        except (PlaywrightError, ValueError):
            return ""
        return " ".join(str(value) for value in values if value).strip()

    def navigate(self, url: str) -> ToolResult:
        """Navigate to an absolute URL or a path relative to ``base_url``."""
        target = self.redactor.substitute(self.session.resolve_url(url))
        if (blocked := self._guard_navigation(target)) is not None:
            return blocked
        if (blocked := self._guard_action("navigate", {"url": target})) is not None:
            return blocked
        page = self.session.page

        def action() -> dict[str, Any]:
            response = page.goto(target, wait_until="domcontentloaded")
            return {
                "title": page.title(),
                "status": response.status if response is not None else None,
            }

        return self._enforce_final_url(self._execute(action))

    def click(self, selector: str) -> ToolResult:
        """Click the first element matching ``selector``.

        Playwright waits for any navigation initiated by the click, so the
        result already carries the destination URL.
        """
        arguments: dict[str, Any] = {"selector": selector}
        if self.guardrails is not None:
            label = self._element_label(selector)
            if label:
                arguments["label"] = label
        if (blocked := self._guard_action("click", arguments)) is not None:
            return blocked
        page = self.session.page

        def action() -> dict[str, Any]:
            locator = to_locator(page, selector).first
            # Keep the element around long enough to know whether this click
            # submits a form. Client-side form handlers often start a request
            # and redirect only after it completes; Locator.click() itself only
            # waits for a navigation that has already started.
            submits_form = locator.evaluate(
                "element => Boolean(element.closest('form'))"
            )
            previous_url = page.url
            locator.click()
            if submits_form and page.url == previous_url:
                try:
                    page.wait_for_load_state("networkidle", timeout=1000)
                except PlaywrightError:
                    # A page may keep background requests open. The click is
                    # still valid; return the current page for the next observe.
                    pass
            return {"title": page.title()}

        return self._enforce_final_url(self._execute(action))

    def fill(self, selector: str, value: str) -> ToolResult:
        """Replace the value of an input or textarea.

        ``value`` may contain a ``{{TEST_*}}`` placeholder; the real secret is
        substituted here and is intentionally not returned in the result.
        """
        resolved = self.redactor.substitute(value)
        if (
            blocked := self._guard_action(
                "fill", {"selector": selector, "value": resolved}
            )
        ) is not None:
            return blocked
        page = self.session.page

        def action() -> dict[str, Any]:
            to_locator(page, selector).first.fill(resolved)
            # The value is intentionally not returned; it may be a secret.
            return {}

        return self._scrub(self._execute(action))

    def select(self, selector: str, value: str | list[str]) -> ToolResult:
        """Select one or more ``<option>`` values in a ``<select>``."""
        resolved: str | list[str]
        if isinstance(value, str):
            resolved = self.redactor.substitute(value)
        else:
            resolved = [self.redactor.substitute(item) for item in value]
        if (
            blocked := self._guard_action(
                "select", {"selector": selector, "value": resolved}
            )
        ) is not None:
            return blocked
        page = self.session.page

        def action() -> dict[str, Any]:
            selected = to_locator(page, selector).first.select_option(value=resolved)
            return {"selected": selected}

        return self._scrub(self._execute(action))

    def press_key(self, key: str, selector: str | None = None) -> ToolResult:
        """Press ``key`` on an element, or on the page when no selector is given."""
        arguments: dict[str, Any] = {"key": key}
        if selector is not None:
            arguments["selector"] = selector
        if (blocked := self._guard_action("press_key", arguments)) is not None:
            return blocked
        page = self.session.page

        def action() -> dict[str, Any]:
            if selector is None:
                page.keyboard.press(key)
            else:
                to_locator(page, selector).first.press(key)
            return {"title": page.title()}

        return self._enforce_final_url(self._execute(action))

    def wait_for(
        self,
        selector: str,
        *,
        state: WaitState = "visible",
        timeout_ms: int | None = None,
    ) -> ToolResult:
        """Wait until ``selector`` reaches ``state`` within the timeout.

        ARIA snapshot syntax is accepted here too, so waiting for
        ``textbox "Email"`` works the same as waiting for ``#email``.
        """
        page = self.session.page

        def action() -> dict[str, Any]:
            to_locator(page, selector).first.wait_for(state=state, timeout=timeout_ms)
            return {}

        return self._scrub(self._execute(action))

    def wait_for_human(
        self,
        instruction: str,
        *,
        verify_selector: str | None = None,
        verify_timeout_ms: int = 10_000,
    ) -> ToolResult:
        """Pause for an action only a human can perform in the headed browser.

        The instruction is shown in the terminal; the human acts in the real
        browser and answers ``yes``/``done`` or ``no``. The tool is not evidence:
        the model must re-observe the page and assert the concrete result.

        Human thinking time is excluded from the run timeout, but the step still
        counts against the step cap. Headless and non-interactive runs refuse
        immediately instead of waiting for a keyboard that is not there.
        """
        started = time.perf_counter()

        def refused(error: str) -> ToolResult:
            return self._scrub(
                ToolResult(
                    ok=False,
                    url=self.session.current_url,
                    error=error,
                    duration_ms=round((time.perf_counter() - started) * 1000),
                )
            )

        if not instruction.strip():
            return refused("instruction must not be empty")
        if self.session.config.headless:
            return refused(
                "wait_for_human needs a headed browser; rerun with HEADLESS=false"
            )
        if not self.human_prompt.interactive:
            return refused(
                "wait_for_human needs an interactive terminal; "
                "human actions are disabled in this run"
            )

        request = HumanActionRequest(
            instruction=instruction.strip(),
            verify_hint=verify_selector,
        )
        decision = self._ask_human(request)
        if not decision.done:
            note = decision.note or "the human did not confirm the action"
            return self._scrub(
                ToolResult(
                    ok=False,
                    url=self.session.current_url,
                    error=f"human reported the action was not done: {note}",
                    duration_ms=round((time.perf_counter() - started) * 1000),
                    data={"human_action": "no"},
                )
            )

        if verify_selector is None:
            return self._scrub(
                ToolResult(
                    ok=True,
                    url=self.session.current_url,
                    duration_ms=round((time.perf_counter() - started) * 1000),
                    data={"human_action": "yes", "verified": False},
                )
            )

        page = self.session.page
        try:
            locator = to_locator(page, verify_selector).first
            remaining_ms = max(0, verify_timeout_ms)
            visible = locator.is_visible()
            while not visible and remaining_ms > 0:
                step_ms = min(100, remaining_ms)
                page.wait_for_timeout(step_ms)
                remaining_ms -= step_ms
                visible = locator.is_visible()
        except (PlaywrightError, ValueError, OSError) as error:
            return self._scrub(
                ToolResult(
                    ok=False,
                    url=self.session.current_url,
                    error=short_error(error),
                    duration_ms=round((time.perf_counter() - started) * 1000),
                    data={"human_action": "yes", "verified": False},
                )
            )

        if not visible:
            return self._scrub(
                ToolResult(
                    ok=False,
                    url=self.session.current_url,
                    error=f"human said done but {verify_selector!r} is not visible",
                    duration_ms=round((time.perf_counter() - started) * 1000),
                    data={"human_action": "yes", "verified": False},
                )
            )
        return self._scrub(
            ToolResult(
                ok=True,
                url=self.session.current_url,
                duration_ms=round((time.perf_counter() - started) * 1000),
                data={
                    "human_action": "yes",
                    "verified": True,
                    "selector": verify_selector,
                },
            )
        )

    def _ask_human(self, request: HumanActionRequest) -> HumanActionDecision:
        """Ask the terminal in a worker thread while Playwright keeps pumping.

        A sync Playwright page only dispatches events during Playwright calls,
        so the main thread must keep calling ``page.wait_for_timeout`` while the
        human thinks. The worker never touches Playwright.
        """
        decisions: list[HumanActionDecision] = []

        def run() -> None:
            try:
                decisions.append(self.human_prompt.ask(request))
            except Exception as error:  # a prompt bug must not hang the case
                decisions.append(
                    HumanActionDecision(done=False, note=short_error(error))
                )

        worker = threading.Thread(
            target=run, name="webtest-human-action", daemon=True
        )
        pause = (
            self.guardrails.pause_clock()
            if self.guardrails is not None
            else nullcontext()
        )
        with pause:
            worker.start()
            while worker.is_alive():
                try:
                    self.session.page.wait_for_timeout(50)
                except PlaywrightError:
                    # The page closed while the human was deciding. Stop pumping;
                    # the daemon thread is abandoned, never joined indefinitely.
                    return HumanActionDecision(
                        done=False, note="the page closed before the human answered"
                    )
            worker.join(timeout=0)
        if not decisions:
            return HumanActionDecision(
                done=False, note="the human prompt returned no answer"
            )
        return decisions[0]

    def screenshot(self, path: str | Path, *, full_page: bool = False) -> ToolResult:
        """Save a PNG screenshot to ``path`` (parent folders are created)."""
        page = self.session.page
        target = Path(path)

        def action() -> dict[str, Any]:
            target.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(target), full_page=full_page)
            return {"path": str(target), "full_page": full_page}

        return self._scrub(self._execute(action))
