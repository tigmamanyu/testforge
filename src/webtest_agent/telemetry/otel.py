"""OpenTelemetry GenAI trace emission for runs (M9).

The audit is only as good as the trace it reads. This module writes one OTLP/JSON
document per test-case attempt to ``runs/<id>/traces/*.otlp.jsonl`` in the shape
agentest expects:

* a root ``invoke_agent`` span with ``agentest.input.id``,
  ``agentest.final_state`` and a ``gen_ai.evaluation.result`` event (so the
  success checks can decide instead of reporting ``n/a``);
* one ``chat`` span per model call, including the input/output messages and
  token usage when the provider reports it;
* one ``execute_tool`` span per executed tool, including the tool-call id, the
  arguments, the result and the human-readable reason.

The writer is deliberately small: no OTel SDK, no exporter thread, no global
state. Spans are buffered for one case and written atomically when the case
finishes, which keeps an interrupted run from leaving a half-written trace. All
payloads pass through :class:`~webtest_agent.safety.redact.SecretRedactor`
before they are serialised, so credentials never reach the trace.

Nothing here knows about LangGraph or Playwright; it is a pure data recorder so
the graph and the harness can be tested with a fake recorder.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from webtest_agent import __version__
from webtest_agent.safety.redact import SecretRedactor

logger = logging.getLogger(__name__)

AGENT_NAME: Final = "webtest-agent"
SERVICE_NAME: Final = "webtest-agent"
DEFAULT_PROVIDER: Final = "gcp.gemini"
DEFAULT_FAMILIES: Final[tuple[str, ...]] = ("canonical",)
EVALUATION_NAME: Final = "test_case_execution"

SPAN_KIND_INTERNAL: Final = 1
STATUS_ERROR: Final = 2

_UNSAFE_TOKEN = re.compile(r"[^A-Za-z0-9._-]+")
_RESERVED_TOKENS = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{index}" for index in range(1, 10)),
        *(f"lpt{index}" for index in range(1, 10)),
    }
)


def _hex_id(seed: str, length: int) -> str:
    import hashlib

    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:length]


def _safe_token(value: str, *, fallback: str = "case") -> str:
    cleaned = _UNSAFE_TOKEN.sub("_", str(value).strip()).strip(" .")
    if not cleaned:
        cleaned = fallback
    if cleaned.split(".", 1)[0].lower() in _RESERVED_TOKENS:
        cleaned = f"{cleaned}_{fallback}"
    return cleaned


def _attr_value(value: Any) -> dict[str, Any]:
    """Encode one Python value as an OTLP ``AnyValue``."""
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, (Mapping, list, tuple)):
        return {"stringValue": json.dumps(value, ensure_ascii=False, default=str)}
    return {"stringValue": str(value)}


def _attributes(values: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {"key": key, "value": _attr_value(value)}
        for key, value in values.items()
        if value is not None
    ]


def text_message(role: str, content: str) -> dict[str, Any]:
    """A GenAI message with one text part."""
    return {"role": role, "parts": [{"type": "text", "content": str(content)}]}


def tool_call_message(
    name: str,
    arguments: Mapping[str, Any],
    call_id: str,
    *,
    text: str | None = None,
) -> dict[str, Any]:
    """An assistant message that requests one tool call."""
    parts: list[dict[str, Any]] = []
    if text:
        parts.append({"type": "text", "content": str(text)})
    parts.append(
        {
            "type": "tool_call",
            "id": str(call_id),
            "name": str(name),
            "arguments": dict(arguments),
        }
    )
    return {"role": "assistant", "parts": parts}


def messages_attr(
    value: Sequence[Mapping[str, Any]] | Mapping[str, Any] | str | None,
) -> str | None:
    """Serialise messages for a span attribute (agentest parses JSON strings)."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        value = [value]
    return json.dumps(list(value), ensure_ascii=False, default=str)


@dataclass(slots=True)
class CaseTelemetry:
    """Buffer for one test-case trace, written atomically by :meth:`finish`."""

    case_id: str
    path: Path
    trace_id: str
    span_id: str
    started_ns: int
    redactor: SecretRedactor
    input_text: str
    attempt: int = 1
    families: tuple[str, ...] = DEFAULT_FAMILIES
    conversation_id: str = ""
    agent_name: str = AGENT_NAME
    agent_id: str = AGENT_NAME
    provider_name: str = DEFAULT_PROVIDER
    service_name: str = SERVICE_NAME
    version: str = __version__
    _spans: list[dict[str, Any]] = field(default_factory=list, init=False, repr=False)
    _last_end_ns: int = field(default=0, init=False, repr=False)
    _written: bool = field(default=False, init=False, repr=False)

    @property
    def written(self) -> bool:
        return self._written

    @property
    def spans(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._spans)

    def record_chat(
        self,
        *,
        input_messages: Sequence[Mapping[str, Any]] | str | None,
        output_messages: Sequence[Mapping[str, Any]] | str | None = None,
        request_model: str | None = None,
        response_model: str | None = None,
        provider_name: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        duration_ms: int | None = None,
        started_ns: int | None = None,
        ended_ns: int | None = None,
        error: str | None = None,
    ) -> None:
        """Record one model call as a ``chat`` span."""
        start, end = self._window(started_ns, ended_ns, duration_ms)
        attributes: dict[str, Any] = {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": provider_name or self.provider_name,
            "gen_ai.request.model": request_model,
            "gen_ai.response.model": response_model or request_model,
            "gen_ai.usage.input_tokens": input_tokens,
            "gen_ai.usage.output_tokens": output_tokens,
            "gen_ai.input.messages": messages_attr(self._safe(input_messages)),
            "gen_ai.output.messages": messages_attr(self._safe(output_messages)),
            "gen_ai.agent.name": self.agent_name,
            "gen_ai.agent.id": self.agent_id,
            "gen_ai.conversation.id": self.conversation_id or None,
        }
        if error:
            attributes["error.type"] = "model_error"
            attributes["agentest.error.message"] = self._redact(error)
        span: dict[str, Any] = {
            "traceId": self.trace_id,
            "spanId": _hex_id(f"{self.trace_id}:chat:{end}:{len(self._spans)}", 16),
            "parentSpanId": self.span_id,
            "name": "chat",
            "kind": SPAN_KIND_INTERNAL,
            "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(end),
            "attributes": _attributes(attributes),
        }
        if error:
            span["status"] = {"code": STATUS_ERROR, "message": self._redact(error)[:200]}
        self._append(span, end)

    def record_tool(
        self,
        *,
        name: str,
        arguments: Mapping[str, Any] | None = None,
        result: str | None = None,
        ok: bool = True,
        reason: str | None = None,
        call_id: str | None = None,
        url: str | None = None,
        error: str | None = None,
        duration_ms: int | None = None,
        started_ns: int | None = None,
        ended_ns: int | None = None,
    ) -> None:
        """Record one executed tool as an ``execute_tool`` span."""
        start, end = self._window(started_ns, ended_ns, duration_ms)
        safe_result = self._redact(result or reason or f"{name} completed")
        safe_reason = self._redact(reason or safe_result)
        safe_arguments = self._safe(dict(arguments or {}))
        attributes: dict[str, Any] = {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": name,
            "gen_ai.tool.type": "function",
            "gen_ai.tool.call.id": call_id,
            "gen_ai.tool.call.arguments": json.dumps(
                safe_arguments, ensure_ascii=False, default=str
            ),
            "gen_ai.tool.call.result": safe_result,
            "gen_ai.agent.name": self.agent_name,
            "gen_ai.agent.id": self.agent_id,
            "gen_ai.conversation.id": self.conversation_id or None,
            "agentest.tool.reason": safe_reason,
            "agentest.tool.ok": bool(ok),
        }
        if url:
            attributes["url.full"] = self._redact(url)
        if error:
            attributes["error.type"] = "tool_error"
            attributes["agentest.error.message"] = self._redact(error)
        span: dict[str, Any] = {
            "traceId": self.trace_id,
            "spanId": _hex_id(f"{self.trace_id}:tool:{end}:{len(self._spans)}", 16),
            "parentSpanId": self.span_id,
            "name": f"execute_tool {name}",
            "kind": SPAN_KIND_INTERNAL,
            "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(end),
            "attributes": _attributes(attributes),
        }
        if error:
            span["status"] = {"code": STATUS_ERROR, "message": self._redact(error)[:200]}
        self._append(span, end)

    def record_approval(
        self,
        *,
        action: str,
        granted: bool,
        approver: str = "",
        target: str = "",
        policy_version: str = "",
        reason: str = "",
        kind: str = "",
        purpose: str = "",
        started_ns: int | None = None,
        ended_ns: int | None = None,
    ) -> None:
        """Record one human approval decision as an ``agentest.approval`` span.

        The span name and the attribute names are the contract agentest reads
        (``agentest/standards/otel.py``); a grant must name an approver and every
        decision must carry a ``policy_version``, or the standards audit fails
        T3-002/T3-006. A denial is a normal decision, not an error, so the span
        carries no error status.
        """
        start, end = self._window(started_ns, ended_ns, None)
        attributes: dict[str, Any] = {
            "agentest.approval.action": self._redact(action),
            "agentest.approval.granted": bool(granted),
            "agentest.approval.approver": self._redact(approver),
            "agentest.approval.target": self._redact(target),
            "agentest.approval.policy_version": self._redact(policy_version),
            "agentest.approval.reason": self._redact(reason),
            "agentest.approval.kind": self._redact(kind),
            "agentest.approval.purpose": self._redact(purpose),
        }
        span: dict[str, Any] = {
            "traceId": self.trace_id,
            "spanId": _hex_id(
                f"{self.trace_id}:approval:{end}:{len(self._spans)}", 16
            ),
            "parentSpanId": self.span_id,
            "name": "agentest.approval",
            "kind": SPAN_KIND_INTERNAL,
            "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(end),
            "attributes": _attributes(attributes),
        }
        self._append(span, end)

    def finish(
        self,
        *,
        status: Any,
        reason: str | None = None,
        output_text: str | None = None,
        duration_ms: int | None = None,
        error: str | None = None,
    ) -> Path:
        """Write the buffered trace.

        The root span is created last because its final state (status, reason and
        error) is only known when the case ends. Writing never raises: a broken
        trace must not turn a recorded test verdict into a second, unrelated
        failure. The path is returned in every case.
        """
        if self._written:
            return self.path

        end = max(time.time_ns(), self._last_end_ns + 1, self.started_ns + 1)
        status_value = getattr(status, "value", status)
        status_text = str(status_value or "unknown")
        safe_reason = self._redact(reason or "")
        is_error = status_text == "error"
        if is_error:
            error = error or safe_reason
        safe_error = self._redact(error) if error else ""
        if duration_ms is None:
            duration_ms = max(0, round((end - self.started_ns) / 1_000_000))

        final_state = {
            "case_id": self.case_id,
            "status": status_text,
            "reason": safe_reason,
            "attempt": self.attempt,
            "duration_ms": duration_ms,
        }
        answer = self._redact(output_text or safe_reason or status_text)
        attributes: dict[str, Any] = {
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": self.agent_name,
            "gen_ai.agent.id": self.agent_id,
            "gen_ai.conversation.id": self.conversation_id or None,
            "gen_ai.input.messages": messages_attr(
                text_message("user", self._redact(self.input_text))
            ),
            "gen_ai.output.messages": messages_attr(text_message("assistant", answer)),
            "agentest.input.id": self.case_id,
            "agentest.run.rep": max(0, self.attempt - 1),
            "agentest.duration_s": round(duration_ms / 1000, 6),
            "agentest.final_state": final_state,
            "agentest.input.families": list(self.families),
        }
        if safe_error:
            attributes["agentest.error.message"] = safe_error
            attributes["error.type"] = "agent_error"

        evaluation_label = (
            "fail" if status_text in {"fail", "error"} else status_text
        )
        evaluation = {
            "gen_ai.evaluation.name": EVALUATION_NAME,
            "gen_ai.evaluation.score.label": evaluation_label,
            "gen_ai.evaluation.explanation": safe_reason or status_text,
        }
        event_ns = max(self.started_ns + 1, end - 1)
        root: dict[str, Any] = {
            "traceId": self.trace_id,
            "spanId": self.span_id,
            "parentSpanId": "",
            "name": f"invoke_agent {self.agent_name}",
            "kind": SPAN_KIND_INTERNAL,
            "startTimeUnixNano": str(self.started_ns),
            "endTimeUnixNano": str(end),
            "attributes": _attributes(attributes),
            "events": [
                {
                    "name": "gen_ai.evaluation.result",
                    "timeUnixNano": str(event_ns),
                    "attributes": _attributes(evaluation),
                }
            ],
        }
        if safe_error:
            root["status"] = {"code": STATUS_ERROR, "message": safe_error[:200]}

        document = {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": _attributes(
                            {
                                "service.name": self.service_name,
                                "service.version": self.version,
                            }
                        )
                    },
                    "scopeSpans": [
                        {
                            "scope": {
                                "name": "webtest-agent.telemetry",
                                "version": self.version,
                            },
                            "spans": [root, *self._spans],
                        }
                    ],
                }
            ]
        }
        self._write(document)
        self._written = True
        return self.path

    # -- internals ---------------------------------------------------------

    def _append(self, span: dict[str, Any], end_ns: int) -> None:
        self._spans.append(span)
        self._last_end_ns = max(self._last_end_ns, end_ns)

    def _window(
        self, started_ns: int | None, ended_ns: int | None, duration_ms: int | None
    ) -> tuple[int, int]:
        end = int(ended_ns) if ended_ns is not None else time.time_ns()
        if started_ns is not None:
            start = int(started_ns)
        else:
            start = end - max(1, int((duration_ms or 0) * 1_000_000))
        start = max(start, self.started_ns + 1)
        end = max(end, start + 1)
        return start, end

    def _safe(self, value: Any) -> Any:
        return self.redactor.redact_data(value)

    def _redact(self, value: Any) -> str:
        return self.redactor.redact(str(value))

    def _write(self, document: Mapping[str, Any]) -> None:
        text = json.dumps(document, ensure_ascii=False, default=str)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f"{self.path.name}.tmp")
            temporary.write_text(text + "\n", encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError as error:  # telemetry must never break a run
            logger.warning("could not write OTel trace %s: %s", self.path, error)


@dataclass(slots=True)
class TelemetryRecorder:
    """Create one :class:`CaseTelemetry` buffer per test-case attempt."""

    traces_dir: Path
    redactor: SecretRedactor = field(default_factory=SecretRedactor)
    agent_name: str = AGENT_NAME
    agent_id: str = AGENT_NAME
    service_name: str = SERVICE_NAME
    provider_name: str = DEFAULT_PROVIDER
    version: str = __version__
    _reserved_paths: set[Path] = field(default_factory=set, init=False, repr=False)

    def __post_init__(self) -> None:
        self.traces_dir = Path(self.traces_dir)
        try:
            self.traces_dir.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            logger.warning("could not create trace folder %s: %s", self.traces_dir, error)

    def case(
        self,
        *,
        case_id: str,
        input_text: str,
        attempt: int = 1,
        families: Iterable[str] = DEFAULT_FAMILIES,
        conversation_id: str | None = None,
    ) -> CaseTelemetry:
        """Return a fresh buffer for one attempt, with a unique trace id."""
        token = _safe_token(case_id)
        path = self.traces_dir / f"{token}-attempt{max(1, attempt)}.otlp.jsonl"
        while path in self._reserved_paths or path.exists():
            # A rerun in the same folder must not overwrite evidence.
            suffix = uuid.uuid4().hex[:8]
            path = self.traces_dir / f"{token}-attempt{max(1, attempt)}-{suffix}.otlp.jsonl"
        self._reserved_paths.add(path)
        seed = f"{case_id}:{attempt}:{time.time_ns()}:{uuid.uuid4().hex}"
        return CaseTelemetry(
            case_id=case_id,
            path=path,
            trace_id=_hex_id(f"trace:{seed}", 32),
            span_id=_hex_id(f"span:{seed}", 16),
            started_ns=time.time_ns(),
            redactor=self.redactor,
            input_text=input_text,
            attempt=max(1, attempt),
            families=tuple(families) or DEFAULT_FAMILIES,
            conversation_id=conversation_id or case_id,
            agent_name=self.agent_name,
            agent_id=self.agent_id,
            provider_name=self.provider_name,
            service_name=self.service_name,
            version=self.version,
        )
