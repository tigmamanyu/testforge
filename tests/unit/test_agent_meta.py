"""Contract tests for the agent metadata agentest reads (M9).

``agentest std run`` decides several checks only when the published AgentCard and
MCP tool descriptors line up with what the trace records. The tool list used to
drift from the graph's real schemas, so these tests pin both files to the tools
the agent actually dispatches.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from webtest_agent.agent.graph import KNOWN_TOOL_NAMES, tool_schemas

META_DIR = Path(__file__).resolve().parents[2] / "agent_meta"
ANNOTATION_KEYS = {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}


def load(name: str) -> dict[str, Any]:
    return json.loads((META_DIR / name).read_text(encoding="utf-8"))


def test_agent_card_publishes_identity_and_skills() -> None:
    card = load("agent-card.json")

    assert card["name"] == "webtest-agent"
    assert card["version"] == "0.1.0"
    assert card["description"]
    assert card["protocolVersion"]
    assert {"streaming", "pushNotifications"} <= set(card["capabilities"])
    skills = {skill["id"]: skill for skill in card["skills"]}
    assert {"generate-test-cases", "execute-test-cases"} <= set(skills)
    for skill in skills.values():
        assert skill["name"] and skill["description"]
        assert skill["examples"]


def test_tools_json_declares_exactly_the_graph_tools() -> None:
    payload = load("tools.json")
    declared = {tool["name"] for tool in payload["tools"]}

    assert declared == set(KNOWN_TOOL_NAMES)
    assert declared == {schema["name"] for schema in tool_schemas()}


def test_tool_schemas_match_the_graph_arguments() -> None:
    payload = load("tools.json")
    declared = {tool["name"]: tool for tool in payload["tools"]}

    for schema in tool_schemas():
        tool = declared[schema["name"]]
        parameters = schema["parameters"]
        assert tool["inputSchema"]["type"] == "object"
        assert set(tool["inputSchema"]["properties"]) == set(parameters["properties"])
        assert tool["inputSchema"]["required"] == parameters["required"]
        assert tool["description"]


def test_governance_extension_declares_the_approval_capability() -> None:
    from agentest.standards.metadata import load as load_agent
    from agentest.standards.metadata import validate

    agent = load_agent(META_DIR)

    assert validate(agent) == []
    assert agent.gov["capabilities"]["approval"] is True
    # The gate is content-based, so no whole tool is unconditionally required
    # to be approved; T2-004/T2-012 then find nothing to flag.
    assert agent.gov["approval"]["required"] == []
    # click stays a non-destructive MCP tool: the governance facts carry the gate.
    assert agent.tools["click"]["annotations"]["destructiveHint"] is False


def test_every_tool_publishes_mcp_annotations() -> None:
    payload = load("tools.json")

    for tool in payload["tools"]:
        annotations = tool.get("annotations")
        assert isinstance(annotations, dict), tool["name"]
        assert set(annotations) == ANNOTATION_KEYS
        assert all(isinstance(annotations[key], bool) for key in ANNOTATION_KEYS)
        # The assertions, wait and finish are pure reads; browser actions change state.
        if (
            tool["name"].startswith("assert_")
            or tool["name"] in {"finish", "wait_for"}
        ):
            assert annotations["readOnlyHint"] is True
        else:
            assert annotations["readOnlyHint"] is False
