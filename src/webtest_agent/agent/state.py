"""LangGraph state and result types for the single-test-case agent (M5).

The graph is deliberately small: it keeps only what the next decision needs
(the latest observation, a compact history and the assertion evidence), plus a
counter so a misbehaving model cannot loop forever. Browser objects and the LLM
live in the compiled graph's closures, not in the state, which keeps the state
cheap and easy to inspect in tests.

:func:`missing_outcomes` is the evidence rule from PLAN.md §6/M5 in one place:
a ``pass`` verdict is only allowed when every numbered expected outcome has at
least one passing assertion tagged with its number.
"""

from __future__ import annotations

import json
import operator
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from webtest_agent.agent.prompts import StepNote
from webtest_agent.models import StepResult, TestStatus


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One tool call chosen by the model for this step."""

    name: str
    arguments: dict[str, Any]
    call_id: str | None = None


def action_signature(call: ToolCall) -> str:
    """Return a stable key for one page action, ignoring its transport id.

    The signature answers "is this the same action as before?" for the repeat
    guard: two calls with the same tool and the same arguments collapse to one
    key regardless of argument order or ``call_id``.
    """
    arguments = json.dumps(
        call.arguments,
        sort_keys=True,
        ensure_ascii=False,
        default=str,
        separators=(",", ":"),
    )
    return f"{call.name}:{arguments}"


@dataclass(frozen=True, slots=True)
class Evidence:
    """A deterministic assertion result, tagged to an expected outcome.

    ``outcome`` is the 1-based number of the expected outcome the assertion
    proves. The graph requires the tag, so an untagged or out-of-range
    assertion cannot accidentally satisfy the evidence rule.
    """

    assertion: str
    passed: bool
    outcome: int | None
    evidence: str
    url: str | None = None


@dataclass(frozen=True, slots=True)
class AgentResult:
    """The outcome of one test case run by the agent graph.

    This is the *app* verdict for the case. A limit reached before a verdict is
    reported as ``ERROR`` rather than as a failing application.
    """

    case_id: str
    status: TestStatus
    reason: str
    steps: tuple[StepResult, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    duration_ms: int | None = None

    @property
    def passed(self) -> bool:
        return self.status is TestStatus.PASS


class AgentState(TypedDict, total=False):
    """State passed between graph nodes.

    ``history``, ``evidence``, ``steps`` and ``executed_actions`` are
    append-only channels: each node returns only the new entry and LangGraph
    concatenates it. Everything else is a scalar that the latest node wins.

    ``executed_actions`` holds the :func:`action_signature` of every
    non-idempotent page action that actually ran. The guard consults it so an
    identical ``navigate``/``click``/``press_key`` cannot be replayed within one
    test case.
    """

    case_id: str
    expected: list[str]
    case_prompt: str
    turn: int
    observation_text: str
    pending: ToolCall | None
    history: Annotated[list[StepNote], operator.add]
    evidence: Annotated[list[Evidence], operator.add]
    steps: Annotated[list[StepResult], operator.add]
    executed_actions: Annotated[list[str], operator.add]
    finish_rejections: int
    done: bool
    status: TestStatus | None
    reason: str | None
    error: str | None


def missing_outcomes(expected_count: int, evidence: Sequence[Evidence]) -> list[int]:
    """Return the 1-based expected outcomes with no passing assertion.

    More than one assertion may prove the same outcome; only one is needed.
    Failed assertions and tags outside ``1..expected_count`` never count.
    """
    if expected_count <= 0:
        return []
    covered = {
        item.outcome
        for item in evidence
        if item.passed and item.outcome is not None and 1 <= item.outcome <= expected_count
    }
    return [index for index in range(1, expected_count + 1) if index not in covered]
