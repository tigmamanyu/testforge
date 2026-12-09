"""Integration tests for the M6 harness: full run folder with real artifacts.

A scripted model drives the real browser against the local fixture site, so the
tests exercise the runner + agent graph + Playwright tracing together without a
Gemini key or network access.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from langchain_core.messages import AIMessage

from webtest_agent.browser.session import BrowserManager
from webtest_agent.config import Settings
from webtest_agent.harness.runner import run_cases
from webtest_agent.models import ApprovalScope
from webtest_agent.models import TestCase as CaseModel
from webtest_agent.models import TestStatus as Status
from webtest_agent.safety.approval import ApprovalDecision
from webtest_agent.safety.redact import (
    PLACEHOLDER_PASSWORD,
    PLACEHOLDER_USERNAME,
)

pytestmark = pytest.mark.integration


class ScriptedModel:
    """Minimal stand-in for ``ChatGoogleGenerativeAI`` with tool calling."""

    def __init__(self, responses: Sequence[AIMessage | Exception]) -> None:
        self.responses = list(responses)
        self._call_number = 0

    def bind_tools(self, tools: Sequence[dict[str, Any]], **kwargs: Any) -> ScriptedModel:
        return self

    def invoke(self, input: Any, **kwargs: Any) -> AIMessage:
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
                {"name": name, "args": arguments, "id": f"call-{self._call_number}"}
            ],
        )


def login_case() -> CaseModel:
    return CaseModel.model_validate(
        {
            "id": "pass-1",
            "title": "Valid user can log in",
            "goal": "Log in with the test account and reach the dashboard.",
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


def failing_case() -> CaseModel:
    return CaseModel.model_validate(
        {
            "id": "fail-1",
            "title": "Dashboard is shown",
            "goal": "Open the dashboard directly.",
            "expected": ["The dashboard is shown immediately."],
        }
    )


def login_responses() -> list[AIMessage | Exception]:
    # Build the sequence through one throwaway model so the ids are numbered.
    model = ScriptedModel([])
    return [
        model.call("navigate", url="/login.html"),
        model.call("fill", selector="#username", value=PLACEHOLDER_USERNAME),
        model.call("fill", selector="#password", value=PLACEHOLDER_PASSWORD),
        model.call("click", selector="#login"),
        model.call("assert_url", expected="dashboard.html", outcome=1),
        model.call("assert_text", selector="#welcome", expected="Welcome, alice", outcome=2),
        model.call(
            "finish",
            verdict="pass",
            reason="The dashboard URL and the greeting both match.",
        ),
    ]


def fail_responses() -> list[AIMessage | Exception]:
    model = ScriptedModel([])
    return [
        model.call("navigate", url="/login.html"),
        model.call(
            "finish",
            verdict="fail",
            reason="The dashboard is not on the login page.",
        ),
    ]


def settings_for(base_url: str) -> Settings:
    return Settings.model_validate(
        {
            "base_url": base_url,
            "allowed_hosts": [urlsplit(base_url).netloc],
            "test_username": "alice",
            "test_password": "hunter2",
            "max_steps_per_test": 10,
            "step_timeout_s": 3.0,
            "run_timeout_s": 30.0,
            "headless": True,
        }
    )


def test_run_folder_contains_reports_steps_traces_and_failure_screenshots(
    browser_manager: BrowserManager,
    fixture_base_url: str,
    tmp_path: Path,
) -> None:
    created: list[ScriptedModel] = []
    scripts = [login_responses(), fail_responses()]

    def factory() -> ScriptedModel:
        model = ScriptedModel(scripts[len(created)])
        created.append(model)
        return model

    report = run_cases(
        [login_case(), failing_case()],
        settings=settings_for(fixture_base_url),
        model_factory=factory,
        runs_dir=tmp_path / "runs",
        run_id="integration-run",
        manager=browser_manager,
    )

    assert len(created) == 2  # a genuine fail is never retried
    by_id = {result.case_id: result for result in report.results}
    assert by_id["pass-1"].status is Status.PASS
    assert by_id["pass-1"].attempts == 1
    assert by_id["fail-1"].status is Status.FAIL
    assert by_id["fail-1"].attempts == 1
    assert report.summary() == {"total": 2, "passed": 1, "failed": 1, "errors": 0}

    run_root = tmp_path / "runs" / "integration-run"
    assert (run_root / "cases.json").is_file()
    assert (run_root / "results.json").is_file()
    assert (run_root / "traces").is_dir()
    assert (run_root / "audit").is_dir()

    pass_dir = run_root / "artifacts" / "pass-1"
    fail_dir = run_root / "artifacts" / "fail-1"
    for case_dir in (pass_dir, fail_dir):
        assert (case_dir / "steps.jsonl").is_file()
        trace = case_dir / "trace.zip"
        assert trace.is_file() and trace.stat().st_size > 0

    assert not (pass_dir / "failure.png").exists()
    assert (fail_dir / "failure.png").is_file()

    pass_steps = [
        json.loads(line)
        for line in (pass_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [step["tool"] for step in pass_steps] == [
        "navigate",
        "fill",
        "fill",
        "click",
        "assert_url",
        "assert_text",
        "finish",
    ]
    assert all(step["attempt"] == 1 for step in pass_steps)
    assert "hunter2" not in (pass_dir / "steps.jsonl").read_text(encoding="utf-8")

    results_payload = json.loads((run_root / "results.json").read_text(encoding="utf-8"))
    assert {item["status"] for item in results_payload["results"]} == {"pass", "fail"}

    trace_files = sorted((run_root / "traces").glob("*.otlp.jsonl"))
    assert len(trace_files) == 2
    trace_text = "\n".join(path.read_text(encoding="utf-8") for path in trace_files)
    assert '"stringValue": "invoke_agent"' in trace_text
    assert '"stringValue": "chat"' in trace_text
    assert '"name": "execute_tool navigate"' in trace_text
    assert "gen_ai.evaluation.result" in trace_text
    assert '\\"role\\": \\"user\\"' in trace_text
    assert "hunter2" not in trace_text


def test_an_approved_action_is_recorded_in_steps_and_the_result(
    browser_manager: BrowserManager,
    fixture_base_url: str,
    tmp_path: Path,
) -> None:
    class Approver:
        def decide(self, request: object) -> ApprovalDecision:
            return ApprovalDecision(True, ApprovalScope.RUN)

    model = ScriptedModel(
        [
            ScriptedModel([]).call("navigate", url="/payment"),
            ScriptedModel([]).call(
                "finish",
                verdict="fail",
                reason="The fixture has no payment page to verify.",
            ),
        ]
    )
    case = CaseModel(
        id="approval-1",
        title="Payment page is reachable",
        goal="Open the payment page.",
        expected=["The payment page is shown."],
    )

    report = run_cases(
        [case],
        settings=settings_for(fixture_base_url),
        model_factory=lambda: model,
        runs_dir=tmp_path / "runs",
        run_id="approval-run",
        approver=Approver(),
        manager=browser_manager,
    )

    result = report.results[0]
    assert result.status is Status.FAIL
    assert len(result.approvals) == 1
    record = result.approvals[0]
    assert record.case_id == "approval-1"
    assert record.label == "pay"
    assert record.granted is True
    assert record.scope is ApprovalScope.RUN

    case_dir = tmp_path / "runs" / "approval-run" / "artifacts" / "approval-1"
    rows = [
        json.loads(line)
        for line in (case_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    approvals = [row for row in rows if row["record_type"] == "approval"]
    assert len(approvals) == 1
    assert approvals[0]["label"] == "pay"
    assert approvals[0]["granted"] is True
    assert approvals[0]["attempt"] == 1
    assert all(row["record_type"] in {"step", "approval"} for row in rows)
    trace_text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (tmp_path / "runs" / "approval-run" / "traces").glob("*.jsonl")
    )
    assert "agentest.approval" in trace_text


def test_an_infrastructure_error_is_retried_and_keeps_both_traces(
    browser_manager: BrowserManager,
    fixture_base_url: str,
    tmp_path: Path,
) -> None:
    created: list[ScriptedModel] = []

    def factory() -> ScriptedModel:
        if not created:
            model = ScriptedModel([RuntimeError("provider is down")])
        else:
            model = ScriptedModel(login_responses())
        created.append(model)
        return model

    report = run_cases(
        [login_case()],
        settings=settings_for(fixture_base_url),
        model_factory=factory,
        runs_dir=tmp_path / "runs",
        run_id="retry-run",
        max_attempts=2,
        manager=browser_manager,
    )

    result = report.results[0]
    assert len(created) == 2
    assert result.status is Status.PASS
    assert result.attempts == 2

    case_dir = tmp_path / "runs" / "retry-run" / "artifacts" / "pass-1"
    assert (case_dir / "failure.png").is_file()
    assert (case_dir / "trace.zip").is_file()
    assert (case_dir / "trace-2.zip").is_file()
    records = [
        json.loads(line)
        for line in (case_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    # The first attempt failed before any tool call; the retry recorded its steps.
    assert records
    assert all(record["attempt"] == 2 for record in records)

    trace_files = sorted((case_dir.parents[1] / "traces").glob("*.otlp.jsonl"))
    assert len(trace_files) == 2
    assert {path.name for path in trace_files} == {
        "pass-1-attempt1.otlp.jsonl",
        "pass-1-attempt2.otlp.jsonl",
    }
