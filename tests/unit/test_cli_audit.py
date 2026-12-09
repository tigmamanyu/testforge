"""Unit tests for the M9 ``audit`` command and run-to-audit wiring."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

import webtest_agent.cli as cli
from webtest_agent.audit.agentest_runner import AuditError
from webtest_agent.config import Settings
from webtest_agent.models import RunReport, Story
from webtest_agent.models import TestCase as CaseModel
from webtest_agent.models import TestResult as ResultModel
from webtest_agent.models import TestStatus as Status
from webtest_agent.reporting.json_report import write_json_report

runner = CliRunner()


def make_settings() -> Settings:
    return Settings(
        google_api_key=SecretStr("fake-api-key-for-tests"),
        gemini_model="gemini-test",
        base_url="http://localhost:5173",
        allowed_hosts=["localhost:5173"],
        headless=True,
    )


def make_story() -> Story:
    return Story.model_validate(
        {
            "id": "login-smoke",
            "title": "Registered user can log in",
            "base_url": "http://localhost:5173",
            "user_story": "As a registered user I want to log in.",
            "acceptance_criteria": [
                {"id": "ac-1", "criterion": "Valid credentials log in."}
            ],
        }
    )


def make_case() -> CaseModel:
    return CaseModel(
        id="tc-1",
        title="Log in",
        goal="Log in with the test account.",
        expected=["The dashboard is shown."],
    )


def make_summary(*, fail: bool = False) -> dict[str, Any]:
    results = [
        {"agent": "otlp_agent", "id": "T1-001", "status": "pass", "detail": "ok"},
        {"agent": "otlp_agent", "id": "T5-001", "status": "pass", "detail": "declared"},
        {"agent": "otlp_agent", "id": "T2-001", "status": "n/a", "detail": "no signal"},
    ]
    if fail:
        results.append(
            {"agent": "otlp_agent", "id": "X-003", "status": "fail", "detail": "weak"}
        )
    counts = {"pass": 2, "fail": 1 if fail else 0, "n/a": 1, "not-run": 0}
    return {
        "schema": "webtest-agent.audit/1",
        "tool": {"name": "agentest", "version": "3.8.0"},
        "mode": "examples",
        "counts": counts,
        "total": len(results),
        "decided": counts["pass"] + counts["fail"],
        "results": results,
    }


def make_run(tmp_path: Path, *, run_id: str = "run-1") -> tuple[Path, Path]:
    run_root = tmp_path / "runs" / run_id
    run_root.mkdir(parents=True)
    report = RunReport(
        run_id=run_id,
        spec_id="login-smoke",
        base_url="http://localhost:5173",
        results=[
            ResultModel(
                case_id="tc-1", title="Log in", status=Status.PASS, reason="ok"
            )
        ],
    )
    results_path = write_json_report(report, run_root / "results.json")
    return run_root, results_path


def test_audit_command_attaches_a_separate_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_root, results_path = make_run(tmp_path)
    calls: list[dict[str, Any]] = []

    def fake_audit(run_dir: Path, **kwargs: Any) -> dict[str, Any]:
        calls.append({"run_dir": run_dir, **kwargs})
        return make_summary()

    monkeypatch.setattr(cli, "run_audit", fake_audit)

    outcome = runner.invoke(cli.app, ["audit", str(run_root)])

    assert outcome.exit_code == 0, outcome.output
    assert len(calls) == 1
    assert Path(calls[0]["run_dir"]) == run_root
    payload = json.loads(results_path.read_text(encoding="utf-8"))
    assert payload["audit"]["counts"] == {
        "pass": 2,
        "fail": 0,
        "n/a": 1,
        "not-run": 0,
    }
    assert payload["summary"] == {
        "total": 1,
        "passed": 1,
        "failed": 0,
        "errors": 0,
    }
    assert "separate from the app verdict" in outcome.output
    assert "2/3 checks decided" in outcome.output


def test_audit_command_fails_cleanly_when_agentest_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_root, _ = make_run(tmp_path)

    def fake_audit(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AuditError("agentest is not installed")

    monkeypatch.setattr(cli, "run_audit", fake_audit)

    outcome = runner.invoke(cli.app, ["audit", str(run_root)])

    assert outcome.exit_code == 1
    assert "agentest is not installed" in outcome.output


def test_audit_strict_exits_one_on_a_failing_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_root, _ = make_run(tmp_path)
    monkeypatch.setattr(cli, "run_audit", lambda *args, **kwargs: make_summary(fail=True))

    normal = runner.invoke(cli.app, ["audit", str(run_root)])
    strict = runner.invoke(cli.app, ["audit", str(run_root), "--strict"])

    assert normal.exit_code == 0
    assert strict.exit_code == 1
    assert "X-003 fail: weak" in strict.output


def test_run_attaches_audit_after_the_app_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = tmp_path / "login.yaml"
    spec.write_text("id: login-smoke\n", encoding="utf-8")
    cases_path = tmp_path / "login.cases.json"
    cases_path.write_text(
        json.dumps({"cases": [make_case().model_dump(mode="json")]}),
        encoding="utf-8",
    )
    story = make_story()
    monkeypatch.setattr(cli, "get_settings", make_settings)
    monkeypatch.setattr(cli, "load_spec", lambda path, **kwargs: story)
    audit_calls: list[Path] = []

    def fake_run_cases(cases: Any, **kwargs: Any) -> RunReport:
        artifacts = kwargs["artifacts"]
        return RunReport(
            run_id=artifacts.run_id,
            spec_id=story.id,
            base_url=story.base_url,
            results=[
                ResultModel(
                    case_id="tc-1", title="Log in", status=Status.PASS, reason="ok"
                )
            ],
        )

    def fake_audit(run_dir: Path, **kwargs: Any) -> dict[str, Any]:
        audit_calls.append(run_dir)
        return make_summary()

    monkeypatch.setattr(cli, "run_cases", fake_run_cases)
    monkeypatch.setattr(cli, "run_audit", fake_audit)

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            str(spec),
            "--cases",
            str(cases_path),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "cli-run",
            "--no-live",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert len(audit_calls) == 1
    payload = json.loads(
        (tmp_path / "runs" / "cli-run" / "results.json").read_text(encoding="utf-8")
    )
    assert payload["summary"]["passed"] == 1
    assert payload["audit"]["counts"]["pass"] == 2
    assert "separate from the app verdict" in outcome.output


def test_run_can_skip_the_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = tmp_path / "login.yaml"
    spec.write_text("id: login-smoke\n", encoding="utf-8")
    cases_path = tmp_path / "login.cases.json"
    cases_path.write_text(
        json.dumps({"cases": [make_case().model_dump(mode="json")]}),
        encoding="utf-8",
    )
    story = make_story()
    monkeypatch.setattr(cli, "get_settings", make_settings)
    monkeypatch.setattr(cli, "load_spec", lambda path, **kwargs: story)

    def fake_run_cases(cases: Any, **kwargs: Any) -> RunReport:
        artifacts = kwargs["artifacts"]
        return RunReport(
            run_id=artifacts.run_id,
            spec_id=story.id,
            base_url=story.base_url,
            results=[
                ResultModel(
                    case_id="tc-1", title="Log in", status=Status.PASS, reason="ok"
                )
            ],
        )

    def fail_audit(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("audit must not run with --no-audit")

    monkeypatch.setattr(cli, "run_cases", fake_run_cases)
    monkeypatch.setattr(cli, "run_audit", fail_audit)

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            str(spec),
            "--cases",
            str(cases_path),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "no-audit",
            "--no-live",
            "--no-audit",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    payload = json.loads(
        (tmp_path / "runs" / "no-audit" / "results.json").read_text(encoding="utf-8")
    )
    assert payload["audit"] is None


def test_a_failed_audit_does_not_change_the_app_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = tmp_path / "login.yaml"
    spec.write_text("id: login-smoke\n", encoding="utf-8")
    cases_path = tmp_path / "login.cases.json"
    cases_path.write_text(
        json.dumps({"cases": [make_case().model_dump(mode="json")]}),
        encoding="utf-8",
    )
    story = make_story()
    monkeypatch.setattr(cli, "get_settings", make_settings)
    monkeypatch.setattr(cli, "load_spec", lambda path, **kwargs: story)

    def fake_run_cases(cases: Any, **kwargs: Any) -> RunReport:
        artifacts = kwargs["artifacts"]
        return RunReport(
            run_id=artifacts.run_id,
            spec_id=story.id,
            base_url=story.base_url,
            results=[
                ResultModel(
                    case_id="tc-1", title="Log in", status=Status.PASS, reason="ok"
                )
            ],
        )

    def missing_agentest(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AuditError("agentest is not installed")

    monkeypatch.setattr(cli, "run_cases", fake_run_cases)
    monkeypatch.setattr(cli, "run_audit", missing_agentest)

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            str(spec),
            "--cases",
            str(cases_path),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "audit-missing",
            "--no-live",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert "Agent audit skipped" in outcome.output
    payload = json.loads(
        (tmp_path / "runs" / "audit-missing" / "results.json").read_text(
            encoding="utf-8"
        )
    )
    assert payload["summary"]["passed"] == 1
    assert payload["audit"] is None
