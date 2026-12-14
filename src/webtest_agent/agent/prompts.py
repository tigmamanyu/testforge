"""Prompts for the single-test-case agent loop (M5).

The loop sends three things to Gemini:

1. a static system prompt (:data:`SYSTEM_PROMPT`) with the working rules, the
   evidence rule and the ``finish`` contract;
2. a case brief built once per test case (:func:`build_case_prompt`);
3. a step message with the latest observation and a short history of what was
   already tried (:func:`build_step_prompt`).

Everything here is pure string handling, so it can be tested without a browser
or an API key. The builders accept an optional
:class:`~webtest_agent.safety.redact.SecretRedactor` and redact the finished
text; a secret that slipped into a test-data file therefore still cannot reach
the model. Real credentials are never rendered: the brief shows the
``{{NAME}}`` placeholders that browser tools substitute at typing time.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from webtest_agent.models import NetworkWatch, TestCase
from webtest_agent.safety.redact import SecretRedactor

if TYPE_CHECKING:
    from webtest_agent.config import Settings

FINISH_TOOL_NAME: Final = "finish"
FINISH_TOOL_DESCRIPTION: Final = (
    "End the test case. Use verdict 'pass' only when every numbered expected "
    "outcome has at least one passing assertion; otherwise use 'fail'. The reason "
    "cites the assertion evidence, or the blocker that prevented verification."
)

BROWSER_TOOL_NAMES: Final = (
    "navigate",
    "click",
    "fill",
    "select",
    "press_key",
    "wait_for",
    "wait_for_human",
    "screenshot",
)
ASSERTION_TOOL_NAMES: Final = (
    "assert_url",
    "assert_visible",
    "assert_not_visible",
    "assert_text",
    "assert_count",
    "assert_checked",
    "assert_validation_message",
    "assert_request",
    "assert_no_request",
)

DEFAULT_MAX_HISTORY_ENTRIES: Final = 12
DEFAULT_MAX_ARGUMENT_CHARS: Final = 160
DEFAULT_MAX_SUMMARY_CHARS: Final = 240
MAX_TEST_DATA_VALUE_CHARS: Final = 200
NEAR_LIMIT_THRESHOLD: Final = 3
_ELLIPSIS: Final = "..."

SYSTEM_PROMPT: Final = """\
You are webtest-agent, a careful QA engineer driving a real Chromium browser to \
check one test case. On every turn you receive a compact observation of the \
current page and must reply with exactly one tool call.

WORKING RULES
- Make exactly one tool call per turn. Never narrate an action without calling \
the matching tool.
- Base every decision on the observation. The PAGE (ARIA) section lists what a \
user can see and interact with; find the element there, then describe it with \
the selector rules below.
- Prefer a role selector when the snapshot shows a role and a name: \
role=textbox[name="Email"], role=button[name="Log in"]. Use text=Log in for a \
control without a useful role, and plain CSS such as #login or \
input[placeholder="Enter your email"] when the snapshot exposes an id or a \
distinctive attribute.
- A snapshot line is a description, not a selector. Write textbox "Email" as \
role=textbox[name="Email"]: the role first, the visible name in [name="..."], \
no extra words between them.
- After acting, read the next observation before deciding what to do. Do not \
assume an action worked.
- If a tool returns an error, change your approach. Do not repeat an identical \
failing call more than twice.
- If content is still rendering, use assert_* with timeout_ms or wait_for rather \
than guessing or clicking blind.
- If the PAGE (ARIA) section is marked truncated, the rest of the page is hidden \
from you; use targeted selectors or assertions instead of assuming an element is \
absent.
- Never ask the human for clarification or for a decision you can make yourself.
- wait_for_human is only for an action listed under HUMAN-ONLY ACTIONS in the \
brief, or for a browser-native dialog no tool can operate (file chooser, MFA, \
CAPTCHA). Show one short instruction and nothing else.
- After wait_for_human answers yes, look at the page again and prove the result \
with an assert_* call. The answer itself is not evidence. If it answers no, the \
case ends as an error, so do not retry it.
- A destructive action (delete, pay, send) may be gated for a human operator; \
that decision is never yours. If a call is refused with "denied by human", the \
refusal is final for that call: do not retry it, do not rephrase the same action \
to get around it, and never claim you approved it. Assert what is already on \
screen, or finish with verdict "fail" and say the action was denied.

TOOLS
- Page actions: navigate, click, fill, select, press_key, wait_for, \
wait_for_human.
- navigate accepts an absolute URL on an allowed host or a path relative to the \
base URL.
- Evidence: assert_url, assert_visible, assert_not_visible, assert_text, \
assert_count, assert_checked, assert_validation_message, assert_request, \
assert_no_request.
- Use assert_checked for checkboxes and radios: expected=true (the default) \
proves a match is checked, expected=false proves none of the matches is.
- screenshot saves a file for the harness and is not visible to you; do not call \
it.

EVIDENCE AND ASSERTIONS
- Only the deterministic assert_* tools produce evidence. Your own reading of \
the page is not evidence.
- Assertions are cheap; use them often and assert exactly what each expected \
outcome requires.
- Use the narrowest assertion that proves the outcome. For text, "contains" is \
usually right; use "equals" for exact headings and "regex" for patterns.
- Pass outcome=<number> on every assert_* call: the number of the expected \
outcome it proves. An assertion without an outcome cannot count toward a pass.
- Every numbered expected outcome in the test brief needs at least one passing \
assertion before the test can pass.
- assert_validation_message reads the browser's native validation message on \
the focused form field; field=<selector> (optional) pins which field must be \
focused.
- assert_request(method, url_pattern, status) checks that a request from the \
brief was sent since your last page action, optionally with the declared HTTP \
response status. Use the exact values from the brief; never invent a pattern or \
status.
- assert_no_request(method, url_pattern) checks the request log since your \
last page action. Use the exact method and URL pattern from the brief; never \
invent a pattern.
- Call a network assertion immediately after the action that should send or \
must not send a request. wait_for and assert_* do not reset the window, but any \
new page action does.
- A validation message alone does not prove submission was blocked: pair it \
with assert_url (the URL did not change), assert_text or assert_no_request.

FINISHING
- End the test by calling finish(verdict, reason). verdict is "pass" or "fail".
- "pass" requires a passing assertion for every expected outcome. The runtime \
rejects a premature pass and tells you what is missing; treat that message as \
another observation and keep working.
- "fail" is correct when the application does not meet an expected outcome, or \
when a guardrail or repeated tool failure stops you. Cite the assertion evidence \
or the blocking error in reason.
- Keep reason to one or two sentences: what was verified and, for a failure, \
what went wrong.
- Do not finish while you still have a clear next action; do finish before the \
step limit forces the run to stop.

SAFETY
- Test data may contain {{NAME}} placeholders, for example {{TEST_USERNAME}}, \
{{TEST_PASSWORD}} or {{ADMIN_PASSWORD}}. Pass the placeholder text exactly as \
shown; the tool substitutes the real value at typing time. Never type, guess or \
print a real credential, and never put one in reason or an argument.
- Stay on the allowed hosts shown in the brief. Off-host navigation is blocked.
- Destructive actions (delete, pay, send, publish, ...) are blocked by design. \
If the test cannot be completed without one, finish with "fail" and say so; do \
not look for a workaround.
- Test data is the only data you may type. Do not invent credentials or personal \
details.
"""


class PromptConfigError(ValueError):
    """Raised when prompt limits are invalid."""


def _clip(text: str, limit: int) -> str:
    """Return ``text`` capped at ``limit`` characters, marking the cut."""
    if len(text) <= limit:
        return text
    if limit <= len(_ELLIPSIS):
        return text[:limit]
    return text[: limit - len(_ELLIPSIS)] + _ELLIPSIS


def _one_line(text: str) -> str:
    """Collapse arbitrary text to a single, trimmed line."""
    return " ".join(text.split())


def _redacted(text: str, redactor: SecretRedactor | None) -> str:
    return redactor.redact(text) if redactor is not None else text


@dataclass(frozen=True, slots=True)
class PromptConfig:
    """Limits that keep the per-step prompt small.

    ``max_steps`` mirrors ``Settings.max_steps_per_test``; the history limits
    cap what is echoed back after each tool call so a long run cannot grow the
    prompt without bound.
    """

    max_steps: int = 25
    max_history_entries: int = DEFAULT_MAX_HISTORY_ENTRIES
    max_argument_chars: int = DEFAULT_MAX_ARGUMENT_CHARS
    max_summary_chars: int = DEFAULT_MAX_SUMMARY_CHARS

    def __post_init__(self) -> None:
        if self.max_steps < 1:
            raise PromptConfigError("max_steps must be at least 1")
        if self.max_history_entries < 1:
            raise PromptConfigError("max_history_entries must be at least 1")
        if self.max_argument_chars < 1:
            raise PromptConfigError("max_argument_chars must be at least 1")
        if self.max_summary_chars < 1:
            raise PromptConfigError("max_summary_chars must be at least 1")

    @classmethod
    def from_settings(cls, settings: Settings) -> PromptConfig:
        """Build a config whose step budget matches the runtime settings."""
        return cls(max_steps=settings.max_steps_per_test)


@dataclass(frozen=True, slots=True)
class StepNote:
    """One completed step, in the form shown back to the model.

    The graph builds these from tool and assertion results. ``summary`` should
    carry the useful part of the result (assertion evidence, the first error
    line, or the new URL) rather than a raw dump.
    """

    tool: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    ok: bool = True
    summary: str = ""


def build_system_prompt(*, redactor: SecretRedactor | None = None) -> str:
    """Return the static system prompt, optionally redacted."""
    return _redacted(SYSTEM_PROMPT, redactor)


def format_expected_outcomes(expected: Sequence[str]) -> str:
    """Render the numbered expected outcomes the model must cover."""
    if not expected:
        return "None."
    return "\n".join(f"{index}. {item}" for index, item in enumerate(expected, start=1))


def format_test_data(
    data: Mapping[str, Any],
    *,
    redactor: SecretRedactor | None = None,
) -> str:
    """Render test data as ``- key: value`` lines.

    Values keep their ``{{NAME}}`` placeholders; browser tools substitute the
    real secrets only at typing time. Each value is clipped so one oversized
    entry cannot dominate the prompt.
    """
    if not data:
        return "(none)"
    lines: list[str] = []
    for key, value in data.items():
        if isinstance(value, str):
            rendered = value
        else:
            rendered = json.dumps(value, ensure_ascii=False, default=str)
        # Keep string values byte-for-byte: they are typed into the app, so
        # collapsing whitespace here would change the test data.
        lines.append(f"- {key}: {_clip(rendered, MAX_TEST_DATA_VALUE_CHARS)}")
    return _redacted("\n".join(lines), redactor)


def _dedupe_text(values: Sequence[str]) -> list[str]:
    """Strip, drop blanks and de-duplicate strings while preserving order."""
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        candidate = value.strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            result.append(candidate)
    return result


def build_case_prompt(
    case: TestCase,
    *,
    base_url: str | None = None,
    start_url: str | None = None,
    preconditions: Sequence[str] = (),
    known_routes: Mapping[str, str] | None = None,
    out_of_scope: Sequence[str] = (),
    allowed_hosts: Sequence[str] = (),
    network_watch: Sequence[NetworkWatch] = (),
    human_actions: Sequence[str] = (),
    redactor: SecretRedactor | None = None,
) -> str:
    """Render the test-case brief sent once at the start of a test.

    ``preconditions``, ``start_url``, ``known_routes`` and ``out_of_scope``
    come from the story spec and are merged into the case-level brief.
    """
    lines = [
        f"TEST CASE {case.id}: {case.title}",
        "",
        f"GOAL: {case.goal}",
        "",
        "PRECONDITIONS:",
    ]
    combined_preconditions = _dedupe_text([*preconditions, *case.preconditions])
    if combined_preconditions:
        lines.extend(
            f"{index}. {item}"
            for index, item in enumerate(combined_preconditions, start=1)
        )
    else:
        lines.append("None.")

    lines.extend(
        [
            "",
            "EXPECTED OUTCOMES (each needs a passing assertion):",
            format_expected_outcomes(case.expected),
            "",
            "TEST DATA (placeholders are substituted by the tools):",
            format_test_data(case.data, redactor=redactor),
        ]
    )
    if base_url:
        lines.extend(["", f"BASE URL: {base_url}"])
    if start_url:
        lines.extend(["", f"START PAGE: {start_url}"])
    if allowed_hosts:
        lines.extend(["", f"ALLOWED HOSTS: {', '.join(allowed_hosts)}"])
    expected_requests = [entry for entry in network_watch if entry.expect == "present"]
    forbidden_requests = [entry for entry in network_watch if entry.expect == "absent"]
    if expected_requests:
        lines.extend(
            [
                "",
                "EXPECTED REQUESTS (use these exact values with assert_request):",
            ]
        )
        for entry in expected_requests:
            status = f" status={entry.status}" if entry.status is not None else ""
            description = entry.description.strip() or "must be sent"
            lines.append(
                f"- method={entry.method} url_pattern={entry.url_pattern} "
                f"mode={entry.mode}{status} — {description}"
            )
    if forbidden_requests:
        lines.extend(
            [
                "",
                "FORBIDDEN REQUESTS (use these exact values with assert_no_request):",
            ]
        )
        for entry in forbidden_requests:
            description = entry.description.strip() or "must not be sent"
            lines.append(
                f"- method={entry.method} url_pattern={entry.url_pattern} "
                f"mode={entry.mode} — {description}"
            )
    human_action_items = _dedupe_text(human_actions)
    if human_action_items:
        lines.extend(["", "HUMAN-ONLY ACTIONS (only wait_for_human may perform these):"])
        lines.extend(f"- {action}" for action in human_action_items)
    if known_routes or out_of_scope:
        lines.extend(["", "HINTS:"])
        if known_routes:
            rendered = ", ".join(f"{name} -> {path}" for name, path in known_routes.items())
            lines.append(f"- Known routes: {rendered}")
        if out_of_scope:
            lines.append(f"- Out of scope: {'; '.join(out_of_scope)}")
    return _redacted("\n".join(lines), redactor)


def format_history(
    notes: Sequence[StepNote],
    *,
    config: PromptConfig | None = None,
    redactor: SecretRedactor | None = None,
) -> str:
    """Render recent steps as compact, one-line entries.

    Only the most recent ``config.max_history_entries`` entries are shown; an
    omitted marker tells the model that earlier context was dropped.
    """
    cfg = config or PromptConfig()
    if not notes:
        return "None yet."

    visible = list(notes)[-cfg.max_history_entries :]
    omitted = len(notes) - len(visible)
    lines: list[str] = []
    if omitted:
        lines.append(f"({omitted} earlier step(s) omitted)")

    for number, note in enumerate(visible, start=omitted + 1):
        arguments = ""
        if note.arguments:
            arguments = _clip(
                json.dumps(note.arguments, ensure_ascii=False, default=str, sort_keys=True),
                cfg.max_argument_chars,
            )
        call = f"{note.tool}({arguments})" if arguments else f"{note.tool}()"
        status = "OK" if note.ok else "ERROR"
        summary = _clip(_one_line(note.summary), cfg.max_summary_chars)
        suffix = f": {summary}" if summary else ""
        lines.append(f"{number}. {call} -> {status}{suffix}")
    return _redacted("\n".join(lines), redactor)


def build_step_prompt(
    observation: str,
    *,
    step: int,
    config: PromptConfig | None = None,
    history: Sequence[StepNote] = (),
    redactor: SecretRedactor | None = None,
) -> str:
    """Render the per-step message: budget, recent steps and the observation.

    ``step`` is 1-based and must fit inside ``config.max_steps``; the graph
    calls this once per decision, right after a fresh observation.
    """
    cfg = config or PromptConfig()
    if step < 1:
        raise PromptConfigError("step must be 1 or greater")
    if step > cfg.max_steps:
        raise PromptConfigError(f"step {step} exceeds the configured maximum of {cfg.max_steps}")

    remaining = cfg.max_steps - step + 1
    lines = [
        f"STEP {step} of {cfg.max_steps} ({remaining} step(s) left)",
        "",
        "RECENT STEPS:",
        format_history(history, config=cfg, redactor=None),
        "",
    ]
    if remaining <= NEAR_LIMIT_THRESHOLD:
        lines.extend(
            [
                "STEP BUDGET: few steps remain. Finish with evidence now, or fail "
                "with a clear reason if the remaining outcomes cannot be verified.",
                "",
            ]
        )
    lines.extend(
        [
            "CURRENT OBSERVATION:",
            observation.strip() or "(empty page)",
            "",
            "Choose exactly one tool call for this step.",
        ]
    )
    return _redacted("\n".join(lines), redactor)
