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

    from webtest_agent.browser.network import NetworkCapture, RequestRecord
    from webtest_agent.safety.redact import SecretRedactor

MatchMode = Literal["contains", "equals", "regex"]

_EVIDENCE_CHARS = 300
_POLL_INTERVAL_S = 0.1
_MATCH_MODES = frozenset({"contains", "equals", "regex"})

# A request may start after the action returns, so a network window is never
# shorter than the minimum even when the model asks for no wait at all. A
# positive assertion waits a little longer by default because it also waits for
# the response status.
_NO_REQUEST_WINDOW_MS = 500
_REQUEST_WINDOW_MS = 1000
_NETWORK_MIN_WINDOW_MS = 250
_NETWORK_POLL_MS = 50

# One round trip reads everything needed to judge the focused element. Keys are
# limited to what the verdict and evidence use; the script never reads input
# values, so a typed password cannot reach a log.
_FOCUS_SCRIPT = """
() => {
  const el = document.activeElement;
  const tag = el ? el.tagName.toLowerCase() : "";
  const type = el && typeof el.type === "string" ? el.type.toLowerCase() : "";
  const nonFieldInput = tag === "input" &&
    ["hidden", "button", "submit", "reset", "image"].includes(type);
  const isFormField =
    (tag === "input" || tag === "select" || tag === "textarea") && !nonFieldInput;
  const labels = el && el.labels
    ? Array.from(el.labels)
        .map((label) => (label.textContent || "").trim())
        .filter(Boolean)
    : [];
  return {
    focused: Boolean(el) && tag !== "body",
    isFormField: isFormField,
    tag: tag,
    type: type,
    name: el && typeof el.name === "string" ? el.name : "",
    id: el && typeof el.id === "string" ? el.id : "",
    label: labels.join(" "),
    message:
      el && typeof el.validationMessage === "string" ? el.validationMessage : "",
    valid: el && el.validity ? el.validity.valid : true,
    willValidate:
      el && typeof el.willValidate === "boolean" ? el.willValidate : false,
  };
}
"""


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
        network: NetworkCapture | None = None,
    ) -> None:
        if default_timeout_ms < 0:
            raise ValueError("default_timeout_ms must not be negative")
        self.session = session
        self.default_timeout_ms = default_timeout_ms
        self.redactor = redactor
        self.network = network
        self._network_mark: int | None = None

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

    def assert_validation_message(
        self,
        expected: str,
        *,
        field: str | None = None,
        mode: MatchMode = "equals",
        timeout_ms: int | None = None,
    ) -> AssertionResult:
        """Check the browser's native validation message on the focused field.

        Chromium sets ``validationMessage`` on an invalid field even before a
        submit is attempted, so a passing call does **not** by itself prove that
        submission was blocked. Pair it with ``assert_url``, ``assert_text`` or
        ``assert_no_request`` (registered in TASK-03/TASK-05) to prove that the
        form did not go through.

        The focused element must be a form field (``input``/``select``/
        ``textarea``, excluding hidden/button/submit/reset/image inputs) and
        carry a non-empty message. When ``field`` is supplied, the focused
        element must also be one of its matches; a selector that matches
        nothing is a failed assertion, not a tool error.
        """
        started = time.perf_counter()
        expected = self._substitute(expected)
        invalid = _validate_mode(mode, expected)
        if invalid is not None:
            return self._result(
                "assert_validation_message",
                False,
                invalid,
                started=started,
                error=invalid,
            )

        def check() -> tuple[bool, str, str | None]:
            try:
                focus = self.session.page.evaluate(_FOCUS_SCRIPT)
                if not focus["focused"]:
                    return False, self._clip("no form field is focused"), None
                if not focus["isFormField"]:
                    return (
                        False,
                        self._clip(
                            f"focused element {focus['tag']} is not a form field"
                        ),
                        None,
                    )
                if field is not None:
                    focused = to_locator(self.session.page, field).evaluate_all(
                        "(els) => els.some((el) => el === document.activeElement)"
                    )
                    if not focused:
                        return (
                            False,
                            self._clip(f"focused field does not match {field!r}"),
                            None,
                        )
                description = _focus_description(focus)
                message = focus["message"]
                if not message:
                    return (
                        False,
                        self._clip(f"{description} reports no validation message"),
                        None,
                    )
                passed = _matches(message, expected, mode)
                verdict = "matches" if passed else "does not match"
                valid = str(bool(focus["valid"])).lower()
                return (
                    passed,
                    self._clip(
                        f"{description}: validationMessage {message!r} {verdict} "
                        f"{mode} {expected!r} (validity.valid={valid})"
                    ),
                    None,
                )
            except PlaywrightError as error:
                return (
                    False,
                    self._clip("could not read the focused field's validation message"),
                    short_error(error),
                )

        passed, evidence, error = self._poll(check, timeout_ms)
        return self._result(
            "assert_validation_message", passed, evidence, started=started, error=error
        )

    def mark_network(self) -> None:
        """Record the request-log position just before an action runs.

        The graph calls this immediately before an action that can send a
        request, so :meth:`assert_request` and :meth:`assert_no_request` only
        look at requests started by that action and later. Without a configured
        capture this does nothing.
        """
        if self.network is not None:
            self._network_mark = self.network.mark()

    def assert_request(
        self,
        method: str,
        url_pattern: str,
        *,
        mode: MatchMode = "contains",
        status: int | None = None,
        timeout_ms: int | None = None,
    ) -> AssertionResult:
        """Check that a matching request was sent after the last marked action.

        When ``status`` is given, the request must also have received that HTTP
        response status; otherwise the assertion waits for the response and
        fails if it never arrives with that status.

        The window starts at the **last action mark**, not at case start. A
        later action resets it; ``wait_for`` and ``assert_*`` calls do not. The
        wait uses ``page.wait_for_timeout`` for the same reason as
        :meth:`assert_no_request`: a sync Playwright page only dispatches
        network events while a Playwright call is running.
        """
        started = time.perf_counter()
        if self.network is None:
            message = "network capture is not configured"
            return self._result(
                "assert_request", False, message, started=started, error=message
            )
        if self._network_mark is None:
            message = (
                "no action has been marked yet; call an action before assert_request"
            )
            return self._result(
                "assert_request", False, message, started=started, error=message
            )
        method = method.strip().upper()
        if not method:
            message = "method must not be empty"
            return self._result(
                "assert_request", False, message, started=started, error=message
            )
        invalid = _validate_mode(mode, url_pattern)
        if invalid is not None:
            return self._result(
                "assert_request", False, invalid, started=started, error=invalid
            )
        if status is not None and not 100 <= status <= 599:
            message = "status must be an HTTP status code between 100 and 599"
            return self._result(
                "assert_request", False, message, started=started, error=message
            )
        if timeout_ms is None:
            window_ms = _REQUEST_WINDOW_MS
        elif timeout_ms < 0:
            raise ValueError("timeout_ms must not be negative")
        else:
            window_ms = timeout_ms
        window_ms = max(window_ms, _NETWORK_MIN_WINDOW_MS)
        deadline = time.perf_counter() + window_ms / 1000

        records: tuple[RequestRecord, ...] = ()
        candidates: list[RequestRecord] = []
        matching: list[RequestRecord] = []
        try:
            while True:
                records = self.network.since(self._network_mark)
                candidates = [
                    record
                    for record in records
                    if record.method == method
                    and _matches(record.url, url_pattern, mode)
                ]
                matching = [
                    record
                    for record in candidates
                    if status is None or record.status == status
                ]
                if matching or time.perf_counter() >= deadline:
                    break
                self.session.page.wait_for_timeout(_NETWORK_POLL_MS)
        except PlaywrightError as error:
            return self._result(
                "assert_request",
                False,
                self._clip(f"could not check requests for {method} {url_pattern!r}"),
                started=started,
                error=short_error(error),
            )

        elapsed_ms = round((time.perf_counter() - started) * 1000)
        if matching:
            first = matching[0]
            status_note = (
                f" and received HTTP {first.status}" if status is not None else ""
            )
            evidence = (
                f"{method} request matching {mode} {url_pattern!r} was sent in "
                f"the {elapsed_ms}ms window since the last action{status_note}: "
                f"{first.method} {first.url}"
            )
            for extra in matching[1:3]:
                suffix = f" HTTP {extra.status}" if status is not None else ""
                evidence += f"; also {extra.method} {extra.url}{suffix}"
            return self._result(
                "assert_request", True, evidence, started=started
            )

        if candidates:
            observed = ", ".join(
                "no response" if record.status is None else f"HTTP {record.status}"
                for record in candidates[:3]
            )
            evidence = (
                f"{method} request matching {mode} {url_pattern!r} was sent in "
                f"the {elapsed_ms}ms window since the last action, but no "
                f"response had status {status}; observed: {observed}"
            )
        else:
            evidence = (
                f"no {method} request matching {mode} {url_pattern!r} in the "
                f"{elapsed_ms}ms window since the last action; observed "
                f"{len(records)} request(s)"
            )
        return self._result(
            "assert_request", False, evidence, started=started
        )

    def assert_no_request(
        self,
        method: str,
        url_pattern: str,
        *,
        mode: MatchMode = "contains",
        timeout_ms: int | None = None,
    ) -> AssertionResult:
        """Check that no matching request was sent after the last marked action.

        The window starts at the **last action mark**, not at case start. A
        later action resets it; ``wait_for`` and ``assert_*`` calls do not.

        The wait uses ``page.wait_for_timeout`` instead of the shared polling
        helper: a sync Playwright page only dispatches network events while a
        Playwright call is running. ``timeout_ms`` (default 500 ms) is clamped
        to at least 250 ms, because a request can start just after an action
        returns. The budget only bounds how long the check waits; a match at
        any point in that window still fails the assertion.
        """
        started = time.perf_counter()
        if self.network is None:
            message = "network capture is not configured"
            return self._result(
                "assert_no_request", False, message, started=started, error=message
            )
        if self._network_mark is None:
            message = (
                "no action has been marked yet; "
                "call an action before assert_no_request"
            )
            return self._result(
                "assert_no_request", False, message, started=started, error=message
            )
        method = method.strip().upper()
        if not method:
            message = "method must not be empty"
            return self._result(
                "assert_no_request", False, message, started=started, error=message
            )
        invalid = _validate_mode(mode, url_pattern)
        if invalid is not None:
            return self._result(
                "assert_no_request", False, invalid, started=started, error=invalid
            )
        if timeout_ms is None:
            window_ms = _NO_REQUEST_WINDOW_MS
        elif timeout_ms < 0:
            raise ValueError("timeout_ms must not be negative")
        else:
            window_ms = timeout_ms
        window_ms = max(window_ms, _NETWORK_MIN_WINDOW_MS)
        deadline = time.perf_counter() + window_ms / 1000

        records: tuple[RequestRecord, ...] = ()
        matching: list[RequestRecord] = []
        try:
            while True:
                records = self.network.since(self._network_mark)
                matching = [
                    record
                    for record in records
                    if record.method == method
                    and _matches(record.url, url_pattern, mode)
                ]
                if matching or time.perf_counter() >= deadline:
                    break
                self.session.page.wait_for_timeout(_NETWORK_POLL_MS)
        except PlaywrightError as error:
            return self._result(
                "assert_no_request",
                False,
                self._clip(f"could not check requests for {method} {url_pattern!r}"),
                started=started,
                error=short_error(error),
            )

        elapsed_ms = round((time.perf_counter() - started) * 1000)
        if not matching:
            evidence = (
                f"no {method} request matching {mode} {url_pattern!r} in the "
                f"{elapsed_ms}ms window since the last action; observed "
                f"{len(records)} request(s)"
            )
        else:
            first = matching[0]
            evidence = (
                f"{method} request matching {mode} {url_pattern!r} was sent in "
                f"the {elapsed_ms}ms window since the last action: "
                f"{first.method} {first.url}"
            )
            for extra in matching[1:3]:
                evidence += f"; also {extra.method} {extra.url}"
        return self._result(
            "assert_no_request", not matching, evidence, started=started
        )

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


def _focus_description(focus: dict[str, Any]) -> str:
    """Describe the focused field for evidence, omitting an empty label."""
    name = focus.get("name") or ""
    label = focus.get("label") or ""
    description = f"focused field name={name!r}"
    if label:
        description += f" label={label!r}"
    return description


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
