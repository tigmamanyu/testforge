"""Unit tests for the HITL approval ledger and its guardrail hook.

Everything here runs with a scripted approver and a fake clock: no terminal, no
browser and no model. The tests pin the three promises the module makes -- fail
closed, one prompt per call even though two guard paths check it, and no secret
in a request or a record.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from webtest_agent.models import (
    ApprovalRecord,
    ApprovalScope,
    ApprovalSource,
)
from webtest_agent.safety.approval import (
    APPROVAL_POLICY_VERSION,
    NON_INTERACTIVE_APPROVER,
    ApprovalDecision,
    ApprovalLedger,
    ApprovalRequest,
    DenyingApprover,
    RunAbortedError,
)
from webtest_agent.safety.guardrails import (
    ActionDeniedError,
    BlockedActionError,
    Guardrails,
)
from webtest_agent.safety.redact import PLACEHOLDER_PASSWORD, SecretRedactor


class ScriptedApprover:
    """Return pre-scripted decisions and keep the requests it was shown."""

    def __init__(self, *decisions: ApprovalDecision) -> None:
        self.decisions = list(decisions)
        self.requests: list[ApprovalRequest] = []

    def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(request)
        if not self.decisions:
            raise AssertionError("unexpected approval request")
        return self.decisions.pop(0)


def ledger_for(
    *,
    approver: object | None = None,
    approvals: tuple[str, ...] = (),
    records: list[ApprovalRecord] | None = None,
) -> ApprovalLedger:
    return ApprovalLedger(
        approver=approver,  # type: ignore[arg-type]
        approvals=approvals,
        on_record=records.append if records is not None else None,
    )


def test_without_a_ledger_a_blocked_action_still_fails_closed() -> None:
    guardrails = Guardrails(["localhost"])

    with pytest.raises(BlockedActionError) as excinfo:
        guardrails.check_tool_call("click", {"selector": "text=Place order"})

    assert "blocked 'pay' action in 'click'" in str(excinfo.value)
    assert guardrails.ledger is None


def test_a_once_approval_prompts_once_per_call_and_asks_again_next_step() -> None:
    approver = ScriptedApprover(
        ApprovalDecision(True, ApprovalScope.ONCE),
        ApprovalDecision(True, ApprovalScope.ONCE),
    )
    records: list[ApprovalRecord] = []
    guardrails = Guardrails(
        ["localhost"], ledger=ledger_for(approver=approver, records=records)
    )

    guardrails.check_tool_call("click", {"selector": "text=Place order"})
    # The browser tool checks the same call again with the element label.
    guardrails.check_action("click", {"selector": "#action", "label": "Place order"})

    assert len(approver.requests) == 1
    assert len(records) == 1

    guardrails.check_tool_call("click", {"selector": "text=Place order"})

    assert len(approver.requests) == 2
    assert [record.scope for record in records] == [
        ApprovalScope.ONCE,
        ApprovalScope.ONCE,
    ]


def test_a_case_approval_expires_with_the_case() -> None:
    approver = ScriptedApprover(
        ApprovalDecision(True, ApprovalScope.CASE),
        ApprovalDecision(False),
    )
    ledger = ledger_for(approver=approver)
    guardrails = Guardrails(["localhost"], ledger=ledger)

    ledger.begin_case("case-a")
    guardrails.check_tool_call("click", {"selector": "text=Pay now"})
    guardrails.check_tool_call("click", {"selector": "text=Pay now"})
    assert len(approver.requests) == 1

    ledger.begin_case("case-b")
    with pytest.raises(ActionDeniedError):
        guardrails.check_tool_call("click", {"selector": "text=Pay now"})
    assert len(approver.requests) == 2


def test_a_run_approval_survives_cases_but_not_a_different_category() -> None:
    approver = ScriptedApprover(
        ApprovalDecision(True, ApprovalScope.RUN),
        ApprovalDecision(False),
    )
    ledger = ledger_for(approver=approver)
    guardrails = Guardrails(["localhost"], ledger=ledger)

    ledger.begin_case("case-a")
    guardrails.check_tool_call("click", {"selector": "text=Pay now"})
    ledger.begin_case("case-b")
    guardrails.check_tool_call("navigate", {"url": "http://localhost/payment"})
    assert len(approver.requests) == 1

    with pytest.raises(ActionDeniedError):
        guardrails.check_tool_call("click", {"selector": "text=Delete account"})
    assert len(approver.requests) == 2


def test_a_denial_raises_the_structured_error_and_is_recorded() -> None:
    records: list[ApprovalRecord] = []
    guardrails = Guardrails(
        ["localhost"], ledger=ledger_for(records=records)
    )

    with pytest.raises(ActionDeniedError) as excinfo:
        guardrails.check_tool_call("click", {"selector": "text=Place order"})

    assert "denied by human" in str(excinfo.value)
    assert "Do not retry it" in str(excinfo.value)
    record = records[0]
    assert record.granted is False
    assert record.scope is None
    assert record.source is ApprovalSource.NON_INTERACTIVE
    assert record.approver == "system:no-approver"
    assert record.policy_version == APPROVAL_POLICY_VERSION
    assert record.target


def test_preapproval_runs_without_a_prompt_and_records_one_decision() -> None:
    records: list[ApprovalRecord] = []
    guardrails = Guardrails(
        ["localhost"], ledger=ledger_for(approvals=("pay",), records=records)
    )

    guardrails.check_tool_call(
        "navigate", {"url": "http://localhost/checkout/payment"}
    )
    guardrails.check_tool_call("click", {"selector": "text=Place order"})

    assert len(records) == 1
    record = records[0]
    assert record.granted is True
    assert record.scope is ApprovalScope.RUN
    assert record.source is ApprovalSource.PREAPPROVAL
    assert record.approver == "human:cli-flag"


def test_the_denying_approver_refuses_with_a_structured_reason() -> None:
    ledger = ledger_for(approver=DenyingApprover("CI is not allowed to approve"))
    guardrails = Guardrails(["localhost"], ledger=ledger)

    with pytest.raises(ActionDeniedError):
        guardrails.check_tool_call("click", {"selector": "text=Pay now"})

    record = ledger.records[0]
    assert record.approver == NON_INTERACTIVE_APPROVER
    assert record.reason == "CI is not allowed to approve"


def test_waiting_for_a_human_is_excluded_from_the_run_timeout() -> None:
    now = [0.0]

    class SlowApprover:
        def decide(self, request: ApprovalRequest) -> ApprovalDecision:
            now[0] += 30.0
            return ApprovalDecision(True, ApprovalScope.ONCE)

    guardrails = Guardrails(
        ["localhost"],
        run_timeout_s=10.0,
        clock=lambda: now[0],
        ledger=ledger_for(approver=SlowApprover()),
    )
    guardrails.start()

    guardrails.check_tool_call("click", {"selector": "text=Pay now"})

    assert guardrails.elapsed_s() == 0.0
    guardrails.check_time()  # does not raise
    assert guardrails.steps_taken == 1


def test_a_secret_never_reaches_the_request_or_the_record() -> None:
    redactor = SecretRedactor({PLACEHOLDER_PASSWORD: "hunter2"})
    approver = ScriptedApprover(ApprovalDecision(False))
    records: list[ApprovalRecord] = []
    guardrails = Guardrails(
        ["localhost"],
        redactor=redactor,
        ledger=ledger_for(approver=approver, records=records),
    )

    with pytest.raises(ActionDeniedError):
        guardrails.check_tool_call("click", {"selector": "text=Pay hunter2"})

    request = approver.requests[0]
    assert "hunter2" not in json.dumps(request.arguments)
    assert "hunter2" not in request.summary
    assert "hunter2" not in request.matched_text
    assert PLACEHOLDER_PASSWORD in request.matched_text
    dumped = records[0].model_dump(mode="json")
    assert "hunter2" not in json.dumps(dumped)
    assert PLACEHOLDER_PASSWORD in dumped["target"]


def test_a_model_supplied_approval_argument_is_ignored() -> None:
    approver = ScriptedApprover(ApprovalDecision(False))
    guardrails = Guardrails(
        ["localhost"], ledger=ledger_for(approver=approver)
    )

    with pytest.raises(ActionDeniedError):
        guardrails.check_tool_call(
            "click",
            {
                "selector": "text=Pay now",
                "approve": True,
                "approved": ["pay"],
                "scope": "run",
            },
        )

    assert len(approver.requests) == 1
    assert guardrails.ledger is not None
    assert guardrails.ledger.approved("pay") is False


def test_a_broken_prompt_is_a_denial_not_an_approval() -> None:
    class BrokenApprover:
        def decide(self, request: ApprovalRequest) -> ApprovalDecision:
            raise RuntimeError("terminal exploded")

    ledger = ledger_for(approver=BrokenApprover())
    guardrails = Guardrails(["localhost"], ledger=ledger)

    with pytest.raises(ActionDeniedError):
        guardrails.check_tool_call("click", {"selector": "text=Pay now"})

    record = ledger.records[0]
    assert record.granted is False
    assert "approval prompt failed (RuntimeError)" in record.reason
    assert ledger.approved("pay") is False


def test_an_abort_stops_the_prompt_and_is_recorded_as_a_denial() -> None:
    class AbortingApprover:
        def decide(self, request: ApprovalRequest) -> ApprovalDecision:
            raise RunAbortedError("stop")

    ledger = ledger_for(approver=AbortingApprover())
    guardrails = Guardrails(["localhost"], ledger=ledger)

    with pytest.raises(RunAbortedError):
        guardrails.check_tool_call("click", {"selector": "text=Pay now"})

    record = ledger.records[0]
    assert record.granted is False
    assert "aborted" in record.reason


def test_a_granted_record_needs_a_scope_and_a_denial_cannot_have_one() -> None:
    base = {
        "case_id": "case-a",
        "step": 1,
        "tool": "click",
        "label": "pay",
        "granted": True,
        "source": "prompt",
        "policy_version": APPROVAL_POLICY_VERSION,
        "target": "click text=Pay now",
    }

    with pytest.raises(ValidationError):
        ApprovalRecord(**base)

    with pytest.raises(ValidationError):
        ApprovalRecord(**{**base, "granted": False, "scope": "once"})

    assert ApprovalRecord(**{**base, "scope": "case"}).scope is ApprovalScope.CASE
