"""Deterministic assertion tools the agent must call to conclude a test (M3).

The LLM can propose a verdict, but only these checks can produce evidence that
an expected outcome was met. Each tool returns an :class:`AssertionResult`
instead of raising for ordinary mismatches, so the agent loop can feed the
evidence back to the model. Invalid selectors and bad regular expressions are
reported as ``error`` on the result rather than as a failed assertion.

Assertions check immediately by default. Pass ``timeout_ms`` (or construct the
class with ``default_timeout_ms``) to poll for asynchronously rendered content;
polling never changes the verdict rule, only how long the check waits.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Literal

from playwright.sync_api import Error as PlaywrightError

from webtest_agent.browser.observe import truncate_text
from webtest_agent.browser.selectors import to_locator
from webtest_agent.browser.session import BrowserSession, short_error

if TYPE_CHECKING:
    from playwright.sync_api import Locator

    from webtest_agent.safety.redact import SecretRedactor

MatchMode = Literal["contains", "equals", "regex"]

_EVIDENCE_CHARS = 300
_POLL_INTERVAL_S = 0.1
_MATCH_MODES = frozenset({"contains", "equals", "regex"})


@dataclass(slots=True)
class AssertionResult:
    """The pass/fail outcome of one deterministic assertion.

    ``passed`` is the assertion verdict. ``error`` is reserved for tool
    problems such as an invalid selector or regular expression; a missing
    element is a normal failed assertion, not a tool error.
    """

    assertion: str
    passed: bool
    evidence: str
    url: str | None = None
    duration_ms: int = 0
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view for step logs and traces."""
        return asdict(self)


class Assertions:
    """Assertion tools bound to one :class:`BrowserSession` and its page."""

    def __init__(
        self,
        session: BrowserSession,
        *,
        default_timeout_ms: int = 0,
        redactor: SecretRedactor | None = None,
    ) -> None:
        if default_timeout_ms < 0:
            raise ValueError("default_timeout_ms must not be negative")
        self.session = session
        self.default_timeout_ms = default_timeout_ms
        self.redactor = redactor

    def assert_url(
        self,
        expected: str,
        *,
        mode: MatchMode = "contains",
        timeout_ms: int | None = None,
    ) -> AssertionResult:
        """Check the current page URL against ``expected``.

        ``contains`` is the default because query strings and trailing slashes
        make exact URL equality brittle. Use ``regex`` for path patterns.
        """
        started = time.perf_counter()
        expected = self._substitute(expected)
        invalid = _validate_mode(mode, expected)
        if invalid is not None:
            return self._result("assert_url", False, invalid, started=started, error=invalid)

        def check() -> tuple[bool, str, str | None]:
            actual = self.session.current_url or ""
            passed = _matches(actual, expected, mode)
            verdict = "matches" if passed else "does not match"
            return passed, self._clip(f"URL {actual!r} {verdict} {mode} {expected!r}"), None

        passed, evidence, error = self._poll(check, timeout_ms)
        return self._result("assert_url", passed, evidence, started=started, error=error)

    def assert_visible(
        self,
        selector: str,
        *,
        timeout_ms: int | None = None,
    ) -> AssertionResult:
        """Check that at least one element matching ``selector`` is visible."""
        started = time.perf_counter()

        def check() -> tuple[bool, str, str | None]:
            try:
                locator = to_locator(self.session.page, selector)
                count = locator.count()
                if count == 0:
                    return False, self._clip(f"no element matches {selector!r}"), None
                found, text = _first_visible(locator, count)
                if found:
                    suffix = f": {self._clip(text)}" if text else ""
                    return True, self._clip(f"{selector!r} is visible{suffix}"), None
                return False, self._clip(f"{selector!r} exists but is not visible"), None
            except PlaywrightError as error:
                return False, self._clip(f"could not check {selector!r}"), short_error(error)

        passed, evidence, error = self._poll(check, timeout_ms)
        return self._result("assert_visible", passed, evidence, started=started, error=error)

    def assert_not_visible(
        self,
        selector: str,
        *,
        timeout_ms: int | None = None,
    ) -> AssertionResult:
        """Check that no element matching ``selector`` is visible.

        A selector that matches nothing passes: "not visible" includes absent.
        """
        started = time.perf_counter()

        def check() -> tuple[bool, str, str | None]:
            try:
                locator = to_locator(self.session.page, selector)
                count = locator.count()
                if count == 0:
                    return True, self._clip(f"no element matches {selector!r}"), None
                found, text = _first_visible(locator, count)
                if not found:
                    return True, self._clip(f"{selector!r} is not visible"), None
                suffix = f": {self._clip(text)}" if text else ""
                return False, self._clip(f"{selector!r} is visible{suffix}"), None
            except PlaywrightError as error:
                return False, self._clip(f"could not check {selector!r}"), short_error(error)

        passed, evidence, error = self._poll(check, timeout_ms)
        return self._result("assert_not_visible", passed, evidence, started=started, error=error)

    def assert_text(
        self,
        selector: str,
        expected: str,
        *,
        mode: MatchMode = "contains",
        timeout_ms: int | None = None,
    ) -> AssertionResult:
        """Check the rendered text of the first element matching ``selector``.

        ``contains`` is the default because pages often add surrounding
        whitespace or labels; use ``equals`` for exact headings and ``regex``
        for patterns.
        """
        started = time.perf_counter()
        expected = self._substitute(expected)
        invalid = _validate_mode(mode, expected)
        if invalid is not None:
            return self._result("assert_text", False, invalid, started=started, error=invalid)

        def check() -> tuple[bool, str, str | None]:
            try:
                locator = to_locator(self.session.page, selector)
                if locator.count() == 0:
                    return False, self._clip(f"no element matches {selector!r}"), None
                actual = " ".join(locator.first.inner_text().split())
                passed = _matches(actual, expected, mode)
                verdict = "matches" if passed else "does not match"
                return (
                    passed,
                    self._clip(f"{selector!r} text {actual!r} {verdict} {mode} {expected!r}"),
                    None,
                )
            except PlaywrightError as error:
                return False, self._clip(f"could not read {selector!r}"), short_error(error)

        passed, evidence, error = self._poll(check, timeout_ms)
        return self._result("assert_text", passed, evidence, started=started, error=error)

    def assert_count(
        self,
        selector: str,
        expected: int,
        *,
        timeout_ms: int | None = None,
    ) -> AssertionResult:
        """Check that exactly ``expected`` elements match ``selector``."""
        if expected < 0:
            raise ValueError("expected must not be negative")
        started = time.perf_counter()

        def check() -> tuple[bool, str, str | None]:
            try:
                actual = to_locator(self.session.page, selector).count()
            except PlaywrightError as error:
                return False, self._clip(f"could not count {selector!r}"), short_error(error)
            passed = actual == expected
            evidence = f"found {actual} element(s) for {selector!r} (expected {expected})"
            return passed, self._clip(evidence), None

        passed, evidence, error = self._poll(check, timeout_ms)
        return self._result("assert_count", passed, evidence, started=started, error=error)

    def assert_checked(
        self,
        selector: str,
        expected: bool = True,
        *,
        timeout_ms: int | None = None,
    ) -> AssertionResult:
        """Check the checked state of checkbox or radio elements.

        ``expected=True`` (the default) passes when at least one matching
        element is checked; ``expected=False`` passes only when none are. A
        selector that matches nothing is a normal failed assertion, but a
        selector that matches only non-checkable elements is a tool error:
        Playwright cannot report a checked state for them.
        """
        if not isinstance(expected, bool):
            raise ValueError("expected must be a boolean")
        started = time.perf_counter()

        def check() -> tuple[bool, str, str | None]:
            try:
                locator = to_locator(self.session.page, selector)
                count = locator.count()
                if count == 0:
                    return False, self._clip(f"no element matches {selector!r}"), None
                states = _checked_states(locator, count)
                if not states:
                    return (
                        False,
                        self._clip(f"could not check {selector!r}"),
                        f"{selector!r} does not match a checkbox or radio button",
                    )
                checked = sum(states)
                passed = (checked > 0) == expected
                wanted = "at least one checked" if expected else "none checked"
                evidence = (
                    f"{checked} of {len(states)} matching element(s) checked "
                    f"for {selector!r} (expected {wanted})"
                )
                return passed, self._clip(evidence), None
            except PlaywrightError as error:
                return False, self._clip(f"could not check {selector!r}"), short_error(error)

        passed, evidence, error = self._poll(check, timeout_ms)
        return self._result("assert_checked", passed, evidence, started=started, error=error)

    def _poll(
        self,
        check: Callable[[], tuple[bool, str, str | None]],
        timeout_ms: int | None,
    ) -> tuple[bool, str, str | None]:
        """Run ``check`` once, then poll until it passes, errors or times out."""
        timeout = self.default_timeout_ms if timeout_ms is None else timeout_ms
        if timeout < 0:
            raise ValueError("timeout_ms must not be negative")

        deadline = time.perf_counter() + timeout / 1000
        while True:
            passed, evidence, error = check()
            if passed or error is not None or time.perf_counter() >= deadline:
                return passed, evidence, error
            time.sleep(_POLL_INTERVAL_S)

    def _substitute(self, text: str) -> str:
        """Expand known ``{{NAME}}`` placeholders before matching."""
        return self.redactor.substitute(text) if self.redactor is not None else text

    def _clip(self, text: str) -> str:
        """Redact before clipping so a long secret cannot leave a fragment."""
        if self.redactor is not None:
            text = self.redactor.redact(text)
        clipped, _ = truncate_text(text, _EVIDENCE_CHARS)
        return clipped

    def _result(
        self,
        assertion: str,
        passed: bool,
        evidence: str,
        *,
        started: float,
        error: str | None = None,
    ) -> AssertionResult:
        evidence = self._clip(evidence)
        url = self.session.current_url
        if self.redactor is not None:
            if url is not None:
                url = self.redactor.redact(url)
            if error is not None:
                error = self.redactor.redact(error)
        return AssertionResult(
            assertion=assertion,
            passed=passed,
            evidence=evidence,
            url=url,
            duration_ms=round((time.perf_counter() - started) * 1000),
            error=error,
        )


def _first_visible(locator: Locator, count: int) -> tuple[bool, str]:
    """Return the first visible match's text, or ``(False, "")`` when none is."""
    for index in range(count):
        try:
            element = locator.nth(index)
            if element.is_visible():
                return True, " ".join(element.inner_text().split())
        except PlaywrightError:
            continue
    return False, ""


def _checked_states(locator: Locator, count: int) -> list[bool]:
    """Return each match's checked state, skipping non-checkable elements."""
    states: list[bool] = []
    for index in range(count):
        try:
            states.append(locator.nth(index).is_checked())
        except PlaywrightError:
            continue
    return states


def _validate_mode(mode: str, pattern: str) -> str | None:
    if mode not in _MATCH_MODES:
        return f"invalid match mode {mode!r}; use one of {sorted(_MATCH_MODES)}"
    if mode == "regex":
        try:
            re.compile(pattern)
        except re.error as error:
            return f"invalid regular expression {pattern!r}: {error}"
    return None


def _matches(actual: str, expected: str, mode: str) -> bool:
    if mode == "equals":
        return actual == expected
    if mode == "contains":
        return expected in actual
    if mode == "regex":
        return re.search(expected, actual) is not None
    raise ValueError(f"unknown match mode: {mode!r}")
