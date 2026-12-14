from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from langchain_core.messages import AIMessage

from webtest_agent.agent.graph import run_test_case
from webtest_agent.browser.session import BrowserSession
from webtest_agent.models import TestCase as CaseModel
from webtest_agent.models import TestStatus as Status
from webtest_agent.safety.guardrails import Guardrails
from webtest_agent.safety.redact import (
    PLACEHOLDER_PASSWORD,
    PLACEHOLDER_USERNAME,
    SecretRedactor,
)
from webtest_agent.spec_loader import load_spec

pytestmark = pytest.mark.integration
SPEC_PATH = (
    Path(__file__).resolve().parents[2] / "specs" / "vendor_product_required_fields.yaml"
)
REDACTOR = SecretRedactor({PLACEHOLDER_USERNAME: "alice", PLACEHOLDER_PASSWORD: "hunter2"})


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


def vendor_story(fixture_base_url: str):
    story = load_spec(SPEC_PATH, env={"BASE_URL": fixture_base_url})
    return story.model_copy(
        update={
            "base_url": fixture_base_url,
            "start_path": "/login.html?next=/vendor/dashboard.html",
        }
    )


def vendor_case(story) -> CaseModel:
    return CaseModel(
        id="vendor-required-fields",
        title=story.title,
        goal=story.user_story,
        preconditions=list(story.preconditions),
        expected=[criterion.criterion for criterion in story.acceptance_criteria],
        data={"username": PLACEHOLDER_USERNAME, "password": PLACEHOLDER_PASSWORD},
    )


def guardrails_for(fixture_base_url: str) -> Guardrails:
    return Guardrails([urlsplit(fixture_base_url).netloc], redactor=REDACTOR)


def test_vendor_product_required_fields_happy_path(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    story = vendor_story(fixture_base_url)
    case = vendor_case(story)
    model = ScriptedModel([])
    model.responses = [
        model.call("fill", selector="#username", value="{{TEST_USERNAME}}"),
        model.call("fill", selector="#password", value="{{TEST_PASSWORD}}"),
        model.call("click", selector="#login"),
        model.call("assert_url", expected="/vendor/dashboard", outcome=1),
        model.call("click", selector="#add-product"),
        model.call("assert_url", expected="/vendor/products/new", outcome=2),
        model.call("click", selector="#create"),
        model.call("assert_url", expected="/vendor/products/new", outcome=3),
        model.call(
            "assert_validation_message",
            expected="Please fill out this field.",
            field="#product-name",
            outcome=4,
        ),
        model.call(
            "assert_no_request",
            method="POST",
            url_pattern="/vendor/products",
            outcome=6,
        ),
        model.call("fill", selector="#product-name", value="Fixture widget"),
        model.call("fill", selector="#sku", value="SKU-1"),
        model.call("click", selector="#create"),
        model.call(
            "assert_validation_message",
            expected="Please fill out this field.",
            field="#price",
            outcome=5,
        ),
        model.call(
            "assert_no_request",
            method="POST",
            url_pattern="/vendor/products",
            outcome=6,
        ),
        model.call(
            "finish",
            verdict="pass",
            reason=(
                "The form blocked both submits with the native message and sent "
                "no create request."
            ),
        ),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        story=story,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
        redactor=REDACTOR,
    )

    assert result.status is Status.PASS
    assert {entry.outcome for entry in result.evidence if entry.passed} == {
        1,
        2,
        3,
        4,
        5,
        6,
    }

    no_request = [
        entry
        for entry in result.evidence
        if entry.outcome == 6 and entry.assertion == "assert_no_request"
    ]
    assert len(no_request) == 2
    assert all(entry.passed is True for entry in no_request)
    assert all("no POST request matching" in entry.evidence for entry in no_request)

    outcome_4 = [entry for entry in result.evidence if entry.outcome == 4]
    assert len(outcome_4) == 1
    assert "product_name" in outcome_4[0].evidence

    assert "hunter2" not in str(result.steps)
    assert "hunter2" not in str(result.evidence)
    assert "hunter2" not in str([step.error for step in result.steps])

    brief = str(model.messages[0][-1].content)
    assert "FORBIDDEN REQUESTS" in brief
    assert "method=POST url_pattern=/vendor/products" in brief
    assert 'Please fill out this field.' in brief

    tool_names = [step.tool for step in result.steps]
    assert "assert_validation_message" in tool_names
    assert "assert_no_request" in tool_names


def test_vendor_product_declared_post_is_observed(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    story = vendor_story(fixture_base_url)
    case = CaseModel(
        id="vendor-post-negative",
        title="Negative control",
        goal="Confirm a real POST is observed.",
        preconditions=[],
        expected=["Sending the form must not POST to /vendor/products."],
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
        model.call("finish", verdict="fail", reason="The create request was sent."),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        story=story,
        model=model,
        # "send" is a gated action category; approving it lets the real POST run
        # so the negative control proves the assertion fails on real traffic.
        guardrails=Guardrails(
            [urlsplit(fixture_base_url).netloc], approvals=["send"], redactor=REDACTOR
        ),
        redactor=REDACTOR,
    )

    assert result.status is Status.FAIL
    assert len(result.evidence) == 1
    evidence = result.evidence[0]
    assert evidence.assertion == "assert_no_request"
    assert evidence.passed is False
    assert "POST" in evidence.evidence
    assert urlsplit(fixture_base_url).netloc in evidence.evidence


def test_vendor_product_undeclared_pattern_is_rejected(
    browser_session: BrowserSession, fixture_base_url: str
) -> None:
    story = vendor_story(fixture_base_url)
    case = CaseModel(
        id="vendor-allowlist-guard",
        title="Allowlist guard",
        goal="Confirm undeclared patterns are rejected.",
        preconditions=[],
        expected=["Undeclared pattern must not be asserted."],
    )
    model = ScriptedModel([])
    model.responses = [
        model.call("navigate", url="/post-form.html"),
        model.call("click", selector="#send"),
        model.call(
            "assert_no_request",
            method="POST",
            url_pattern="/api/does-not-exist",
            outcome=1,
        ),
        model.call("finish", verdict="fail", reason="The undeclared pattern was rejected."),
    ]

    result = run_test_case(
        case,
        session=browser_session,
        story=story,
        model=model,
        guardrails=guardrails_for(fixture_base_url),
        redactor=REDACTOR,
    )

    assertion_step = next(
        step for step in result.steps if step.tool == "assert_no_request"
    )
    assert assertion_step.ok is False
    assert "not declared" in (assertion_step.error or "")
    assert not any(entry.outcome == 1 and entry.passed for entry in result.evidence)
    assert result.status is Status.FAIL
