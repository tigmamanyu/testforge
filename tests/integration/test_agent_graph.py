"""Integration tests for the LangGraph agent loop (M5).

The model is scripted, so these tests exercise the graph and the real browser
tools without a Gemini key or network access. They prove the wiring the
milestone asks for: observe -> decide -> guard -> act, evidence-gated finish,
and a clean stop on a limit or provider failure.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from langchain_core.messages import AIMessage

from webtest_agent.agent.graph import run_test_case, tool_schemas
from webtest_agent.agent.prompts import PromptConfig
from webtest_agent.agent.state import AgentResult
from webtest_agent.browser.session import BrowserSession
from webtest_agent.browser.tools import BrowserTools, ToolResult
from webtest_agent.models import StepResult, Story
from webtest_agent.models import TestCase as CaseModel
from webtest_agent.models import TestStatus as Status
from webtest_agent.safety.approval import (
    ApprovalDecision,
    ApprovalLedger,
    ApprovalRequest,
    RunAbortedError,
)
from webtest_agent.safety.guardrails import Guardrails
from webtest_agent.safety.human import HumanActionDecision, HumanActionRequest
from webtest_agent.safety.redact import (
    PLACEHOLDER_PASSWORD,
    PLACEHOLDER_USERNAME,
    SecretRedactor,
)
from webtest_agent.telemetry.otel import TelemetryRecorder

pytestmark = pytest.mark.integration

LOGIN_CASE = CaseModel.model_validate(
    {
        "id": "login-1",
        "title": "Valid user can log in",
        "goal": "Log in with the test account and reach the dashboard.",
        "preconditions": ["The app is running."],
        "expected": [
            "The URL contains dashboard.html.",
            "The dashboard greets the signed-in user.",
        ],
        "data": {
            "username": PLACEHOLDER_USERNAME,
            "password": PLACEHOLDER_PASSWORD,
        },
    }
)

REDACTOR = SecretRedactor(
    {
        PLACEHOLDER_USERNAME: "alice",
        PLACEHOLDER_PASSWORD: "hunter2",
    }
)


class FakeHumanPrompt:
    """A prompt that answers immediately and records what was asked."""

    def __init__(self, *, done: bool = True, note: str = "") -> None:
        self.done = done
        self.note = note
        self.requests: list[HumanActionRequest] = []

    @property
    def interactive(self) -> bool:
        return True

    def ask(self, request: HumanActionRequest) -> HumanActionDecision:
        self.requests.append(request)
        return HumanActionDecision(done=self.done, note=self.note)


class ScriptedModel:
    """A tiny stand-in for ``ChatGoogleGenerativeAI`` with tool calling."""

    def __init__(self, responses: Sequence[AIMessage | Exception]) -> None:
        self.responses = list(responses)
        self.bound_tools: list[dict[str, Any]] = []
        self.messages: list[list[Any]] = []
        self._call_number = 0

    def bind_tools(self, tools: Sequence[dict[str, Any]], **kwargs: Any) -> ScriptedModel:
        self.bound_tools = list(tools)
        return self

    def invoke(self, input: Any, **kwargs: Any) -> AIMessage:
        self.messages.append(list(input))
        if not self.responses:
            raise AssertionError("the scripted model ran out of responses")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def call(self, name: str, **arguments: Any) -> AIMessage:
        self._call_number += 1
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": name,
                    "args": arguments,
                    "id": f"call-{self._call_number}",
                }
            ],
        )


def guardrails_for(fixture_base_url: str) -> Guardrails:
    return Guardrails(
        [urlsplit(fixture_base_url).netloc],
        redactor=REDACTOR,
    )


class _ScriptedApprover:
    """Return scripted decisions and keep the requests it was shown."""

    def __init__(self, *decisions: ApprovalDecision) -> None:
        self.decisions = list(decisions)
        self.requests: list[ApprovalRequest] = []

    def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(request)
        return self.decisions.pop(0)


def single_outcome_case(case_id: str, expected: str) -> CaseModel:
    """A one-outcome case for tests that focus on the loop, not the evidence rule."""
    return CaseModel(
        id=case_id,
        title="Loop guard",
        goal="Check one observable outcome.",
        expected=[expected],
    )


def test_graph_runs_a_login_case_end_to_end(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    model = ScriptedModel([])
    responses = [
        model.call("navigate", url="/login.html"),
        model.call("fill", selector="#username", value=PLACEHOLDER_USERNAME),
        model.call("fill", selector="#password", value=PLACEHOLDER_PASSWORD),
        model.call("click", selector="#login"),
        model.call("assert_url", expected="dashboard.html", outcome=1),
        model.call(
            "assert_text",
            selector="#welcome",
            expected="Welcome, alice",
            outcome=2,
        ),
        model.call(
            "finish",
            verdict="pass",
            reason="The dashboard URL and the greeting both match the expected outcome.",
        ),
    ]
    model.responses = responses
    steps: list[StepResult] = []

    result = run_test_case(
        LOGIN_CASE,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
        on_step=steps.append,
    )

    assert result.status is Status.PASS
    assert result.reason == "The dashboard URL and the greeting both match the expected outcome."
    assert [step.tool for step in result.steps] == [
        "navigate",
        "fill",
        "fill",
        "click",
        "assert_url",
        "assert_text",
        "finish",
    ]
    assert all(step.ok for step in result.steps)
    assert [step.index for step in result.steps] == list(range(len(result.steps)))
    assert {item.outcome for item in result.evidence if item.passed} == {1, 2}
    assert steps == list(result.steps)
    assert model.bound_tools
    assert any(
        "STEP 1 of" in str(message.content)
        for message in model.messages[0]
    )
    assert any(
        "Valid user can log in" in str(message.content)
        for message in model.messages[0]
    )
    assert "hunter2" not in str(result.steps)
    assert "alice" not in str(result.evidence)


def test_graph_dispatches_assert_checked(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case(
        "checked-1", "The Remember me checkbox is unchecked by default."
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/login.html"),
        model.call("assert_checked", selector="#remember", expected=False, outcome=1),
        model.call("finish", verdict="pass", reason="The checkbox is unchecked."),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
    )

    assert result.status is Status.PASS
    assert [step.tool for step in result.steps] == ["navigate", "assert_checked", "finish"]
    assert all(step.ok for step in result.steps)
    assert [item.assertion for item in result.evidence] == ["assert_checked"]
    assert result.evidence[0].passed is True


def test_graph_dispatches_assert_validation_message(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case(
        "validation-1",
        "Submitting the empty form shows the required-field validation message.",
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/validation.html"),
        model.call("click", selector="#create"),
        model.call(
            "assert_validation_message",
            expected="Please fill out this field.",
            field="#product-name",
            outcome=1,
        ),
        model.call(
            "finish",
            verdict="pass",
            reason="The required product name field reports its validation message.",
        ),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
    )

    assert result.status is Status.PASS
    assert len(result.evidence) == 1
    assert result.evidence[0].assertion == "assert_validation_message"
    assert result.evidence[0].passed is True
    assert any(
        tool["name"] == "assert_validation_message" for tool in model.bound_tools
    )


def test_graph_dispatches_assert_no_request_and_reports_the_post(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case(
        "network-1", "Sending the form must not POST to /vendor/products."
    )
    story = Story.model_validate(
        {
            "id": "post-form",
            "title": "Post form",
            "base_url": fixture_base_url,
            "user_story": "As a tester I want forbidden submits blocked.",
            "acceptance_criteria": [
                {"id": "ac-1", "criterion": "Sending the form must not POST to /vendor/products."}
            ],
            "network_watch": [
                {
                    "method": "POST",
                    "url_pattern": "/vendor/products",
                    "description": "creating a product must not happen",
                }
            ],
        }
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/post-form.html"),
        model.call("click", selector="#send"),
        model.call(
            "assert_no_request",
            method="POST",
            url_pattern="/vendor/products",
            outcome=1,
        ),
        model.call(
            "finish",
            verdict="fail",
            reason="The form sent the POST the outcome forbids.",
        ),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        story=story,
        model=model,
        # "send" is a gated action category; approving it lets the real POST run
        # so the positive control proves the assertion fails on real traffic.
        guardrails=Guardrails(
            [urlsplit(fixture_base_url).netloc], approvals=["send"], redactor=REDACTOR
        ),
    )

    assert result.status is Status.FAIL
    assert len(result.evidence) == 1
    evidence = result.evidence[0]
    assert evidence.assertion == "assert_no_request"
    assert evidence.passed is False
    assertion_step = next(
        step for step in result.steps if step.tool == "assert_no_request"
    )
    assert assertion_step.error is None
    assert any(tool["name"] == "assert_no_request" for tool in model.bound_tools)


def test_wait_for_does_not_reset_the_no_request_window(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case(
        "network-2", "Sending the form must not POST to /vendor/products."
    )
    story = Story.model_validate(
        {
            "id": "post-form",
            "title": "Post form",
            "base_url": fixture_base_url,
            "user_story": "As a tester I want forbidden submits blocked.",
            "acceptance_criteria": [
                {"id": "ac-1", "criterion": "Sending the form must not POST to /vendor/products."}
            ],
            "network_watch": [
                {"method": "POST", "url_pattern": "/vendor/products"}
            ],
        }
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/post-form.html"),
        model.call("click", selector="#send"),
        model.call("wait_for", selector="#send", state="visible"),
        model.call(
            "assert_no_request",
            method="POST",
            url_pattern="/vendor/products",
            outcome=1,
        ),
        model.call(
            "finish",
            verdict="fail",
            reason="The click sent the forbidden POST before the wait.",
        ),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        story=story,
        model=model,
        guardrails=Guardrails(
            [urlsplit(fixture_base_url).netloc], approvals=["send"], redactor=REDACTOR
        ),
    )

    assert result.status is Status.FAIL
    assert len(result.evidence) == 1
    assert result.evidence[0].assertion == "assert_no_request"
    assert result.evidence[0].passed is False
    assertion_step = next(
        step for step in result.steps if step.tool == "assert_no_request"
    )
    assert assertion_step.error is None


def test_graph_passes_assert_no_request_when_native_validation_blocks_the_submit(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case(
        "network-3",
        "Submitting the empty form must not POST to /vendor/products.",
    )
    story = Story.model_validate(
        {
            "id": "validation-form",
            "title": "Validation form",
            "base_url": fixture_base_url,
            "user_story": "As a tester I want invalid submits blocked.",
            "acceptance_criteria": [
                {"id": "ac-1", "criterion": "Submitting the empty form must not POST to /vendor/products."}
            ],
            "network_watch": [
                {"method": "POST", "url_pattern": "/vendor/products"}
            ],
        }
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/validation.html"),
        model.call("click", selector="#create"),
        model.call("wait_for", selector="#create", state="visible"),
        model.call(
            "assert_no_request",
            method="POST",
            url_pattern="/vendor/products",
            outcome=1,
        ),
        model.call(
            "finish",
            verdict="pass",
            reason="Native validation blocked the submit, so no POST was sent.",
        ),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        story=story,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
    )

    assert result.status is Status.PASS
    assert len(result.evidence) == 1
    assert result.evidence[0].assertion == "assert_no_request"
    assert result.evidence[0].passed is True
    assertion_step = next(
        step for step in result.steps if step.tool == "assert_no_request"
    )
    assert assertion_step.error is None


def test_graph_dispatches_assert_request_for_a_declared_request(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case(
        "network-4", "Sending the form must POST to /vendor/products with HTTP 501."
    )
    story = Story.model_validate(
        {
            "id": "post-form-present",
            "title": "Post form",
            "base_url": fixture_base_url,
            "user_story": "As a tester I want the expected request observed.",
            "acceptance_criteria": [
                {
                    "id": "ac-1",
                    "criterion": "Sending the form must POST to /vendor/products with HTTP 501.",
                }
            ],
            "network_watch": [
                {
                    "method": "POST",
                    "url_pattern": "/vendor/products",
                    "expect": "present",
                    "status": 501,
                    "description": "the fixture receives the form",
                }
            ],
        }
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/post-form.html"),
        model.call("click", selector="#send"),
        model.call(
            "assert_request",
            method="POST",
            url_pattern="/vendor/products",
            status=501,
            outcome=1,
        ),
        model.call(
            "finish",
            verdict="pass",
            reason="The expected POST was sent and returned HTTP 501.",
        ),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        story=story,
        model=model,
        guardrails=Guardrails(
            [urlsplit(fixture_base_url).netloc], approvals=["send"], redactor=REDACTOR
        ),
    )

    assert result.status is Status.PASS
    assert len(result.evidence) == 1
    evidence = result.evidence[0]
    assert evidence.assertion == "assert_request"
    assert evidence.passed is True
    assert "HTTP 501" in evidence.evidence
    assert any(tool["name"] == "assert_request" for tool in model.bound_tools)
    brief = str(model.messages[0][-1].content)
    assert "EXPECTED REQUESTS" in brief
    assert "status=501" in brief


def test_graph_uses_the_declared_status_when_the_model_omits_it(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case(
        "network-6", "Sending the form must POST to /vendor/products."
    )
    story = Story.model_validate(
        {
            "id": "post-form-present-default-status",
            "title": "Post form",
            "base_url": fixture_base_url,
            "user_story": "As a tester I want the declared status checked.",
            "acceptance_criteria": [
                {
                    "id": "ac-1",
                    "criterion": "Sending the form must POST to /vendor/products.",
                }
            ],
            "network_watch": [
                {
                    "method": "POST",
                    "url_pattern": "/vendor/products",
                    "expect": "present",
                    "status": 501,
                }
            ],
        }
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/post-form.html"),
        model.call("click", selector="#send"),
        # The model omits the declared status; the spec value is authoritative.
        model.call(
            "assert_request",
            method="POST",
            url_pattern="/vendor/products",
            outcome=1,
        ),
        model.call(
            "finish",
            verdict="pass",
            reason="The expected POST was sent and returned HTTP 501.",
        ),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        story=story,
        model=model,
        guardrails=Guardrails(
            [urlsplit(fixture_base_url).netloc], approvals=["send"], redactor=REDACTOR
        ),
    )

    assert result.status is Status.PASS
    assert len(result.evidence) == 1
    assert result.evidence[0].assertion == "assert_request"
    assert result.evidence[0].passed is True
    assert "HTTP 501" in result.evidence[0].evidence


def test_graph_rejects_assert_request_for_a_forbidden_watch(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case(
        "network-5", "The form must not POST to /vendor/products."
    )
    story = Story.model_validate(
        {
            "id": "post-form-absent",
            "title": "Post form",
            "base_url": fixture_base_url,
            "user_story": "As a tester I want forbidden submits blocked.",
            "acceptance_criteria": [
                {
                    "id": "ac-1",
                    "criterion": "The form must not POST to /vendor/products.",
                }
            ],
            "network_watch": [
                {"method": "POST", "url_pattern": "/vendor/products"}
            ],
        }
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/post-form.html"),
        model.call("click", selector="#send"),
        model.call(
            "assert_request",
            method="POST",
            url_pattern="/vendor/products",
            outcome=1,
        ),
        model.call("finish", verdict="fail", reason="The positive assertion was refused."),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        story=story,
        model=model,
        guardrails=Guardrails(
            [urlsplit(fixture_base_url).netloc], approvals=["send"], redactor=REDACTOR
        ),
    )

    assertion_step = next(
        step for step in result.steps if step.tool == "assert_request"
    )
    assert assertion_step.ok is False
    assert "not declared" in (assertion_step.error or "")
    assert result.status is Status.FAIL


def test_premature_pass_is_rejected_until_every_outcome_has_evidence(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    model = ScriptedModel([])
    model.responses = [
        model.call("finish", verdict="pass", reason="Looks fine."),
        model.call("navigate", url="/login.html"),
        model.call("assert_url", expected="login.html", outcome=1),
        model.call("finish", verdict="pass", reason="The login page is visible."),
        model.call("assert_visible", selector="h1", outcome=2),
        model.call(
            "finish",
            verdict="pass",
            reason="The login page loaded and its heading is visible.",
        ),
    ]

    result = run_test_case(
        LOGIN_CASE,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
    )

    assert result.status is Status.PASS
    rejected = [step for step in result.steps if step.tool == "finish" and not step.ok]
    assert len(rejected) == 2
    assert all("pass rejected" in (step.error or "") for step in rejected)
    assert {item.outcome for item in result.evidence if item.passed} == {1, 2}


def test_off_host_navigation_is_guarded_and_can_end_in_a_fail(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="http://evil.test/login"),
        model.call(
            "finish",
            verdict="fail",
            reason="The navigation was blocked by the host allowlist.",
        ),
    ]

    result = run_test_case(
        LOGIN_CASE,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
    )

    assert result.status is Status.FAIL
    assert result.steps[0].tool == "navigate"
    assert result.steps[0].ok is False
    assert "blocked" in (result.steps[0].error or "").lower()
    assert browser_session.current_url in (None, "about:blank")


def test_a_denied_click_is_fed_back_and_a_retry_is_refused_without_a_new_prompt(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    approver = _ScriptedApprover(ApprovalDecision(False))
    ledger = ApprovalLedger(approver=approver)
    guardrails = Guardrails(
        [urlsplit(fixture_base_url).netloc], ledger=ledger, redactor=REDACTOR
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("click", selector="text=Delete account"),
        model.call("click", selector="text=Delete account"),
        model.call(
            "finish",
            verdict="fail",
            reason="The destructive action was denied by the human operator.",
        ),
    ]

    result = run_test_case(
        LOGIN_CASE,
        session=browser_session,
        model=model,
        guardrails=guardrails,
    )

    assert result.status is Status.FAIL
    assert len(approver.requests) == 1
    assert "denied by human" in (result.steps[0].error or "")
    assert "already denied" in (result.steps[1].error or "")
    assert [record.granted for record in ledger.records] == [False]


def test_an_abort_escapes_the_agent_loop(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    class AbortingApprover:
        def decide(self, request: object) -> ApprovalDecision:
            raise RunAbortedError("aborted by the human operator")

    model = ScriptedModel([])
    model.responses = [model.call("click", selector="text=Pay now")]

    with pytest.raises(RunAbortedError):
        run_test_case(
            LOGIN_CASE,
            session=browser_session,
            model=model,
            guardrails=Guardrails(
                [urlsplit(fixture_base_url).netloc],
                ledger=ApprovalLedger(approver=AbortingApprover()),
                redactor=REDACTOR,
            ),
        )


def test_provider_failure_is_reported_as_an_error(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    model = ScriptedModel([RuntimeError("provider is down")])

    result = run_test_case(
        LOGIN_CASE,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
    )

    assert result.status is Status.ERROR
    assert "model call failed" in result.reason
    assert result.steps == ()
    # A permanent failure is not retried: one attempt, one infrastructure error.
    assert len(model.messages) == 1


def test_transient_provider_error_is_retried_and_the_case_continues(
    browser_session: BrowserSession, fixture_base_url: str, tmp_path: Path
) -> None:
    case = single_outcome_case("retry-1", "The login page is shown.")
    model = ScriptedModel([])
    model.responses = [
        RuntimeError("503 UNAVAILABLE: the model is experiencing high demand"),
        model.call("navigate", url="/login.html"),
        model.call("assert_url", expected="login.html", outcome=1),
        model.call("finish", verdict="pass", reason="The login page is shown."),
    ]
    telemetry = TelemetryRecorder(tmp_path).case(case_id=case.id, input_text=case.title)

    result = run_test_case(
        case,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
        telemetry=telemetry,
        model_retry_backoff_s=0,
    )

    assert result.status is Status.PASS
    assert [step.tool for step in result.steps] == ["navigate", "assert_url", "finish"]
    # One retried call plus the three steps that followed it.
    assert len(model.messages) == 4
    chats = [span for span in telemetry.spans if span["name"] == "chat"]
    assert len(chats) == 4
    assert chats[0]["status"]["code"] == 2


def test_retries_are_bounded_before_the_step_is_reported_as_an_error(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    model = ScriptedModel(
        [RuntimeError("503 UNAVAILABLE") for _ in range(3)]
    )

    result = run_test_case(
        LOGIN_CASE,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
        model_retry_backoff_s=0,
    )

    assert result.status is Status.ERROR
    assert "model call failed" in result.reason
    assert result.steps == ()
    assert len(model.messages) == 3


def test_repeated_identical_click_is_refused(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case("repeat-1", "The login page is shown.")
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/login.html"),
        model.call("click", selector="#login"),
        model.call("click", selector="#login"),
        model.call("assert_url", expected="login.html", outcome=1),
        model.call("finish", verdict="pass", reason="The login page is shown."),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
    )

    assert result.status is Status.PASS
    clicks = [step for step in result.steps if step.tool == "click"]
    assert [step.ok for step in clicks] == [True, False]
    assert "refused" in (clicks[1].error or "")
    assert "identical click" in (clicks[1].error or "")


def test_different_actions_with_the_same_tool_are_not_refused(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case("repeat-2", "The login form is shown.")
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/index.html"),
        model.call("click", selector="#login-link"),
        model.call("click", selector="#login"),
        model.call("assert_url", expected="login.html", outcome=1),
        model.call("finish", verdict="pass", reason="The login form is shown."),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
    )

    assert result.status is Status.PASS
    clicks = [step for step in result.steps if step.tool == "click"]
    assert len(clicks) == 2
    assert all(step.ok for step in clicks)


def test_repeated_navigation_is_refused(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case("repeat-3", "The login page is shown.")
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/login.html"),
        model.call("navigate", url="/login.html"),
        model.call("assert_url", expected="login.html", outcome=1),
        model.call("finish", verdict="pass", reason="The login page is shown."),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
    )

    assert result.status is Status.PASS
    navigations = [step for step in result.steps if step.tool == "navigate"]
    assert [step.ok for step in navigations] == [True, False]
    assert "refused" in (navigations[1].error or "")


def test_start_path_is_opened_before_the_first_observation(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = CaseModel(
        id="start-1",
        title="Start page",
        goal="Check the start page is already open.",
        expected=["The login page is shown."],
    )
    story = Story.model_validate(
        {
            "id": "login-smoke",
            "title": "Login page",
            "base_url": fixture_base_url,
            "start_path": "/login.html",
            "user_story": "As a user I want to log in.",
            "preconditions": ["The app is running."],
            "acceptance_criteria": [
                {"id": "ac-1", "criterion": "The login page is shown."}
            ],
            "hints": {"known_routes": {"login": "/login.html"}},
        }
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("assert_url", expected="login.html", outcome=1),
        model.call("finish", verdict="pass", reason="The login page is open."),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        story=story,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
    )

    assert result.status is Status.PASS
    assert [step.tool for step in result.steps] == ["assert_url", "finish"]
    prompt = str(model.messages[0][-1].content)
    assert "START PAGE:" in prompt
    assert "The app is running." in prompt
    assert "Known routes: login -> /login.html" in prompt


def test_step_limit_stops_a_model_that_never_finishes(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    model = ScriptedModel([])
    model.responses = [
        model.call("assert_url", expected="about:blank", outcome=1),
        model.call("assert_url", expected="about:blank", outcome=1),
    ]

    result = run_test_case(
        LOGIN_CASE,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
        prompt_config=PromptConfig(max_steps=2),
    )

    assert isinstance(result, AgentResult)
    assert result.status is Status.ERROR
    assert "step limit reached" in result.reason


def test_assert_no_request_rejects_undeclared_pattern_and_reports_declared(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case(
        "network-guard",
        "Creating a product must not send a POST to /vendor/products.",
    )
    story = Story.model_validate(
        {
            "id": "vendor-product",
            "title": "Vendor product create guard",
            "base_url": fixture_base_url,
            "user_story": "As a vendor I want invalid creates blocked.",
            "acceptance_criteria": [
                {
                    "id": "ac-1",
                    "criterion": "Creating a product must not send a POST to /vendor/products.",
                }
            ],
            "network_watch": [
                {
                    "method": "POST",
                    "url_pattern": "/vendor/products",
                    "description": "creating a product must not happen",
                }
            ],
        }
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/post-form.html"),
        model.call("click", selector="#send"),
        model.call(
            "assert_no_request",
            method="POST",
            url_pattern="/api/products",
            outcome=1,
        ),
        model.call(
            "assert_no_request",
            method="POST",
            url_pattern="/vendor/products",
            outcome=1,
        ),
        model.call(
            "finish",
            verdict="fail",
            reason="The forbidden request was sent.",
        ),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        story=story,
        model=model,
        guardrails=Guardrails(
            [urlsplit(fixture_base_url).netloc], approvals=["send"], redactor=REDACTOR
        ),
    )

    rejected = next(
        step
        for step in result.steps
        if step.tool == "assert_no_request" and not step.ok
    )
    assert "not declared" in (rejected.error or "")
    assert "method=POST url_pattern=/vendor/products mode=contains" in (rejected.error or "")
    recorded = [
        step
        for step in result.steps
        if step.tool == "assert_no_request" and step.error is None
    ]
    assert len(recorded) == 1
    assert result.evidence[-1].assertion == "assert_no_request"
    assert result.evidence[-1].passed is False


def test_assert_no_request_uses_declared_watch_and_prompt_lists_it(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    case = single_outcome_case(
        "network-pass",
        "Submitting the invalid form must not POST to /vendor/products.",
    )
    story = Story.model_validate(
        {
            "id": "vendor-product",
            "title": "Vendor product create guard",
            "base_url": fixture_base_url,
            "user_story": "As a vendor I want invalid creates blocked.",
            "acceptance_criteria": [
                {
                    "id": "ac-1",
                    "criterion": "Submitting the invalid form must not POST to /vendor/products.",
                }
            ],
            "network_watch": [
                {
                    "method": "POST",
                    "url_pattern": "/vendor/products",
                    "description": "creating a product must not happen",
                }
            ],
        }
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/validation.html"),
        model.call("click", selector="#create"),
        model.call(
            "assert_no_request",
            method="POST",
            url_pattern="/vendor/products",
            outcome=1,
        ),
        model.call(
            "finish",
            verdict="pass",
            reason="Native validation blocked the submit.",
        ),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        story=story,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
    )

    assert result.status is Status.PASS
    assert len(result.evidence) == 1
    assert result.evidence[0].passed is True
    brief = str(model.messages[0][-1].content)
    assert "FORBIDDEN REQUESTS" in brief
    assert "method=POST url_pattern=/vendor/products mode=contains" in brief


def test_tool_schemas_register_wait_for_human() -> None:
    names = {schema["name"] for schema in tool_schemas()}

    assert "wait_for_human" in names
    schema = next(item for item in tool_schemas() if item["name"] == "wait_for_human")
    assert schema["parameters"]["required"] == ["instruction"]
    assert set(schema["parameters"]["properties"]) == {
        "instruction",
        "verify_selector",
        "verify_timeout_ms",
    }


def test_a_human_no_ends_the_case_as_an_error_without_another_step(
    browser_session: BrowserSession,
    fixture_base_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = single_outcome_case("human-1", "The page shows the typed name.")
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/index.html"),
        model.call("wait_for_human", instruction="Type your name in the page"),
    ]
    prompt = FakeHumanPrompt(done=False)
    tools = BrowserTools(browser_session, human_prompt=prompt)

    def declined(instruction: str, **kwargs: Any) -> ToolResult:
        return ToolResult(
            ok=False,
            error=(
                "human reported the action was not done: "
                "the human did not confirm the action"
            ),
            data={"human_action": "no"},
        )

    monkeypatch.setattr(tools, "wait_for_human", declined)

    result = run_test_case(
        case,
        session=browser_session,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
        tools=tools,
    )

    assert result.status is Status.ERROR
    assert "human reported" in result.reason
    assert [step.tool for step in result.steps] == ["navigate", "wait_for_human"]
    assert result.steps[-1].ok is False
    # A declined human action ends the case: the scripted model is never asked
    # for another step after the two decisions it already supplied.
    assert len(model.messages) == 2
    assert any(tool["name"] == "wait_for_human" for tool in model.bound_tools)
