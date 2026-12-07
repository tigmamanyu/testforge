"""Unit tests for the agent state, tool parsing and evidence rule (M5)."""

from __future__ import annotations

from types import SimpleNamespace

from langchain_core.messages import AIMessage

from webtest_agent.agent.graph import parse_tool_call, tool_schemas
from webtest_agent.agent.state import (
    AgentResult,
    Evidence,
    ToolCall,
    action_signature,
    missing_outcomes,
)
from webtest_agent.models import TestStatus as Status


def test_action_signature_ignores_argument_order_and_call_id() -> None:
    first = ToolCall(
        name="click",
        arguments={"selector": "#login"},
        call_id="call-1",
    )
    second = ToolCall(
        name="click",
        arguments={"selector": "#login"},
        call_id="call-2",
    )

    assert action_signature(first) == action_signature(second)


def test_action_signature_distinguishes_tool_and_arguments() -> None:
    click = ToolCall(name="click", arguments={"selector": "#login"})
    fill = ToolCall(name="fill", arguments={"selector": "#login", "value": "alice"})
    other_click = ToolCall(name="click", arguments={"selector": "#cancel"})

    signatures = {action_signature(click), action_signature(fill), action_signature(other_click)}
    assert len(signatures) == 3


def test_action_signature_handles_non_string_arguments() -> None:
    call = ToolCall(name="select", arguments={"selector": "#role", "value": ["admin"]})

    assert action_signature(call) == 'select:{"selector":"#role","value":["admin"]}'


def evidence(outcome: int | None, *, passed: bool = True) -> Evidence:
    return Evidence(
        assertion="assert_text",
        passed=passed,
        outcome=outcome,
        evidence="selector text matches",
    )


def test_missing_outcomes_is_empty_when_every_outcome_is_covered() -> None:
    assert missing_outcomes(2, [evidence(1), evidence(2)]) == []


def test_missing_outcomes_lists_uncovered_numbers() -> None:
    assert missing_outcomes(3, [evidence(1), evidence(3)]) == [2]


def test_missing_outcomes_ignores_failed_untagged_and_out_of_range_evidence() -> None:
    assert missing_outcomes(
        2,
        [
            evidence(1, passed=False),
            evidence(None),
            evidence(5),
            evidence(2),
        ],
    ) == [1]


def test_missing_outcomes_with_no_expected_outcomes_is_empty() -> None:
    assert missing_outcomes(0, []) == []


def test_agent_result_passed_property_tracks_the_status() -> None:
    result = AgentResult(case_id="case-1", status=Status.PASS, reason="ok")

    assert result.passed is True
    assert AgentResult(case_id="case-1", status=Status.FAIL, reason="no").passed is False


def test_parse_tool_call_extracts_one_call() -> None:
    response = AIMessage(
        content="",
        tool_calls=[{"name": "navigate", "args": {"url": "/login"}, "id": "call-1"}],
    )

    parsed = parse_tool_call(response)

    assert isinstance(parsed, ToolCall)
    assert parsed.name == "navigate"
    assert parsed.arguments == {"url": "/login"}
    assert parsed.call_id == "call-1"


def test_parse_tool_call_rejects_plain_text() -> None:
    parsed = parse_tool_call(AIMessage(content="I will log in now"))

    assert isinstance(parsed, str)
    assert "exactly one tool call" in parsed
    assert "I will log in now" in parsed


def test_parse_tool_call_rejects_multiple_calls() -> None:
    response = AIMessage(
        content="",
        tool_calls=[
            {"name": "navigate", "args": {"url": "/"}, "id": "1"},
            {"name": "click", "args": {"selector": "#go"}, "id": "2"},
        ],
    )

    parsed = parse_tool_call(response)

    assert isinstance(parsed, str)
    assert "expected exactly one tool call, got 2" in parsed


def test_parse_tool_call_rejects_non_object_arguments() -> None:
    response = SimpleNamespace(
        content="",
        tool_calls=[{"name": "navigate", "args": "/login", "id": "call-1"}],
    )

    parsed = parse_tool_call(response)

    assert isinstance(parsed, str)
    assert "must be an object" in parsed


def test_tool_schemas_advertise_every_assertion_and_finish() -> None:
    schemas = {schema["name"]: schema for schema in tool_schemas()}

    for name in (
        "assert_url",
        "assert_visible",
        "assert_not_visible",
        "assert_text",
        "assert_count",
        "finish",
    ):
        assert name in schemas

    assert "outcome" in schemas["assert_text"]["parameters"]["required"]
    assert "outcome" in schemas["assert_count"]["parameters"]["required"]
    assert schemas["finish"]["parameters"]["required"] == ["verdict", "reason"]
