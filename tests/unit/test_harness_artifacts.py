"""Unit tests for run-folder layout and per-case artifacts (M6)."""

from __future__ import annotations

import json
from pathlib import Path

from webtest_agent.harness.artifacts import RunArtifacts, safe_name
from webtest_agent.models import (
    ApprovalRecord,
    ApprovalScope,
    ApprovalSource,
    RunReport,
    StepResult,
)
from webtest_agent.models import TestCase as CaseModel
from webtest_agent.models import TestResult as ResultModel
from webtest_agent.models import TestStatus as Status
from webtest_agent.safety.approval import APPROVAL_POLICY_VERSION
from webtest_agent.safety.redact import PLACEHOLDER_PASSWORD, SecretRedactor


def make_case(case_id: str = "tc-1") -> CaseModel:
    return CaseModel(
        id=case_id,
        title="Log in",
        goal="Log in with the test account.",
        expected=["The dashboard is shown."],
    )


def make_report(run_id: str) -> RunReport:
    return RunReport(
        run_id=run_id,
        spec_id="login-smoke",
        base_url="http://localhost:5173",
        results=[
            ResultModel(
                case_id="tc-1",
                title="Log in",
                status=Status.PASS,
                attempts=1,
            )
        ],
    )


def test_create_builds_the_documented_run_layout(tmp_path: Path) -> None:
    artifacts = RunArtifacts.create(tmp_path / "runs", run_id="run-1")

    assert artifacts.root == tmp_path / "runs" / "run-1"
    for path in (
        artifacts.root,
        artifacts.artifacts_dir,
        artifacts.traces_dir,
        artifacts.audit_dir,
    ):
        assert path.is_dir()
    assert artifacts.run_id == "run-1"
    assert artifacts.junit_path.name == "junit.xml"


def test_create_uses_a_fresh_suffix_when_the_run_id_exists(tmp_path: Path) -> None:
    first = RunArtifacts.create(tmp_path / "runs", run_id="same")
    second = RunArtifacts.create(tmp_path / "runs", run_id="same")

    assert first.root != second.root
    assert second.root.name == "same-2"


def test_write_cases_and_results_are_readable_json(tmp_path: Path) -> None:
    artifacts = RunArtifacts.create(tmp_path / "runs", run_id="run-1")

    cases_path = artifacts.write_cases(
        [make_case()],
        spec_id="login-smoke",
        base_url="http://localhost:5173",
        model="gemini-flash",
    )
    report = make_report(artifacts.run_id)
    results_path = artifacts.write_results(report)

    cases_payload = json.loads(cases_path.read_text(encoding="utf-8"))
    results_payload = json.loads(results_path.read_text(encoding="utf-8"))

    assert cases_payload["case_count"] == 1
    assert cases_payload["cases"][0]["id"] == "tc-1"
    assert cases_payload["model"] == "gemini-flash"
    assert results_payload["run_id"] == "run-1"
    assert results_payload["results"][0]["status"] == "pass"
    assert results_payload["results"][0]["attempts"] == 1


def test_case_folders_are_sanitised_and_deduplicated(tmp_path: Path) -> None:
    artifacts = RunArtifacts.create(tmp_path / "runs", run_id="run-1")

    colon = artifacts.case("login:1")
    underscore = artifacts.case("login_1")

    assert colon.directory.name == "login_1"
    assert underscore.directory.name == "login_1-2"
    assert colon.directory != underscore.directory


def test_safe_name_handles_reserved_and_empty_ids() -> None:
    assert safe_name("login:1") == "login_1"
    assert safe_name("CON") == "CON_case"
    assert safe_name("  ") == "case"
    assert safe_name("..") == "case"


def test_append_step_writes_redacted_jsonl_with_attempt_numbers(tmp_path: Path) -> None:
    redactor = SecretRedactor({PLACEHOLDER_PASSWORD: "hunter2"})
    artifacts = RunArtifacts.create(tmp_path / "runs", run_id="run-1", redactor=redactor)
    case = artifacts.case("tc-1")
    step = StepResult(
        index=0,
        tool="fill",
        arguments={"selector": "#password", "value": "hunter2"},
        ok=True,
    )

    case.append_step(step, attempt=1)
    case.append_step(step, attempt=2)

    lines = case.steps_path.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    assert len(records) == 2
    assert records[0]["attempt"] == 1
    assert records[1]["attempt"] == 2
    assert records[0]["tool"] == "fill"
    assert records[0]["arguments"]["value"] == PLACEHOLDER_PASSWORD
    assert "hunter2" not in case.steps_path.read_text(encoding="utf-8")


def test_append_approval_shares_steps_jsonl_in_execution_order(tmp_path: Path) -> None:
    redactor = SecretRedactor({PLACEHOLDER_PASSWORD: "hunter2"})
    artifacts = RunArtifacts.create(tmp_path / "runs", run_id="run-1", redactor=redactor)
    case = artifacts.case("tc-1")
    step = StepResult(index=0, tool="fill", arguments={"selector": "#password"}, ok=True)
    record = ApprovalRecord(
        case_id="tc-1",
        step=1,
        tool="click",
        label="pay",
        granted=True,
        scope=ApprovalScope.ONCE,
        approver="human:cli",
        source=ApprovalSource.PROMPT,
        policy_version=APPROVAL_POLICY_VERSION,
        target="click text=Pay hunter2",
    )

    case.append_step(step, attempt=1)
    case.append_approval(record, attempt=1)

    records = [
        json.loads(line)
        for line in case.steps_path.read_text(encoding="utf-8").splitlines()
    ]
    assert [item["record_type"] for item in records] == ["step", "approval"]
    approval = records[1]
    assert approval["attempt"] == 1
    assert approval["label"] == "pay"
    assert approval["granted"] is True
    assert approval["scope"] == "once"
    assert approval["policy_version"] == APPROVAL_POLICY_VERSION
    assert "hunter2" not in case.steps_path.read_text(encoding="utf-8")


def test_trace_and_screenshot_paths_keep_earlier_attempts(tmp_path: Path) -> None:
    artifacts = RunArtifacts.create(tmp_path / "runs", run_id="run-1")
    case = artifacts.case("tc-1")

    assert case.trace_path(1).name == "trace.zip"
    assert case.trace_path(2).name == "trace-2.zip"
    assert case.screenshot_path(1).name == "failure.png"
    assert case.screenshot_path(3).name == "failure-3.png"


def test_capture_screenshot_writes_a_file_and_swallows_page_errors(
    tmp_path: Path,
) -> None:
    artifacts = RunArtifacts.create(tmp_path / "runs", run_id="run-1")
    case = artifacts.case("tc-1")

    class Page:
        def __init__(self, *, fail: bool) -> None:
            self.fail = fail

        def screenshot(self, path: str) -> None:
            if self.fail:
                raise RuntimeError("page is gone")
            Path(path).write_bytes(b"png")

    class Session:
        def __init__(self, *, fail: bool) -> None:
            self.page = Page(fail=fail)

    written = case.capture_screenshot(Session(fail=False), attempt=2)  # type: ignore[arg-type]
    missing = case.capture_screenshot(Session(fail=True), attempt=3)  # type: ignore[arg-type]

    assert written is not None and written.name == "failure-2.png"
    assert written.is_file()
    assert missing is None
