"""The LangGraph agent loop for a single test case (M5).

The graph is a deterministic harness around a non-deterministic model:

``observe -> decide -> guard -> act -> observe`` ... until ``finish`` or a
limit. Every page action and assertion is executed here, not by the model. A
``pass`` verdict is accepted only when :func:`~webtest_agent.agent.state.missing_outcomes`
returns an empty list, so the model cannot declare success without one passing,
numbered assertion per expected outcome.

The model is injected, which keeps the graph testable without an API key: a
test passes a scripted object with ``bind_tools`` and ``invoke`` that returns
``langchain_core`` messages. :func:`run_test_case` is the public entry point used
by the harness.

A transient provider failure (503/429/timeout) is retried a few times before the
step is reported as an infrastructure error.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Protocol

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from webtest_agent.agent.llm import build_chat_model
from webtest_agent.agent.prompts import (
    ASSERTION_TOOL_NAMES as PROMPT_ASSERTION_TOOL_NAMES,
)
from webtest_agent.agent.prompts import (
    BROWSER_TOOL_NAMES,
    FINISH_TOOL_DESCRIPTION,
    FINISH_TOOL_NAME,
    PromptConfig,
    StepNote,
    build_case_prompt,
    build_step_prompt,
    build_system_prompt,
)
from webtest_agent.agent.retry import is_transient_model_error
from webtest_agent.agent.state import (
    AgentResult,
    AgentState,
    Evidence,
    ToolCall,
    action_signature,
    missing_outcomes,
)
from webtest_agent.browser.assertions import AssertionResult, Assertions
from webtest_agent.browser.network import NetworkCapture
from webtest_agent.browser.observe import PageObserver
from webtest_agent.browser.session import BrowserSession, BrowserSessionError, short_error
from webtest_agent.browser.tools import BrowserTools, ToolResult
from webtest_agent.config import ConfigError, Settings
from webtest_agent.models import NetworkWatch, StepResult, Story, TestCase, TestStatus
from webtest_agent.safety.approval import RunAbortedError
from webtest_agent.safety.guardrails import (
    ActionDeniedError,
    Guardrails,
    GuardrailViolation,
    StepLimitExceededError,
    TimeLimitExceededError,
)
from webtest_agent.safety.human import HumanActionPrompt
from webtest_agent.safety.redact import SecretRedactor
from webtest_agent.telemetry.otel import (
    DEFAULT_PROVIDER,
    CaseTelemetry,
    text_message,
)

StepListener = Callable[[StepResult], None]

# Tools the graph can dispatch. The schema list below is what the model sees.
# Screenshots are the harness's job (M6), so the model cannot ask the graph to
# write an arbitrary path from a tool call.
ACTION_TOOL_NAMES: Final[frozenset[str]] = frozenset(
    name for name in BROWSER_TOOL_NAMES if name != "screenshot"
)
ASSERTION_TOOL_NAMES: Final[frozenset[str]] = frozenset(PROMPT_ASSERTION_TOOL_NAMES)
KNOWN_TOOL_NAMES: Final[frozenset[str]] = (
    ACTION_TOOL_NAMES | ASSERTION_TOOL_NAMES | {FINISH_TOOL_NAME}
)

# Page actions that can send a network request. The graph marks the request log
# immediately before one of these runs so the network assertions only cover that
# action and later. `wait_for` is deliberately absent: it is not an action and
# must not reset the window. `wait_for_human` is listed because the human may
# trigger a request, so the window starts before the human acts.
_NETWORK_ACTION_TOOLS: Final[frozenset[str]] = frozenset(
    {"navigate", "click", "fill", "select", "press_key", "wait_for_human"}
)

_WAIT_STATES: Final[frozenset[str]] = frozenset({"attached", "detached", "hidden", "visible"})
_MATCH_MODES: Final[frozenset[str]] = frozenset({"contains", "equals", "regex"})
_OUTCOME_DESCRIPTION: Final = (
    "1-based number of the expected outcome this assertion proves. A pass needs "
    "at least one passing assertion tagged with each expected outcome number."
)

# Page actions that are not idempotent. They match the `idempotentHint: false`
# hints in agent_meta/tools.json; `fill` and `select` set the value twice to the
# same state, so they are idempotent. Used to remember which calls a human
# explicitly denied so an identical retry is not re-prompted.
NON_IDEMPOTENT_TOOL_NAMES: Final[frozenset[str]] = frozenset(
    {"navigate", "click", "press_key", "wait_for_human"}
)

# A transient provider failure (503/429/timeout) is retried inside the step so
# an infrastructure blip does not throw away a whole case attempt. The harness
# still owns the final infra retry with a fresh browser context.
DEFAULT_MODEL_RETRIES: Final = 2
DEFAULT_MODEL_RETRY_BACKOFF_S: Final = 1.5
MAX_MODEL_RETRY_BACKOFF_S: Final = 10.0


class AgentConfigError(ConfigError):
    """Raised when the graph cannot be wired from the supplied dependencies."""


class ToolArgumentError(ValueError):
    """Raised when the model supplies invalid arguments for a known tool."""


class ToolCallingModel(Protocol):
    """The small slice of a LangChain chat model the graph needs."""

    def bind_tools(
        self, tools: Sequence[Mapping[str, Any]], **kwargs: Any
    ) -> ToolCallingModel: ...

    def invoke(self, input: Any, **kwargs: Any) -> Any: ...


def tool_schemas() -> list[dict[str, Any]]:
    """Return the JSON schemas bound to the model for function calling."""
    outcome = {
        "type": "integer",
        "minimum": 1,
        "description": _OUTCOME_DESCRIPTION,
    }
    timeout = {
        "type": "integer",
        "minimum": 0,
        "description": "Optional poll budget in milliseconds for asynchronous content.",
    }
    match_mode = {
        "type": "string",
        "enum": ["contains", "equals", "regex"],
        "description": "How to compare text or the URL. Defaults to 'contains'.",
    }
    return [
        {
            "name": "navigate",
            "description": (
                "Open an absolute URL on an allowed host, or a path relative to "
                "the base URL."
            ),
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
        {
            "name": "click",
            "description": (
                "Click the first element matching a selector. Prefer a role "
                'selector such as role=button[name="Log in"] or text=Log in.'
            ),
            "parameters": {
                "type": "object",
                "properties": {"selector": {"type": "string"}},
                "required": ["selector"],
            },
        },
        {
            "name": "fill",
            "description": (
                "Replace the value of an input or textarea. The selector is a "
                'role selector such as role=textbox[name="Email"] or CSS. Pass '
                "{{TEST_USERNAME}} or {{TEST_PASSWORD}} for credentials; the tool "
                "substitutes the real value."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "value": {"type": "string"},
                },
                "required": ["selector", "value"],
            },
        },
        {
            "name": "select",
            "description": "Select an option value in a <select> element.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "value": {"type": "string"},
                },
                "required": ["selector", "value"],
            },
        },
        {
            "name": "press_key",
            "description": (
                "Press a keyboard key, on an element when a selector is given."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "selector": {"type": "string"},
                },
                "required": ["key"],
            },
        },
        {
            "name": "wait_for",
            "description": "Wait until a selector reaches a Playwright state.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "state": {
                        "type": "string",
                        "enum": sorted(_WAIT_STATES),
                    },
                    "timeout_ms": timeout,
                },
                "required": ["selector"],
            },
        },
        {
            "name": "wait_for_human",
            "description": (
                "Ask the human to perform one browser action no tool can do, such as a "
                "native file chooser, MFA or a CAPTCHA. Show a single short "
                "instruction. After a yes, re-observe the page and assert the result."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "instruction": {"type": "string"},
                    "verify_selector": {"type": "string"},
                    "verify_timeout_ms": {"type": "integer", "minimum": 0},
                },
                "required": ["instruction"],
            },
        },
        {
            "name": "assert_url",
            "description": "Assert the current URL contains, equals or matches a pattern.",
            "parameters": {
                "type": "object",
                "properties": {
                    "expected": {"type": "string"},
                    "mode": match_mode,
                    "timeout_ms": timeout,
                    "outcome": outcome,
                },
                "required": ["expected", "outcome"],
            },
        },
        {
            "name": "assert_visible",
            "description": "Assert that at least one element matching the selector is visible.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "timeout_ms": timeout,
                    "outcome": outcome,
                },
                "required": ["selector", "outcome"],
            },
        },
        {
            "name": "assert_not_visible",
            "description": "Assert that no element matching the selector is visible.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "timeout_ms": timeout,
                    "outcome": outcome,
                },
                "required": ["selector", "outcome"],
            },
        },
        {
            "name": "assert_text",
            "description": "Assert the rendered text of the first matching element.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "expected": {"type": "string"},
                    "mode": match_mode,
                    "timeout_ms": timeout,
                    "outcome": outcome,
                },
                "required": ["selector", "expected", "outcome"],
            },
        },
        {
            "name": "assert_count",
            "description": "Assert that exactly N elements match the selector.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "expected": {"type": "integer", "minimum": 0},
                    "timeout_ms": timeout,
                    "outcome": outcome,
                },
                "required": ["selector", "expected", "outcome"],
            },
        },
        {
            "name": "assert_checked",
            "description": (
                "Assert the checked state of checkbox or radio elements matching "
                "the selector. Pass expected=false to assert that none match."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "expected": {
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "True (default) asserts at least one match is checked; "
                            "false asserts none is."
                        ),
                    },
                    "timeout_ms": timeout,
                    "outcome": outcome,
                },
                "required": ["selector", "outcome"],
            },
        },
        {
            "name": "assert_validation_message",
            "description": (
                "Assert the browser's native validation message on the focused form "
                "field. field=<selector> optionally pins which field must be focused."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "expected": {"type": "string"},
                    "field": {"type": "string"},
                    "mode": match_mode,
                    "timeout_ms": timeout,
                    "outcome": outcome,
                },
                "required": ["expected", "outcome"],
            },
        },
        {
            "name": "assert_request",
            "description": (
                "Assert that a request with the given method, URL pattern and "
                "optional HTTP status was observed since your last page action. "
                "Call it immediately after the action that should send a request."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "method": {"type": "string"},
                    "url_pattern": {"type": "string"},
                    "mode": match_mode,
                    "status": {
                        "type": "integer",
                        "minimum": 100,
                        "maximum": 599,
                        "description": (
                            "Expected HTTP response status; omit when the brief "
                            "does not declare one."
                        ),
                    },
                    "timeout_ms": timeout,
                    "outcome": outcome,
                },
                "required": ["method", "url_pattern", "outcome"],
            },
        },
        {
            "name": "assert_no_request",
            "description": (
                "Assert that no request with the given method and URL pattern was "
                "observed since your last page action. Call it immediately after the "
                "action that should not send a request."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "method": {"type": "string"},
                    "url_pattern": {"type": "string"},
                    "mode": match_mode,
                    "timeout_ms": timeout,
                    "outcome": outcome,
                },
                "required": ["method", "url_pattern", "outcome"],
            },
        },
        {
            "name": FINISH_TOOL_NAME,
            "description": FINISH_TOOL_DESCRIPTION,
            "parameters": {
                "type": "object",
                "properties": {
                    "verdict": {"type": "string", "enum": ["pass", "fail"]},
                    "reason": {"type": "string"},
                },
                "required": ["verdict", "reason"],
            },
        },
    ]


def parse_tool_call(response: Any) -> ToolCall | str:
    """Extract exactly one tool call from a model response.

    Returns a :class:`ToolCall` on success, or a short instruction for the
    model explaining the protocol error. The caller feeds that instruction back
    as a failed history entry instead of crashing the run.
    """
    if isinstance(response, str):
        return _plain_text_protocol_error(response)

    calls = getattr(response, "tool_calls", None)
    if not calls:
        content = getattr(response, "content", "")
        return _plain_text_protocol_error(content)

    if not isinstance(calls, Sequence) or isinstance(calls, (str, bytes, bytearray)):
        return "reply with exactly one tool call, using the provided tools."
    if len(calls) != 1:
        return f"expected exactly one tool call, got {len(calls)}; choose one tool now."

    raw = calls[0]
    if not isinstance(raw, Mapping):
        return "the tool call must be an object with a name and arguments."
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        return "the tool call is missing a tool name."
    arguments = raw.get("args", {})
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, Mapping):
        return f"arguments for {name!r} must be an object."
    call_id = raw.get("id")
    return ToolCall(
        name=name.strip(),
        arguments=dict(arguments),
        call_id=call_id if isinstance(call_id, str) else None,
    )


def _plain_text_protocol_error(content: Any) -> str:
    text = " ".join(str(content).split())[:200]
    suffix = f" (received: {text!r})" if text else ""
    return f"reply with exactly one tool call, not plain text{suffix}."


def _model_name(model: Any) -> str | None:
    for attribute in ("model", "model_name"):
        value = getattr(model, attribute, None)
        if isinstance(value, str) and value:
            return value
    return None


def _content_text(content: Any) -> str:
    """Render LangChain message content (string or content blocks) as text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, Sequence) and not isinstance(
        content, (str, bytes, bytearray)
    ):
        chunks: list[str] = []
        for part in content:
            if isinstance(part, Mapping):
                text = part.get("text") or part.get("content")
                if text:
                    chunks.append(str(text))
            elif part:
                chunks.append(str(part))
        return " ".join(chunks)
    return str(content)


def _chat_input(messages: Sequence[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in messages:
        role = "system" if isinstance(message, SystemMessage) else "user"
        out.append(text_message(role, _content_text(getattr(message, "content", ""))))
    return out


def _chat_output(response: Any, call_id: str | None) -> list[dict[str, Any]] | None:
    text = _content_text(getattr(response, "content", ""))
    calls = getattr(response, "tool_calls", None) or []
    if not calls:
        return [text_message("assistant", text)] if text else None

    parts: list[dict[str, Any]] = []
    if text:
        parts.append({"type": "text", "content": text})
    for index, call in enumerate(calls):
        if not isinstance(call, Mapping):
            continue
        resolved = call.get("id") or call_id or f"call-{index}"
        arguments = call.get("args") or {}
        parts.append(
            {
                "type": "tool_call",
                "id": str(resolved),
                "name": str(call.get("name") or ""),
                "arguments": dict(arguments) if isinstance(arguments, Mapping) else {},
            }
        )
    return [{"role": "assistant", "parts": parts}]


def _first_int(metadata: Mapping[str, Any], keys: Sequence[str]) -> int | None:
    for key in keys:
        value = metadata.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and value >= 0:
            return value
        if isinstance(value, float) and value.is_integer() and value >= 0:
            return int(value)
    return None


def _response_usage(response: Any) -> tuple[int | None, int | None]:
    """Read token usage from the common LangChain provider shapes."""
    metadata = getattr(response, "usage_metadata", None)
    if not isinstance(metadata, Mapping):
        response_metadata = getattr(response, "response_metadata", None)
        metadata = None
        if isinstance(response_metadata, Mapping):
            candidate = (
                response_metadata.get("usage_metadata")
                or response_metadata.get("token_usage")
                or response_metadata
            )
            if isinstance(candidate, Mapping):
                metadata = candidate
    if not isinstance(metadata, Mapping):
        return None, None
    return (
        _first_int(metadata, ("input_tokens", "prompt_tokens", "prompt_token_count")),
        _first_int(
            metadata,
            ("output_tokens", "completion_tokens", "candidates_token_count"),
        ),
    )


def _response_model(response: Any) -> str | None:
    metadata = getattr(response, "response_metadata", None)
    if isinstance(metadata, Mapping):
        for key in ("model_name", "model"):
            value = metadata.get(key)
            if isinstance(value, str) and value:
                return value
    return _model_name(response)


@dataclass(slots=True)
class _Runtime:
    """Everything a node needs, resolved once per test case."""

    session: BrowserSession
    tools: BrowserTools
    assertions: Assertions
    observer: PageObserver
    guardrails: Guardrails
    redactor: SecretRedactor
    model: ToolCallingModel
    config: PromptConfig
    expected: list[str]
    case_prompt: str
    on_step: StepListener | None
    network_watch: tuple[NetworkWatch, ...] = ()
    telemetry: CaseTelemetry | None = None
    model_name: str | None = None
    provider_name: str = DEFAULT_PROVIDER
    max_model_retries: int = DEFAULT_MODEL_RETRIES
    model_retry_backoff_s: float = DEFAULT_MODEL_RETRY_BACKOFF_S
    bound_model: Any = field(init=False)

    def __post_init__(self) -> None:
        # Force a function call so the model cannot stop the loop with a plain
        # text reply; the prompt still chooses which tool to call.
        self.bound_model = self.model.bind_tools(tool_schemas(), tool_choice="any")


@dataclass(slots=True)
class _ToolOutcome:
    """The graph-internal result of executing one tool call."""

    ok: bool
    summary: str
    url: str | None = None
    error: str | None = None
    duration_ms: int = 0
    evidence: Evidence | None = None
    denied: bool = False
    human_declined: bool = False


@dataclass(slots=True)
class _ModelReply:
    """One successful model call plus the timestamps of the attempt that made it."""

    response: Any
    started_ns: int
    ended_ns: int


def build_agent_graph(runtime: _Runtime) -> CompiledStateGraph:
    """Compile the observe/decide/guard/act loop for one bound runtime."""

    def finish_error(reason: str) -> dict[str, Any]:
        safe = runtime.redactor.redact(reason)
        return {
            "done": True,
            "status": TestStatus.ERROR,
            "reason": safe,
            "error": safe,
            "pending": None,
        }

    def emit(step: StepResult) -> None:
        if runtime.on_step is None:
            return
        try:
            runtime.on_step(step)
        except Exception:  # a console listener must not break a test
            pass

    def safe_arguments(arguments: Mapping[str, Any]) -> dict[str, Any]:
        return runtime.redactor.redact_data(dict(arguments))

    def invoke_model(messages: Sequence[Any]) -> _ModelReply | dict[str, Any]:
        """Invoke the model, retrying transient provider failures.

        Returns the reply with the timestamps of the successful attempt, or a
        finish-state dict when the provider keeps failing. Each attempt is
        recorded as its own ``chat`` span, so a retried 503 stays visible in the
        trace. Retries never consume a step or advance the turn: the same step
        is simply asked again after a short backoff.
        """
        attempt = 0
        while True:
            started_ns = time.time_ns()
            try:
                response = runtime.bound_model.invoke(messages)
            except Exception as error:  # provider outage is an infrastructure error
                ended_ns = time.time_ns()
                if runtime.telemetry is not None:
                    runtime.telemetry.record_chat(
                        input_messages=_chat_input(messages),
                        request_model=runtime.model_name,
                        provider_name=runtime.provider_name,
                        duration_ms=max(0, round((ended_ns - started_ns) / 1_000_000)),
                        started_ns=started_ns,
                        ended_ns=ended_ns,
                        error=short_error(error),
                    )
                if attempt >= runtime.max_model_retries or not is_transient_model_error(error):
                    return finish_error(f"the model call failed: {short_error(error)}")
                try:
                    runtime.guardrails.check_time()
                except TimeLimitExceededError as limit_error:
                    return finish_error(str(limit_error))
                delay = min(
                    runtime.model_retry_backoff_s * (2**attempt),
                    MAX_MODEL_RETRY_BACKOFF_S,
                )
                time.sleep(max(delay, 0.0))
                attempt += 1
                continue
            return _ModelReply(
                response=response,
                started_ns=started_ns,
                ended_ns=time.time_ns(),
            )

    def observe(state: AgentState) -> dict[str, Any]:
        if state.get("done"):
            return {}
        try:
            observation = runtime.observer.observe()
        except Exception as error:  # a crashed page is an error, not a failed app
            return finish_error(f"could not observe the page: {short_error(error)}")
        return {"observation_text": observation.to_text()}

    def decide(state: AgentState) -> dict[str, Any]:
        turn = state.get("turn", 0) + 1
        if turn > runtime.config.max_steps:
            return finish_error(
                f"step limit reached: {runtime.config.max_steps} step(s) used before a verdict"
            )

        step_prompt = build_step_prompt(
            state.get("observation_text", ""),
            step=turn,
            config=runtime.config,
            history=state.get("history", []),
            redactor=runtime.redactor,
        )
        messages = [
            SystemMessage(content=build_system_prompt(redactor=runtime.redactor)),
            HumanMessage(content=f"{runtime.case_prompt}\n\n{step_prompt}"),
        ]
        reply = invoke_model(messages)
        if isinstance(reply, dict):
            return {**reply, "turn": turn}
        response = reply.response
        parsed = parse_tool_call(response)
        if isinstance(parsed, ToolCall) and parsed.call_id is None:
            parsed = ToolCall(
                name=parsed.name,
                arguments=parsed.arguments,
                call_id=f"call-{turn}",
            )
        if runtime.telemetry is not None:
            input_tokens, output_tokens = _response_usage(response)
            call_id = parsed.call_id if isinstance(parsed, ToolCall) else None
            runtime.telemetry.record_chat(
                input_messages=_chat_input(messages),
                output_messages=_chat_output(response, call_id),
                request_model=runtime.model_name,
                response_model=_response_model(response) or runtime.model_name,
                provider_name=runtime.provider_name,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                duration_ms=max(0, round((reply.ended_ns - reply.started_ns) / 1_000_000)),
                started_ns=reply.started_ns,
                ended_ns=reply.ended_ns,
            )

        if isinstance(parsed, str):
            note = StepNote(tool="model", ok=False, summary=parsed)
            return {"turn": turn, "pending": None, "history": [note]}
        return {"turn": turn, "pending": parsed}

    def guard(state: AgentState) -> dict[str, Any]:
        call = state.get("pending")
        if call is None:
            return {"pending": None}

        if call.name == FINISH_TOOL_NAME:
            return handle_finish(state, call)

        if call.name not in KNOWN_TOOL_NAMES:
            note = StepNote(
                tool=call.name,
                arguments=safe_arguments(call.arguments),
                ok=False,
                summary=(
                    f"unknown tool {call.name!r}; use one of "
                    f"{', '.join(sorted(KNOWN_TOOL_NAMES))}"
                ),
            )
            return {"pending": None, "history": [note]}

        arguments = dict(call.arguments)
        if call.name == "navigate":
            url = arguments.get("url")
            if not isinstance(url, str) or not url.strip():
                return reject_call(
                    state, call, "'navigate' needs a non-empty string 'url'."
                )
            try:
                arguments["url"] = runtime.session.resolve_url(url)
            except BrowserSessionError as error:
                return reject_call(state, call, short_error(error))
            call = ToolCall(name=call.name, arguments=arguments, call_id=call.call_id)

        if call.name in NON_IDEMPOTENT_TOOL_NAMES:
            signature = action_signature(call)
            if signature in state.get("blocked_actions", []):
                return reject_call(
                    state,
                    call,
                    (
                        "refused: this call was already denied by the human in this "
                        "test case; it will not be prompted again. Do not retry it. "
                        "Assert what is already on screen, or finish with verdict "
                        "'fail' and say the action was denied."
                    ),
                )

        try:
            runtime.guardrails.check_tool_call(call.name, arguments)
        except (StepLimitExceededError, TimeLimitExceededError) as error:
            return finish_error(str(error))
        except ActionDeniedError as error:
            return reject_call(state, call, str(error), blocked=True)
        except GuardrailViolation as error:
            return reject_call(state, call, str(error))

        return {"pending": call}

    def reject_call(
        state: AgentState, call: ToolCall, summary: str, *, blocked: bool = False
    ) -> dict[str, Any]:
        safe_summary = runtime.redactor.redact(summary)
        arguments = safe_arguments(call.arguments)
        step = StepResult(
            index=len(state.get("steps", [])),
            tool=call.name,
            arguments=arguments,
            ok=False,
            error=safe_summary,
            rationale=safe_summary,
        )
        note = StepNote(
            tool=call.name,
            arguments=arguments,
            ok=False,
            summary=safe_summary,
        )
        emit(step)
        update: dict[str, Any] = {
            "pending": None,
            "steps": [step],
            "history": [note],
        }
        if blocked:
            # A human denial is final for this call: remember the signature so a
            # retry is refused before it can prompt again.
            update["blocked_actions"] = [action_signature(call)]
        return update

    def handle_finish(state: AgentState, call: ToolCall) -> dict[str, Any]:
        arguments = dict(call.arguments)
        raw_verdict = arguments.get("verdict")
        verdict = raw_verdict.strip().lower() if isinstance(raw_verdict, str) else ""
        raw_reason = arguments.get("reason")
        reason = raw_reason.strip() if isinstance(raw_reason, str) else ""

        if verdict not in {"pass", "fail"}:
            return reject_finish(
                state, call, "finish needs 'verdict' set to 'pass' or 'fail'."
            )
        if not reason:
            return reject_finish(
                state, call, "finish needs a non-empty 'reason' citing the evidence."
            )
        if verdict == "pass":
            missing = missing_outcomes(len(runtime.expected), state.get("evidence", []))
            if missing:
                listed = ", ".join(str(index) for index in missing)
                return reject_finish(
                    state,
                    call,
                    (
                        f"pass rejected: no passing assertion for expected outcome(s) "
                        f"{listed}. Call an assert_* tool with outcome=<number> for "
                        "each one, then finish again."
                    ),
                )

        try:
            runtime.guardrails.check_time()
        except TimeLimitExceededError as error:
            return finish_error(str(error))

        status = TestStatus.PASS if verdict == "pass" else TestStatus.FAIL
        safe_reason = runtime.redactor.redact(reason)
        step = StepResult(
            index=len(state.get("steps", [])),
            tool=FINISH_TOOL_NAME,
            arguments=safe_arguments(arguments),
            ok=True,
            rationale=safe_reason,
        )
        note = StepNote(
            tool=FINISH_TOOL_NAME,
            arguments=safe_arguments(arguments),
            ok=True,
            summary=safe_reason,
        )
        emit(step)
        return {
            "pending": None,
            "done": True,
            "status": status,
            "reason": safe_reason,
            "steps": [step],
            "history": [note],
        }

    def reject_finish(
        state: AgentState, call: ToolCall, summary: str
    ) -> dict[str, Any]:
        safe_summary = runtime.redactor.redact(summary)
        step = StepResult(
            index=len(state.get("steps", [])),
            tool=FINISH_TOOL_NAME,
            arguments=safe_arguments(call.arguments),
            ok=False,
            error=safe_summary,
            rationale=safe_summary,
        )
        note = StepNote(
            tool=FINISH_TOOL_NAME,
            arguments=safe_arguments(call.arguments),
            ok=False,
            summary=safe_summary,
        )
        emit(step)
        return {
            "pending": None,
            "finish_rejections": state.get("finish_rejections", 0) + 1,
            "steps": [step],
            "history": [note],
        }

    def act(state: AgentState) -> dict[str, Any]:
        call = state.get("pending")
        if call is None:
            return {}
        tool_started_ns = time.time_ns()
        try:
            outcome = _dispatch(call, runtime)
        except RunAbortedError:
            # An abort must escape the loop; the harness stops the run.
            raise
        except ToolArgumentError as error:
            message = runtime.redactor.redact(f"invalid arguments: {error}")
            outcome = _ToolOutcome(
                ok=False,
                summary=message,
                error=message,
                url=runtime.session.current_url,
            )
        except Exception as error:  # one broken tool must not kill the run
            message = runtime.redactor.redact(f"tool crashed: {short_error(error)}")
            outcome = _ToolOutcome(
                ok=False,
                summary=message,
                error=message,
                url=runtime.session.current_url,
            )
        tool_ended_ns = time.time_ns()

        arguments = safe_arguments(call.arguments)
        if runtime.telemetry is not None:
            runtime.telemetry.record_tool(
                name=call.name,
                arguments=arguments,
                result=outcome.summary,
                ok=outcome.ok,
                reason=outcome.summary,
                call_id=call.call_id,
                url=outcome.url,
                error=outcome.error,
                duration_ms=outcome.duration_ms
                or max(0, round((tool_ended_ns - tool_started_ns) / 1_000_000)),
                started_ns=tool_started_ns,
                ended_ns=tool_ended_ns,
            )
        step = StepResult(
            index=len(state.get("steps", [])),
            tool=call.name,
            arguments=arguments,
            ok=outcome.ok,
            error=outcome.error,
            url=outcome.url,
            duration_ms=outcome.duration_ms,
            rationale=outcome.summary,
        )
        note = StepNote(
            tool=call.name,
            arguments=arguments,
            ok=outcome.ok,
            summary=outcome.summary,
        )
        update: dict[str, Any] = {
            "pending": None,
            "steps": [step],
            "history": [note],
        }
        if call.name in NON_IDEMPOTENT_TOOL_NAMES and outcome.denied:
            # The tool path can meet the gate when the graph path did not match
            # (an opaque selector whose visible label is destructive). The human
            # still said no, so refuse an identical retry before it can prompt.
            update["blocked_actions"] = [action_signature(call)]
        if outcome.evidence is not None:
            update["evidence"] = [outcome.evidence]
        if outcome.human_declined:
            reason = outcome.error or "human reported the action was not done"
            update.update(
                {
                    "done": True,
                    "status": TestStatus.ERROR,
                    "reason": runtime.redactor.redact(reason),
                }
            )
        emit(step)
        return update

    def after_observe(state: AgentState) -> str:
        return END if state.get("done") else "decide"

    def after_decide(state: AgentState) -> str:
        if state.get("done"):
            return END
        return "guard" if state.get("pending") is not None else "decide"

    def after_guard(state: AgentState) -> str:
        if state.get("done"):
            return END
        return "act" if state.get("pending") is not None else "decide"

    graph = StateGraph(AgentState)
    graph.add_node("observe", observe)
    graph.add_node("decide", decide)
    graph.add_node("guard", guard)
    graph.add_node("act", act)

    graph.add_edge(START, "observe")
    graph.add_conditional_edges(
        "observe", after_observe, {"decide": "decide", END: END}
    )
    graph.add_conditional_edges(
        "decide", after_decide, {"guard": "guard", "decide": "decide", END: END}
    )
    graph.add_conditional_edges(
        "guard", after_guard, {"act": "act", "decide": "decide", END: END}
    )
    graph.add_edge("act", "observe")
    return graph.compile()


def run_test_case(
    case: TestCase,
    *,
    session: BrowserSession,
    story: Story | None = None,
    model: ToolCallingModel | None = None,
    settings: Settings | None = None,
    tools: BrowserTools | None = None,
    assertions: Assertions | None = None,
    network: NetworkCapture | None = None,
    observer: PageObserver | None = None,
    guardrails: Guardrails | None = None,
    prompt_config: PromptConfig | None = None,
    redactor: SecretRedactor | None = None,
    human_prompt: HumanActionPrompt | None = None,
    on_step: StepListener | None = None,
    telemetry: CaseTelemetry | None = None,
    max_model_retries: int = DEFAULT_MODEL_RETRIES,
    model_retry_backoff_s: float = DEFAULT_MODEL_RETRY_BACKOFF_S,
) -> AgentResult:
    """Run one approved test case through the agent graph.

    ``session`` must already be started. When ``guardrails`` is omitted it is
    built from ``settings`` so safety is fail-closed; when ``tools`` or
    ``assertions`` are omitted they are wired with the same guardrails and
    redactor. The model defaults to :func:`build_chat_model`.

    Unless ``assertions`` is supplied, a :class:`NetworkCapture` is created
    before the first observation and shared with the default ``Assertions``, so
    ``assert_request`` and ``assert_no_request`` can see every request from the
    first action. The capture is not closed here: the session owns the page,
    and :meth:`NetworkCapture.close` only stops its own recording.

    ``max_model_retries`` extra attempts are made when the provider fails
    transiently (503/429/timeout), waiting ``model_retry_backoff_s`` and then
    doubling it. Tests pass ``0`` so they never sleep.

    When ``story`` is supplied, its ``preconditions``, ``hints`` and
    ``start_path`` are added to the case brief, and the browser is opened on
    ``start_path`` before the first observation.

    ``human_prompt`` is the terminal channel a human-only action uses. With no
    prompt the default tools refuse ``wait_for_human``, so the case cannot use
    it; a caller that supplies ``tools`` owns that prompt itself.
    """
    started = time.perf_counter()
    if max_model_retries < 0:
        raise AgentConfigError("max_model_retries must not be negative")
    if model_retry_backoff_s < 0:
        raise AgentConfigError("model_retry_backoff_s must not be negative")

    if guardrails is None:
        if settings is None:
            raise AgentConfigError(
                "run_test_case needs guardrails or settings so navigation and "
                "destructive actions are fail-closed."
            )
        guardrails = Guardrails.from_settings(settings, redactor=redactor)

    runtime_redactor = redactor or guardrails.redactor
    if model is None:
        if settings is None:
            raise AgentConfigError(
                "run_test_case needs a model or settings with GEMINI_MODEL and "
                "GOOGLE_API_KEY."
            )
        model = build_chat_model(settings)

    base_url = session.config.base_url or (settings.base_url if settings else None)
    allowed_hosts = tuple(entry.display() for entry in guardrails.hosts.entries)
    config = prompt_config or PromptConfig(max_steps=guardrails.max_steps)
    model_name = _model_name(model) or (settings.gemini_model if settings is not None else None)

    story_preconditions = tuple(story.preconditions) if story is not None else ()
    known_routes = story.hints.known_routes if story is not None else None
    out_of_scope = tuple(story.hints.out_of_scope) if story is not None else ()
    network_watch = tuple(story.network_watch) if story is not None else ()
    human_actions = tuple(story.human_actions) if story is not None else ()
    start_url: str | None = None
    if story is not None and story.start_path:
        try:
            start_url = session.resolve_url(story.start_path)
        except BrowserSessionError as error:
            reason = runtime_redactor.redact(
                f"could not resolve the start page {story.start_path!r}: {short_error(error)}"
            )
            return AgentResult(
                case_id=case.id,
                status=TestStatus.ERROR,
                reason=reason,
                duration_ms=round((time.perf_counter() - started) * 1000),
            )

    runtime_assertions = assertions or Assertions(
        session,
        redactor=runtime_redactor,
        network=network or NetworkCapture(session),
    )

    runtime = _Runtime(
        session=session,
        tools=tools
        or BrowserTools(
            session,
            guardrails=guardrails,
            redactor=runtime_redactor,
            human_prompt=human_prompt,
        ),
        assertions=runtime_assertions,
        observer=observer
        or PageObserver(session, max_chars=6000, redactor=runtime_redactor),
        guardrails=guardrails,
        redactor=runtime_redactor,
        model=model,
        config=config,
        expected=list(case.expected),
        case_prompt=build_case_prompt(
            case,
            base_url=base_url,
            start_url=start_url,
            preconditions=story_preconditions,
            known_routes=known_routes,
            out_of_scope=out_of_scope,
            allowed_hosts=allowed_hosts,
            network_watch=network_watch,
            human_actions=human_actions,
            redactor=runtime_redactor,
        ),
        on_step=on_step,
        network_watch=network_watch,
        telemetry=telemetry,
        model_name=model_name,
        max_model_retries=max_model_retries,
        model_retry_backoff_s=model_retry_backoff_s,
    )
    graph = build_agent_graph(runtime)
    guardrails.start()

    if start_url is not None:
        opened = runtime.tools.navigate(start_url)
        if not opened.ok:
            reason = runtime_redactor.redact(
                f"could not open the start page {start_url}: "
                f"{opened.error or 'navigation failed'}"
            )
            return AgentResult(
                case_id=case.id,
                status=TestStatus.ERROR,
                reason=reason,
                duration_ms=round((time.perf_counter() - started) * 1000),
            )

    initial: AgentState = {
        "case_id": case.id,
        "expected": list(case.expected),
        "case_prompt": runtime.case_prompt,
        "turn": 0,
        "observation_text": "",
        "pending": None,
        "history": [],
        "evidence": [],
        "steps": [],
        "blocked_actions": [],
        "finish_rejections": 0,
        "done": False,
        "status": None,
        "reason": None,
        "error": None,
    }

    try:
        final = graph.invoke(
            initial,
            config={"recursion_limit": max(50, config.max_steps * 5 + 20)},
        )
    except RunAbortedError:
        # The harness turns this into a non-retryable stop for the whole run.
        raise
    except Exception as error:  # graph/recursion failures are infrastructure errors
        reason = runtime_redactor.redact(
            f"agent graph failed: {short_error(error)}"
        )
        return AgentResult(
            case_id=case.id,
            status=TestStatus.ERROR,
            reason=reason,
            duration_ms=round((time.perf_counter() - started) * 1000),
        )

    status = final.get("status")
    reason = final.get("reason")
    if status is None:
        status = TestStatus.ERROR
        reason = reason or "the agent stopped without a verdict"
    return AgentResult(
        case_id=case.id,
        status=status,
        reason=runtime_redactor.redact(str(reason or "")),
        steps=tuple(final.get("steps", [])),
        evidence=tuple(final.get("evidence", [])),
        duration_ms=round((time.perf_counter() - started) * 1000),
    )


def _dispatch(call: ToolCall, runtime: _Runtime) -> _ToolOutcome:
    """Validate arguments and execute one tool call."""
    if call.name in ASSERTION_TOOL_NAMES:
        return _dispatch_assertion(call, runtime)
    if call.name in ACTION_TOOL_NAMES:
        return _dispatch_action(call, runtime)
    raise ToolArgumentError(f"unknown tool {call.name!r}")


def _dispatch_action(call: ToolCall, runtime: _Runtime) -> _ToolOutcome:
    arguments = dict(call.arguments)
    name = call.name
    # Mark the request log before the action can run. `wait_for` is not in this
    # set: resetting the window on a wait would let an assertion after a failed
    # click pass even though the click already sent the request.
    if name in _NETWORK_ACTION_TOOLS:
        runtime.assertions.mark_network()

    if name == "navigate":
        result = runtime.tools.navigate(_require_str(arguments, "url"))
    elif name == "click":
        result = runtime.tools.click(_require_str(arguments, "selector"))
    elif name == "fill":
        result = runtime.tools.fill(
            _require_str(arguments, "selector"),
            _require_str(arguments, "value", allow_empty=True, strip=False),
        )
    elif name == "select":
        result = runtime.tools.select(
            _require_str(arguments, "selector"),
            _require_str(arguments, "value", allow_empty=True, strip=False),
        )
    elif name == "press_key":
        result = runtime.tools.press_key(
            _require_str(arguments, "key"),
            _optional_str(arguments, "selector"),
        )
    elif name == "wait_for":
        wait_state = _optional_str(arguments, "state") or "visible"
        if wait_state not in _WAIT_STATES:
            raise ToolArgumentError(
                f"'state' must be one of {sorted(_WAIT_STATES)}, got {wait_state!r}"
            )
        result = runtime.tools.wait_for(
            _require_str(arguments, "selector"),
            state=wait_state,  # type: ignore[arg-type]
            timeout_ms=_optional_int(arguments, "timeout_ms", minimum=0),
        )
    elif name == "wait_for_human":
        verify_timeout = _optional_int(arguments, "verify_timeout_ms", minimum=0)
        result = runtime.tools.wait_for_human(
            _require_str(arguments, "instruction", strip=False),
            verify_selector=_optional_str(arguments, "verify_selector"),
            verify_timeout_ms=10_000 if verify_timeout is None else verify_timeout,
        )
    else:  # pragma: no cover - guarded by KNOWN_TOOL_NAMES
        raise ToolArgumentError(f"unsupported action tool {name!r}")

    return _from_tool_result(name, result)


def _declared_watch(
    watches: Sequence[NetworkWatch],
    *,
    expect: str,
    method: str,
    pattern: str,
    mode: str,
    status: int | None,
    tool: str,
) -> NetworkWatch:
    """Return the spec watch a network assertion is allowed to use."""
    if not watches:
        raise ToolArgumentError(
            f"this spec declares no network_watch entries; {tool} cannot be used "
            "in this case"
        )
    watch = next(
        (
            entry
            for entry in watches
            if entry.expect == expect
            and (entry.method, entry.url_pattern, entry.mode, entry.status)
            == (method, pattern, mode, status)
        ),
        None,
    )
    if watch is None and status is None:
        # The status is optional in the tool schema: when the brief declares one
        # and the model omits it, the declared watch is still authoritative.
        candidates = [
            entry
            for entry in watches
            if entry.expect == expect
            and (entry.method, entry.url_pattern, entry.mode)
            == (method, pattern, mode)
        ]
        if len(candidates) == 1:
            watch = candidates[0]
    if watch is not None:
        return watch

    requested = f"method={method} url_pattern={pattern} mode={mode}"
    if expect == "present":
        requested += f" status={status}"
    declared = "; ".join(
        f"expect={entry.expect} method={entry.method} "
        f"url_pattern={entry.url_pattern} mode={entry.mode}"
        + (f" status={entry.status}" if entry.status is not None else "")
        for entry in watches
    )
    raise ToolArgumentError(
        f"{expect} request {requested} is not declared in the spec; "
        f"declared: {declared}"
    )


def _dispatch_assertion(call: ToolCall, runtime: _Runtime) -> _ToolOutcome:
    arguments = dict(call.arguments)
    name = call.name
    outcome = _outcome(arguments, len(runtime.expected))
    timeout_ms = _optional_int(arguments, "timeout_ms", minimum=0)

    if name == "assert_url":
        result = runtime.assertions.assert_url(
            _require_str(arguments, "expected", strip=False),
            mode=_match_mode(arguments),
            timeout_ms=timeout_ms,
        )
    elif name == "assert_visible":
        result = runtime.assertions.assert_visible(
            _require_str(arguments, "selector"), timeout_ms=timeout_ms
        )
    elif name == "assert_not_visible":
        result = runtime.assertions.assert_not_visible(
            _require_str(arguments, "selector"), timeout_ms=timeout_ms
        )
    elif name == "assert_text":
        result = runtime.assertions.assert_text(
            _require_str(arguments, "selector"),
            _require_str(arguments, "expected", strip=False),
            mode=_match_mode(arguments),
            timeout_ms=timeout_ms,
        )
    elif name == "assert_count":
        result = runtime.assertions.assert_count(
            _require_str(arguments, "selector"),
            _require_int(arguments, "expected", minimum=0),
            timeout_ms=timeout_ms,
        )
    elif name == "assert_checked":
        result = runtime.assertions.assert_checked(
            _require_str(arguments, "selector"),
            _require_bool(arguments, "expected", default=True),
            timeout_ms=timeout_ms,
        )
    elif name == "assert_validation_message":
        result = runtime.assertions.assert_validation_message(
            _require_str(arguments, "expected", strip=False),
            field=_optional_str(arguments, "field"),
            mode=_match_mode(arguments),
            timeout_ms=timeout_ms,
        )
    elif name == "assert_request":
        method = _require_str(arguments, "method").strip().upper()
        pattern = _require_str(arguments, "url_pattern", strip=False)
        mode = _match_mode(arguments)
        status = _optional_int(arguments, "status", minimum=100, maximum=599)
        watch = _declared_watch(
            runtime.network_watch,
            expect="present",
            method=method,
            pattern=pattern,
            mode=mode,
            status=status,
            tool="assert_request",
        )
        result = runtime.assertions.assert_request(
            watch.method,
            watch.url_pattern,
            mode=watch.mode,
            status=watch.status,
            timeout_ms=timeout_ms,
        )
    elif name == "assert_no_request":
        method = _require_str(arguments, "method").strip().upper()
        pattern = _require_str(arguments, "url_pattern", strip=False)
        mode = _match_mode(arguments)
        watch = _declared_watch(
            runtime.network_watch,
            expect="absent",
            method=method,
            pattern=pattern,
            mode=mode,
            status=None,
            tool="assert_no_request",
        )
        result = runtime.assertions.assert_no_request(
            watch.method, watch.url_pattern, mode=watch.mode, timeout_ms=timeout_ms
        )
    else:  # pragma: no cover - guarded by ASSERTION_TOOL_NAMES
        raise ToolArgumentError(f"unsupported assertion tool {name!r}")

    return _from_assertion_result(name, result, outcome)


def _from_tool_result(name: str, result: ToolResult) -> _ToolOutcome:
    human_declined = result.data.get("human_action") == "no"
    if not result.ok:
        summary = result.error or "action failed"
        return _ToolOutcome(
            ok=False,
            summary=summary,
            url=result.url,
            error=result.error or summary,
            duration_ms=result.duration_ms,
            denied=result.denied,
            human_declined=human_declined,
        )
    return _ToolOutcome(
        ok=True,
        summary=_action_summary(name, result),
        url=result.url,
        duration_ms=result.duration_ms,
        human_declined=human_declined,
    )


def _action_summary(name: str, result: ToolResult) -> str:
    if name == "navigate":
        title = result.data.get("title")
        if title:
            return f"loaded {title!r} at {result.url}"
        return f"loaded {result.url}"
    if name == "click":
        return f"clicked; now at {result.url}"
    if name == "fill":
        return "value entered"
    if name == "select":
        selected = result.data.get("selected")
        return f"selected {selected}" if selected else "option selected"
    if name == "press_key":
        return f"key pressed; now at {result.url}"
    if name == "wait_for":
        return f"element reached the requested state at {result.url}"
    if name == "wait_for_human":
        if result.data.get("verified"):
            return "human confirmed the action and the expected element is visible"
        return "human confirmed the action; re-observe and assert the result"
    return "ok"


def _from_assertion_result(
    name: str, result: AssertionResult, outcome: int
) -> _ToolOutcome:
    if result.error is not None:
        return _ToolOutcome(
            ok=False,
            summary=f"{name} error: {result.error}",
            url=result.url,
            error=result.error,
            duration_ms=result.duration_ms,
        )
    evidence = Evidence(
        assertion=result.assertion,
        passed=result.passed,
        outcome=outcome,
        evidence=result.evidence,
        url=result.url,
    )
    return _ToolOutcome(
        ok=result.passed,
        summary=result.evidence,
        url=result.url,
        duration_ms=result.duration_ms,
        evidence=evidence,
    )


def _require_str(
    arguments: Mapping[str, Any],
    key: str,
    *,
    allow_empty: bool = False,
    strip: bool = True,
) -> str:
    value = arguments.get(key)
    if not isinstance(value, str):
        raise ToolArgumentError(f"'{key}' must be a string.")
    if not allow_empty and not value.strip():
        raise ToolArgumentError(f"'{key}' must not be empty.")
    return value.strip() if strip else value


def _optional_str(arguments: Mapping[str, Any], key: str) -> str | None:
    value = arguments.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ToolArgumentError(f"'{key}' must be a string when provided.")
    return value


def _optional_int(
    arguments: Mapping[str, Any],
    key: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    value = arguments.get(key)
    if value is None:
        return None
    number = _as_int(value, key)
    if minimum is not None and number < minimum:
        raise ToolArgumentError(f"'{key}' must be at least {minimum}.")
    if maximum is not None and number > maximum:
        raise ToolArgumentError(f"'{key}' must be at most {maximum}.")
    return number


def _require_int(arguments: Mapping[str, Any], key: str, *, minimum: int) -> int:
    value = arguments.get(key)
    if value is None:
        raise ToolArgumentError(f"'{key}' is required.")
    number = _as_int(value, key)
    if number < minimum:
        raise ToolArgumentError(f"'{key}' must be at least {minimum}.")
    return number


def _require_bool(arguments: Mapping[str, Any], key: str, *, default: bool) -> bool:
    """Return a JSON boolean argument, falling back to ``default`` when absent."""
    value = arguments.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ToolArgumentError(f"'{key}' must be a boolean.")
    return value


def _as_int(value: Any, key: str) -> int:
    if isinstance(value, bool):
        raise ToolArgumentError(f"'{key}' must be an integer.")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        candidate = value.strip()
        if candidate.lstrip("-").isdigit():
            return int(candidate)
    raise ToolArgumentError(f"'{key}' must be an integer.")


def _outcome(arguments: Mapping[str, Any], expected_count: int) -> int:
    value = arguments.get("outcome")
    if value is None:
        raise ToolArgumentError(
            "'outcome' is required: the 1-based number of the expected outcome "
            "this assertion proves."
        )
    outcome = _as_int(value, "outcome")
    if not 1 <= outcome <= expected_count:
        raise ToolArgumentError(
            f"'outcome' must be between 1 and {expected_count}, got {outcome}."
        )
    return outcome


def _match_mode(arguments: Mapping[str, Any]) -> str:
    value = _optional_str(arguments, "mode") or "contains"
    if value not in _MATCH_MODES:
        raise ToolArgumentError(
            f"'mode' must be one of {sorted(_MATCH_MODES)}, got {value!r}."
        )
    return value
