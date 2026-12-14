"""Deterministic guardrails for the browser agent (M4).

Safety is enforced in code, never in a prompt. The agent can ask to do
something; these checks decide whether the request reaches Playwright at all.

Three independent controls are provided:

* :class:`HostAllowlist` rejects navigation to any host that is not explicitly
  allowed. It runs both before a navigation and after it, so a redirect cannot
  sneak the agent onto an unlisted host.
* :class:`Guardrails` blocks destructive action patterns (delete / pay / send)
  unless the run was explicitly approved for that category.
* :class:`Guardrails` also enforces the per-test step cap and the run timeout.

All limits are fail-closed: an empty allowlist, a non-http URL or an invalid
port is treated as unsafe. Messages never echo action arguments, so a secret
value cannot leak through a guardrail error.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlsplit

from webtest_agent.safety.approval import ApprovalLedger, ApprovalRequest
from webtest_agent.safety.redact import SecretRedactor

if TYPE_CHECKING:
    from webtest_agent.config import Settings

DEFAULT_MAX_STEPS: Final = 25
DEFAULT_RUN_TIMEOUT_S: Final = 300.0


class GuardrailViolation(RuntimeError):
    """Base class for an action that was refused before it could run."""


class GuardrailConfigError(ValueError):
    """Raised when guardrails cannot be configured safely."""


class BlockedHostError(GuardrailViolation):
    """A navigation target is outside the host allowlist."""


class BlockedActionError(GuardrailViolation):
    """An action matches a destructive pattern and has not been approved."""


class ActionDeniedError(BlockedActionError):
    """A human explicitly denied a blocked action.

    The message is written for the model: the same call must not be retried,
    and the model should finish with a ``fail`` verdict that names the denial.
    """


class StepLimitExceededError(GuardrailViolation):
    """The per-test step cap has been reached."""


class TimeLimitExceededError(GuardrailViolation):
    """The per-test run timeout has expired."""


@dataclass(frozen=True, slots=True)
class HostEntry:
    """One normalised allowlist entry.

    ``port`` is optional: a bare host matches any port, which is convenient for
    local apps on ephemeral ports. ``*.example.com`` matches subdomains but not
    the apex domain.
    """

    host: str
    port: int | None = None
    wildcard: bool = False

    def display(self) -> str:
        prefix = "*." if self.wildcard else ""
        host = f"[{self.host}]" if ":" in self.host else self.host
        suffix = f":{self.port}" if self.port is not None else ""
        return f"{prefix}{host}{suffix}"


def _parse_host_entry(raw: str) -> HostEntry:
    """Parse ``host``, ``host:port``, ``*.host`` or a full http(s) URL."""
    candidate = raw.strip().lower()
    if not candidate:
        raise GuardrailConfigError("allowed host entries must not be blank")

    if "://" in candidate:
        parts = urlsplit(candidate)
        if parts.scheme not in {"http", "https"}:
            raise GuardrailConfigError(
                "allowed hosts must use the http or https scheme"
            )
        if parts.path not in {"", "/"} or parts.query or parts.fragment:
            raise GuardrailConfigError(
                "allowed hosts must not include a path, query or fragment"
            )
        if parts.username or parts.password:
            raise GuardrailConfigError("allowed hosts must not embed credentials")
        candidate = parts.netloc

    custom_port: int | None = None
    wildcard = candidate.startswith("*.")
    if wildcard:
        candidate = candidate[2:]

    try:
        parts = urlsplit(f"//{candidate}")
        if parts.username or parts.password:
            raise GuardrailConfigError("allowed hosts must not embed credentials")
        if parts.path not in {"", "/"} or parts.query or parts.fragment:
            raise GuardrailConfigError(
                "allowed hosts must be a host, optionally with a port"
            )
        host = (parts.hostname or "").rstrip(".").lower()
        if parts.port is not None:
            custom_port = parts.port
    except ValueError as error:
        raise GuardrailConfigError(f"invalid allowed host: {error}") from error

    if not host:
        raise GuardrailConfigError("invalid allowed host: missing host")
    if custom_port is not None and not (0 < custom_port < 65536):
        raise GuardrailConfigError("invalid allowed host: bad port")

    return HostEntry(host=host, port=custom_port, wildcard=wildcard)


class HostAllowlist:
    """A fail-closed set of hosts the browser may navigate to."""

    def __init__(self, hosts: Iterable[str]) -> None:
        entries: list[HostEntry] = []
        for raw in hosts:
            entry = _parse_host_entry(raw)
            if entry not in entries:
                entries.append(entry)
        if not entries:
            raise GuardrailConfigError(
                "At least one allowed host is required. Set ALLOWED_HOSTS (comma "
                "separated) or BASE_URL in .env."
            )
        self._entries: tuple[HostEntry, ...] = tuple(entries)

    @property
    def entries(self) -> tuple[HostEntry, ...]:
        return self._entries

    def describe(self) -> str:
        return ", ".join(entry.display() for entry in self._entries)

    def allows(self, url: str) -> bool:
        """Return whether ``url`` is an absolute http(s) URL on an allowed host."""
        try:
            parts = urlsplit(url.strip())
            if parts.scheme not in {"http", "https"}:
                return False
            if parts.username or parts.password:
                return False
            host = (parts.hostname or "").rstrip(".").lower()
            if not host:
                return False
            port = parts.port
        except ValueError:
            return False

        default_port = 443 if parts.scheme == "https" else 80
        effective_port = port if port is not None else default_port

        for entry in self._entries:
            if entry.port is not None and entry.port != effective_port:
                continue
            if entry.wildcard:
                if host.endswith("." + entry.host):
                    return True
            elif host == entry.host:
                return True
        return False

    def check(self, url: str) -> str:
        """Return ``url`` when allowed, otherwise raise :class:`BlockedHostError`."""
        if not self.allows(url):
            raise BlockedHostError(
                f"blocked navigation; allowed hosts: {self.describe()}"
            )
        return url


@dataclass(frozen=True, slots=True)
class BlockedActionPattern:
    """A named regex that marks a class of destructive actions."""

    label: str
    pattern: re.Pattern[str]

    def matches(self, text: str) -> bool:
        return self.pattern.search(text) is not None


DEFAULT_BLOCKED_ACTION_PATTERNS: Final[tuple[BlockedActionPattern, ...]] = (
    BlockedActionPattern(
        "delete",
        re.compile(r"\b(?:delete|destroy|deactivate|remove)\b", re.IGNORECASE),
    ),
    BlockedActionPattern(
        "pay",
        re.compile(
            r"\b(?:pay|payment|purchase|checkout|transfer|place\s+order)\b",
            re.IGNORECASE,
        ),
    ),
    BlockedActionPattern(
        "send",
        re.compile(r"\b(?:send|publish|invite)\b", re.IGNORECASE),
    ),
)

# Arguments that describe how long or where to wait, not what the action does.
_NON_ACTION_ARGUMENTS: Final = frozenset({"timeout_ms", "state"})

# Read-only tools can mention destructive words without performing an action,
# e.g. assert_visible("#delete-button"). They are never blocked by the action
# patterns; they still count as steps and are subject to the time limit.
_READ_ONLY_TOOLS: Final = frozenset(
    {"screenshot", "wait_for", "read_state", "wait_for_human"}
)


def _action_text(tool: str, arguments: Mapping[str, Any]) -> str:
    """Build the text guardrail patterns are matched against.

    A ``fill`` value is data, not an action: typing "delete" into a search box
    must not be mistaken for pressing a delete button. Its selector is still
    inspected.
    """
    parts: list[str] = [tool]
    for key, value in arguments.items():
        if key in _NON_ACTION_ARGUMENTS:
            continue
        if tool == "fill" and key == "value":
            continue
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, (list, tuple, set, frozenset)):
            parts.extend(str(item) for item in value if isinstance(item, str))
    return " ".join(parts)


def _describe_action(
    tool: str, arguments: Mapping[str, Any], *, value_limit: int = 60
) -> str:
    """Return a short, human-readable description of one action.

    Values are truncated and a ``fill`` value is omitted for the same reason the
    action text omits it: it is data, and it may be a secret placeholder.
    """
    parts: list[str] = []
    for key, value in arguments.items():
        if key in _NON_ACTION_ARGUMENTS:
            continue
        if tool == "fill" and key == "value":
            continue
        text = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, default=str)
        )
        if len(text) > value_limit:
            text = text[: value_limit - 1] + "…"
        parts.append(f"{key}={text!r}")
    return f"{tool} " + " ".join(parts) if parts else tool


class Guardrails:
    """Host, destructive-action and limit checks for one test case."""

    def __init__(
        self,
        allowed_hosts: HostAllowlist | Iterable[str],
        *,
        max_steps: int = DEFAULT_MAX_STEPS,
        run_timeout_s: float = DEFAULT_RUN_TIMEOUT_S,
        blocked_patterns: Sequence[BlockedActionPattern] | None = None,
        approvals: Iterable[str] = (),
        redactor: SecretRedactor | None = None,
        clock: Callable[[], float] = time.monotonic,
        ledger: ApprovalLedger | None = None,
    ) -> None:
        if max_steps < 1:
            raise GuardrailConfigError("max_steps must be greater than zero")
        if run_timeout_s <= 0:
            raise GuardrailConfigError("run_timeout_s must be greater than zero")

        self.hosts = (
            allowed_hosts
            if isinstance(allowed_hosts, HostAllowlist)
            else HostAllowlist(allowed_hosts)
        )
        self.max_steps = max_steps
        self.run_timeout_s = run_timeout_s
        self.blocked_patterns = tuple(
            DEFAULT_BLOCKED_ACTION_PATTERNS
            if blocked_patterns is None
            else blocked_patterns
        )
        self.approvals: set[str] = {
            approval.strip().lower() for approval in approvals if approval.strip()
        }
        self.redactor = redactor or SecretRedactor()
        # Optional human-in-the-loop channel. Without one, every blocked action
        # is refused exactly as it was before approvals existed.
        self.ledger = ledger
        self._clock = clock
        self._started_at: float | None = None
        self._steps = 0
        # Time spent waiting for a human is excluded from the run timeout.
        self._paused_s = 0.0

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        approvals: Iterable[str] = (),
        redactor: SecretRedactor | None = None,
    ) -> Guardrails:
        """Build guardrails from :class:`Settings`.

        When ``ALLOWED_HOSTS`` is empty, the host of ``BASE_URL`` is used. If
        neither is configured the guard fails closed.
        """
        hosts = list(settings.allowed_hosts)
        if not hosts:
            if settings.base_url is None:
                raise GuardrailConfigError(
                    "No allowed hosts configured. Set ALLOWED_HOSTS or BASE_URL in .env."
                )
            hosts.append(urlsplit(settings.base_url).netloc)

        return cls(
            hosts,
            max_steps=settings.max_steps_per_test,
            run_timeout_s=settings.run_timeout_s,
            approvals=approvals,
            redactor=redactor or SecretRedactor.from_settings(settings),
        )

    def start(self) -> Guardrails:
        """Start the run clock and reset the step counter."""
        self._started_at = self._clock()
        self._steps = 0
        return self

    def approve(self, label: str) -> None:
        """Approve a blocked-action category for the rest of this run."""
        cleaned = label.strip().lower()
        if cleaned:
            self.approvals.add(cleaned)

    def redact(self, text: str) -> str:
        """Mask secrets in ``text`` using this run's redactor."""
        return self.redactor.redact(text)

    def substitute(self, text: str) -> str:
        """Replace placeholders in ``text`` using this run's redactor."""
        return self.redactor.substitute(text)

    @property
    def steps_taken(self) -> int:
        return self._steps

    @property
    def remaining_steps(self) -> int:
        return max(self.max_steps - self._steps, 0)

    def elapsed_s(self) -> float:
        if self._started_at is None:
            return 0.0
        return max(0.0, self._clock() - self._started_at - self._paused_s)

    @contextmanager
    def pause_clock(self) -> Iterator[None]:
        """Exclude the enclosed wait from the run timeout.

        The approval prompt uses this: thinking time is not agent time, and a
        human who takes a minute must not silently burn the case budget. The
        step cap is unaffected.
        """
        started = self._clock()
        try:
            yield
        finally:
            self._paused_s += max(0.0, self._clock() - started)

    def check_time(self) -> None:
        """Raise when the run timeout has expired."""
        self._ensure_started()
        elapsed = self.elapsed_s()
        if elapsed > self.run_timeout_s:
            raise TimeLimitExceededError(
                f"run time limit exceeded: {elapsed:.1f}s elapsed, "
                f"limit is {self.run_timeout_s:.1f}s"
            )

    def begin_step(self) -> int:
        """Count one step and enforce the step cap. Returns the 1-based number."""
        self._ensure_started()
        self.check_time()
        if self._steps >= self.max_steps:
            raise StepLimitExceededError(
                f"step limit reached: {self._steps} of {self.max_steps} steps used"
            )
        self._steps += 1
        return self._steps

    def check_navigation(self, url: str) -> str:
        """Allow an absolute http(s) URL on an allowlisted host, or raise."""
        self._ensure_started()
        self.check_time()
        if not self.hosts.allows(url):
            safe_url = self.redactor.redact(url)
            raise BlockedHostError(
                f"blocked navigation to {safe_url!r}; "
                f"allowed hosts: {self.hosts.describe()}"
            )
        return url

    def check_action(self, tool: str, arguments: Mapping[str, Any]) -> None:
        """Refuse destructive action patterns unless their category is approved.

        This is the single choke point for the action gate: the agent loop and
        the browser tools both call it, and the tools call it a second time for
        one call. With an :class:`~webtest_agent.safety.approval.ApprovalLedger`
        a blocked pattern asks a human instead of failing outright; the one-shot
        memo on ``(step, label)`` keeps that to one prompt per call.
        """
        self._ensure_started()
        self.check_time()
        text = _action_text(tool, arguments)
        for blocked in self.blocked_patterns:
            if blocked.label in self.approvals:
                continue
            if not blocked.matches(text):
                continue
            ledger = self.ledger
            if ledger is None:
                raise BlockedActionError(
                    f"blocked {blocked.label!r} action in {tool!r}; "
                    "approve this category before it can run"
                )
            if ledger.approved(blocked.label):
                continue
            if ledger.take_once(self._steps, blocked.label):
                continue
            request = ApprovalRequest(
                case_id=ledger.case_id,
                step=self._steps,
                tool=tool,
                label=blocked.label,
                summary=self.redactor.redact(_describe_action(tool, arguments)),
                arguments=self.redactor.redact_data(dict(arguments)),
                matched_text=self.redactor.redact(text)[:200],
            )
            with self.pause_clock():
                record = ledger.decide(request)
            if record is None:
                # The category was approved while the request was built.
                continue
            if not record.granted:
                raise ActionDeniedError(
                    f"denied by human: the {blocked.label!r} action in {tool!r} "
                    "was not approved; this call will not run. Do not retry it. "
                    "Assert what is already on screen, or finish with verdict "
                    "'fail' and say the action was denied."
                )

    def check_tool_call(self, tool: str, arguments: Mapping[str, Any]) -> int:
        """Convenience guard for the agent loop: count, time, host and action.

        Returns the 1-based step number. The browser tools perform their own
        host/action checks too, so a forgotten call cannot bypass safety; those
        checks do not count steps. Read-only tools (observations, waits,
        screenshots and assertions) are exempt from action-pattern matching.
        """
        step = self.begin_step()
        if tool == "navigate":
            url = arguments.get("url")
            if isinstance(url, str) and url:
                self.check_navigation(url)
        if tool not in _READ_ONLY_TOOLS and not tool.startswith("assert_"):
            self.check_action(tool, arguments)
        return step

    def _ensure_started(self) -> None:
        if self._started_at is None:
            self.start()
