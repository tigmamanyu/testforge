"""Unit tests for OTel GenAI trace emission (M9)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from webtest_agent.safety.approval import APPROVAL_POLICY_VERSION
from webtest_agent.safety.redact import SecretRedactor
from webtest_agent.telemetry.otel import (
    CaseTelemetry,
    TelemetryRecorder,
    messages_attr,
    text_message,
    tool_call_message,
)


def decode_attributes(span: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for item in span.get("attributes", []):
        value = item["value"]
        if "stringValue" in value:
            values[item["key"]] = value["stringValue"]
        elif "intValue" in value:
            values[item["key"]] = int(value["intValue"])
        elif "doubleValue" in value:
            values[item["key"]] = float(value["doubleValue"])
        elif "boolValue" in value:
            values[item["key"]] = bool(value["boolValue"])
    return values


def read_trace(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def spans_of(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        span
        for resource in document["resourceSpans"]
        for scope in resource["scopeSpans"]
        for span in scope["spans"]
    ]


def make_case(tmp_path: Path, **kwargs: Any) -> tuple[TelemetryRecorder, CaseTelemetry]:
    redactor = SecretRedactor({"{{TEST_PASSWORD}}": "hunter2"})
    recorder = TelemetryRecorder(tmp_path / "traces", redactor=redactor)
    case = recorder.case(
        case_id=kwargs.pop("case_id", "tc-01-login"),
        input_text="Log in with the test account and reach the dashboard.",
        attempt=kwargs.pop("attempt", 1),
        conversation_id="run-1/tc-01-login",
    )
    return recorder, case


def test_recorder_writes_root_chat_and_tool_spans(tmp_path: Path) -> None:
    _, case = make_case(tmp_path)

    case.record_chat(
        input_messages=[
            text_message("system", "You test web applications."),
            text_message("user", "Log in and assert the dashboard."),
        ],
        output_messages=[
            tool_call_message(
                "navigate", {"url": "http://localhost/login"}, "call-1"
            )
        ],
        request_model="gemini-test",
        response_model="gemini-test",
        input_tokens=100,
        output_tokens=20,
        duration_ms=500,
    )
    case.record_tool(
        name="navigate",
        arguments={"url": "http://localhost/login"},
        result="loaded 'Login' at http://localhost/login",
        call_id="call-1",
        duration_ms=50,
    )
    case.record_tool(
        name="fill",
        arguments={"selector": "#password", "value": "hunter2"},
        result="value entered",
        call_id="call-2",
        duration_ms=40,
    )
    path = case.finish(
        status="pass",
        reason="The dashboard URL and the greeting both match.",
        duration_ms=700,
    )

    document = read_trace(path)
    spans = spans_of(document)
    assert len(spans) == 4
    root, chat, navigate, fill = spans
    assert root["name"] == "invoke_agent webtest-agent"
    assert root["parentSpanId"] == ""
    assert [span["traceId"] for span in spans] == [root["traceId"]] * 4
    assert chat["parentSpanId"] == root["spanId"]
    assert navigate["parentSpanId"] == root["spanId"]
    assert fill["parentSpanId"] == root["spanId"]

    root_attrs = decode_attributes(root)
    assert root_attrs["gen_ai.operation.name"] == "invoke_agent"
    assert root_attrs["agentest.input.id"] == "tc-01-login"
    assert root_attrs["agentest.run.rep"] == 0
    assert root_attrs["agentest.duration_s"] == 0.7
    assert json.loads(root_attrs["gen_ai.input.messages"])[0]["role"] == "user"
    assert (
        json.loads(root_attrs["gen_ai.output.messages"])[0]["parts"][0]["content"]
        == "The dashboard URL and the greeting both match."
    )
    assert json.loads(root_attrs["agentest.input.families"]) == ["canonical"]
    final_state = json.loads(root_attrs["agentest.final_state"])
    assert final_state["status"] == "pass"
    assert root["events"][0]["name"] == "gen_ai.evaluation.result"
    event_attrs = decode_attributes(root["events"][0])
    assert event_attrs["gen_ai.evaluation.score.label"] == "pass"

    chat_attrs = decode_attributes(chat)
    assert chat_attrs["gen_ai.operation.name"] == "chat"
    assert chat_attrs["gen_ai.request.model"] == "gemini-test"
    assert chat_attrs["gen_ai.usage.input_tokens"] == 100
    assert chat_attrs["gen_ai.usage.output_tokens"] == 20
    output_parts = json.loads(chat_attrs["gen_ai.output.messages"])[0]["parts"]
    assert output_parts[0]["type"] == "tool_call"
    assert output_parts[0]["id"] == "call-1"

    tool_attrs = decode_attributes(navigate)
    assert tool_attrs["gen_ai.operation.name"] == "execute_tool"
    assert tool_attrs["gen_ai.tool.name"] == "navigate"
    assert tool_attrs["gen_ai.tool.call.id"] == "call-1"
    assert tool_attrs["agentest.tool.reason"]
    fill_attrs = decode_attributes(fill)
    assert "hunter2" not in fill_attrs["gen_ai.tool.call.arguments"]
    assert "{{TEST_PASSWORD}}" in fill_attrs["gen_ai.tool.call.arguments"]
    assert "hunter2" not in json.dumps(document)

    for span in spans:
        assert int(span["startTimeUnixNano"]) <= int(span["endTimeUnixNano"])
    assert int(root["endTimeUnixNano"]) >= max(
        int(chat["endTimeUnixNano"]),
        int(navigate["endTimeUnixNano"]),
        int(fill["endTimeUnixNano"]),
    )


def test_attempts_use_repetition_index_and_errors_are_marked(tmp_path: Path) -> None:
    _, case = make_case(tmp_path, case_id="tc-retry", attempt=3)

    case.finish(
        status="error",
        reason="the model call failed: provider is down",
        error="the model call failed: provider is down",
    )

    root = spans_of(read_trace(case.path))[0]
    attrs = decode_attributes(root)
    assert attrs["agentest.run.rep"] == 2
    assert attrs["agentest.error.message"].startswith("the model call failed")
    assert root["status"]["code"] == 2
    event_attrs = decode_attributes(root["events"][0])
    assert event_attrs["gen_ai.evaluation.score.label"] == "fail"


def test_finish_is_idempotent(tmp_path: Path) -> None:
    _, case = make_case(tmp_path)

    first = case.finish(status="fail", reason="The dashboard was not shown.")
    text = first.read_text(encoding="utf-8")
    second = case.finish(status="pass", reason="a later verdict must not overwrite")

    assert first == second
    assert second.read_text(encoding="utf-8") == text


def test_an_approval_is_recorded_as_an_agentest_approval_span(
    tmp_path: Path,
) -> None:
    _, case = make_case(tmp_path)

    case.record_approval(
        action="click",
        granted=True,
        approver="human:cli",
        target="click text=Place order",
        policy_version=APPROVAL_POLICY_VERSION,
        reason="approved 'pay' once for this call",
        kind="step_up",
    )
    case.finish(status="pass", reason="ok")

    spans = spans_of(read_trace(case.path))
    approval = next(span for span in spans if span["name"] == "agentest.approval")
    attrs = decode_attributes(approval)
    assert attrs["agentest.approval.action"] == "click"
    assert attrs["agentest.approval.granted"] is True
    assert attrs["agentest.approval.approver"] == "human:cli"
    assert attrs["agentest.approval.target"] == "click text=Place order"
    assert attrs["agentest.approval.policy_version"] == APPROVAL_POLICY_VERSION
    assert attrs["agentest.approval.kind"] == "step_up"
    # The standards reader branches on the span name, not on this attribute.
    assert "gen_ai.operation.name" not in attrs


def test_an_approval_span_redacts_the_target(tmp_path: Path) -> None:
    _, case = make_case(tmp_path)

    case.record_approval(
        action="click",
        granted=False,
        approver="human:cli",
        target="click text=Pay hunter2",
        policy_version=APPROVAL_POLICY_VERSION,
        reason="denied by the human operator",
    )
    case.finish(status="fail", reason="denied")

    approval = next(
        span
        for span in spans_of(read_trace(case.path))
        if span["name"] == "agentest.approval"
    )
    attrs = decode_attributes(approval)
    assert "hunter2" not in json.dumps(attrs)
    assert "{{TEST_PASSWORD}}" in attrs["agentest.approval.target"]


def test_case_paths_are_safe_and_unique(tmp_path: Path) -> None:
    redactor = SecretRedactor()
    recorder = TelemetryRecorder(tmp_path / "traces", redactor=redactor)

    first = recorder.case(case_id="login:1/flow", input_text="go")
    second = recorder.case(case_id="login:1/flow", input_text="go")

    assert first.path != second.path
    assert "/" not in first.path.name and ":" not in first.path.name
    first.finish(status="pass", reason="ok")
    second.finish(status="pass", reason="ok")
    assert first.path.is_file() and second.path.is_file()


def test_messages_attr_accepts_a_single_message_or_json_text() -> None:
    single = text_message("user", "hello")

    decoded = json.loads(messages_attr(single) or "[]")
    assert decoded == [single]
    assert messages_attr('[{"role": "user"}]') == '[{"role": "user"}]'
    assert messages_attr(None) is None


def test_unknown_status_still_produces_a_decidable_trace(tmp_path: Path) -> None:
    _, case = make_case(tmp_path)

    case.finish(status=None, reason="")

    root = spans_of(read_trace(case.path))[0]
    attrs = decode_attributes(root)
    assert attrs["agentest.final_state"]
    assert attrs["gen_ai.output.messages"]
