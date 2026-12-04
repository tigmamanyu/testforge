"""Unit tests for JSON run reports (M8)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from webtest_agent.models import RunReport, StepResult
from webtest_agent.models import TestResult as ResultModel
from webtest_agent.models import TestStatus as Status
from webtest_agent.reporting import ReportError
from webtest_agent.reporting.json_report import (
    load_json_report,
    report_payload,
    write_json_report,
)
from webtest_agent.safety.redact import PLACEHOLDER_PASSWORD, SecretRedactor


def make_report() -> RunReport:
    started = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    return RunReport(
        run_id="run-1",
        spec_id="login-smoke",
        base_url="http://localhost:5173",
        model="gemini-test",
        started_at=started,
        finished_at=started + timedelta(seconds=3),
        results=[
            ResultModel(
                case_id="tc-01-login",
                title="Valid login",
                status=Status.PASS,
                reason="The dashboard is shown.",
                duration_ms=1200,
                steps=[
                    StepResult(
                        index=0,
                        tool="navigate",
                        arguments={"url": "/login"},
                        ok=True,
                        duration_ms=100,
                    )
                ],
            ),
            ResultModel(
                case_id="tc-02-invalid",
                title="Invalid password",
                status=Status.FAIL,
                reason="An error message was not shown.",
                duration_ms=800,
            ),
            ResultModel(
                case_id="tc-03-error",
                title="Network error",
                status=Status.ERROR,
                reason="The browser crashed.",
                error="The browser crashed.",
                duration_ms=400,
            ),
        ],
    )


def test_payload_adds_app_summary_and_keeps_audit_separate() -> None:
    report = make_report()
    report.audit = {"verdict": "ok"}

    payload = report_payload(report)

    assert payload["summary"] == {
        "total": 3,
        "passed": 1,
        "failed": 1,
        "errors": 1,
    }
    assert payload["audit"] == {"verdict": "ok"}
    assert payload["results"][0]["case_id"] == "tc-01-login"


def test_write_json_report_redacts_secrets_and_is_atomic(tmp_path: Path) -> None:
    report = make_report()
    report.results[0].reason = "the password hunter2 was accepted"
    target = tmp_path / "reports" / "results.json"

    written = write_json_report(
        report,
        target,
        redactor=SecretRedactor({PLACEHOLDER_PASSWORD: "hunter2"}),
    )

    assert written == target
    text = target.read_text(encoding="utf-8")
    assert "hunter2" not in text
    assert PLACEHOLDER_PASSWORD in text
    assert not target.with_name("results.json.tmp").exists()
    payload = json.loads(text)
    assert payload["results"][0]["reason"] == (
        f"the password {PLACEHOLDER_PASSWORD} was accepted"
    )


def test_load_json_report_round_trips_and_ignores_summary(tmp_path: Path) -> None:
    report = make_report()
    target = write_json_report(report, tmp_path / "results.json")

    loaded, source = load_json_report(target)

    assert source == target
    assert loaded.run_id == report.run_id
    assert loaded.spec_id == report.spec_id
    assert [item.status for item in loaded.results] == [
        Status.PASS,
        Status.FAIL,
        Status.ERROR,
    ]


def test_load_json_report_accepts_a_run_directory(tmp_path: Path) -> None:
    report = make_report()
    target = write_json_report(report, tmp_path / "results.json")

    loaded, source = load_json_report(tmp_path)

    assert source == target
    assert loaded.summary()["failed"] == 1


def test_load_json_report_rejects_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ReportError, match="No results file found"):
        load_json_report(tmp_path)


def test_load_json_report_rejects_invalid_json(tmp_path: Path) -> None:
    target = tmp_path / "results.json"
    target.write_text("{not json", encoding="utf-8")

    with pytest.raises(ReportError, match="not valid JSON"):
        load_json_report(target)


def test_load_json_report_rejects_a_non_object(tmp_path: Path) -> None:
    target = tmp_path / "results.json"
    target.write_text("[]", encoding="utf-8")

    with pytest.raises(ReportError, match="must contain a JSON object"):
        load_json_report(target)


def test_load_json_report_rejects_an_invalid_report(tmp_path: Path) -> None:
    target = tmp_path / "results.json"
    target.write_text(json.dumps({"run_id": "run-1"}), encoding="utf-8")

    with pytest.raises(ReportError, match="Invalid run report"):
        load_json_report(target)
