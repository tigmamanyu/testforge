"""Unit tests for the interactive approval prompt (HITL add-on module).

The prompt is driven through an injected ``ask`` callable, so no test needs a
real terminal. The live panel is a fake that records pause/resume calls.
"""

from __future__ import annotations

from io import StringIO

import pytest
from rich.console import Console

from webtest_agent.models import ApprovalScope, ApprovalSource
from webtest_agent.reporting.approval_prompt import ConsoleApprover
from webtest_agent.safety.approval import ApprovalRequest, RunAbortedError
from webtest_agent.safety.redact import PLACEHOLDER_PASSWORD, SecretRedactor


def request_for(**overrides: object) -> ApprovalRequest:
    values: dict[str, object] = {
        "case_id": "case-a",
        "step": 3,
        "tool": "click",
        "label": "pay",
        "summary": "click selector='text=Place order'",
        "arguments": {"selector": "text=Place order"},
        "matched_text": "click text=Place order",
    }
    values.update(overrides)
    return ApprovalRequest(**values)  # type: ignore[arg-type]


def approver_for(answer: str | None, *, live: object | None = None) -> ConsoleApprover:
    def ask(menu: str, default: str) -> str:
        if answer is None:
            raise EOFError
        return answer

    return ConsoleApprover(
        console=Console(file=StringIO(), force_terminal=False),
        live=live,  # type: ignore[arg-type]
        interactive=True,
        ask=ask,
    )


class FakeLive:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def pause_live(self) -> None:
        self.calls.append("pause")

    def resume_live(self) -> None:
        self.calls.append("resume")


def test_a_non_interactive_approver_denies_without_reading_input() -> None:
    approver = ConsoleApprover(
        console=Console(file=StringIO(), force_terminal=False),
        interactive=False,
    )

    decision = approver.decide(request_for())

    assert decision.granted is False
    assert decision.source is ApprovalSource.NON_INTERACTIVE
    assert decision.scope is None


def test_a_non_terminal_console_defaults_to_deny() -> None:
    approver = ConsoleApprover(
        console=Console(file=StringIO(), force_terminal=False),
        interactive=None,
    )

    assert approver.decide(request_for()).granted is False


@pytest.mark.parametrize(
    ("answer", "scope"),
    [("o", ApprovalScope.ONCE), ("c", ApprovalScope.CASE), ("r", ApprovalScope.RUN)],
)
def test_an_explicit_choice_grants_the_matching_scope(
    answer: str, scope: ApprovalScope
) -> None:
    decision = approver_for(answer).decide(request_for())

    assert decision.granted is True
    assert decision.scope is scope
    assert decision.approver == "human:cli"
    assert decision.source is ApprovalSource.PROMPT


@pytest.mark.parametrize("answer", ["d", "", "x", "y"])
def test_an_ambiguous_or_missing_answer_denies(answer: str) -> None:
    decision = approver_for(answer).decide(request_for())

    assert decision.granted is False
    assert decision.scope is None


def test_end_of_input_denies() -> None:
    decision = approver_for(None).decide(request_for())

    assert decision.granted is False


def test_abort_raises_and_still_restores_the_live_panel() -> None:
    live = FakeLive()

    with pytest.raises(RunAbortedError):
        approver_for("a", live=live).decide(request_for())

    assert live.calls == ["pause", "resume"]


def test_the_live_panel_is_paused_around_the_question() -> None:
    live = FakeLive()

    approver_for("d", live=live).decide(request_for())

    assert live.calls == ["pause", "resume"]


def test_end_of_input_resumes_the_live_panel() -> None:
    live = FakeLive()

    approver_for(None, live=live).decide(request_for())

    assert live.calls == ["pause", "resume"]


def test_the_rendered_question_shows_the_redacted_request() -> None:
    output = StringIO()
    redactor = SecretRedactor({PLACEHOLDER_PASSWORD: "hunter2"})
    approver = ConsoleApprover(
        console=Console(file=output, force_terminal=False),
        redactor=redactor,
        interactive=True,
        ask=lambda menu, default: "d",
    )
    request = request_for(
        arguments={"selector": "text=Place order hunter2"},
        summary="click selector='text=Place order hunter2'",
        matched_text="click text=Place order hunter2",
    )

    approver.decide(request)

    rendered = output.getvalue()
    assert "case-a" in rendered
    assert "step 3" in rendered
    assert "click" in rendered
    assert "pay" in rendered
    assert "Place order" in rendered
    assert "hunter2" not in rendered
    assert PLACEHOLDER_PASSWORD in rendered
