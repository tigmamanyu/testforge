"""Unit tests for the M8 ``run`` and ``report`` CLI commands (no browser/LLM)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import SecretStr
from typer.testing import CliRunner

import webtest_agent.cli as cli
from webtest_agent.config import ConfigError, Settings
from webtest_agent.models import RunReport, StepResult, Story, utcnow
from webtest_agent.models import TestCase as CaseModel
from webtest_agent.models import TestResult as ResultModel
from webtest_agent.models import TestStatus as Status
from webtest_agent.reporting.json_report import write_json_report
from webtest_agent.review import ReviewResult
from webtest_agent.reporting.human_prompt import ConsoleHumanActionPrompt
from webtest_agent.safety.approval import DenyingApprover
from webtest_agent.safety.human import NonInteractiveHumanActionPrompt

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
        id="tc-01-login",
        title="Valid login",
        goal="Log in.",
        expected=["The dashboard is shown."],
    )


def write_cases(path: Path, cases: list[CaseModel]) -> Path:
    path.write_text(
        json.dumps(
            {
                "spec_id": "login-smoke",
                "cases": [case.model_dump(mode="json") for case in cases],
            }
        ),
        encoding="utf-8",
    )
    return path


def make_spec(tmp_path: Path) -> Path:
    spec = tmp_path / "example_login.yaml"
    spec.write_text("id: login-smoke\n", encoding="utf-8")
    return spec


def install_run_fake(
    monkeypatch: Any, statuses: list[Status]
) -> list[dict[str, Any]]:
    """Replace the harness with a scripted run that still calls the callbacks."""
    calls: list[dict[str, Any]] = []

    def fake_run_cases(cases: list[CaseModel], **kwargs: Any) -> RunReport:
        calls.append({"cases": list(cases), **kwargs})
        artifacts = kwargs["artifacts"]
        on_step = kwargs.get("on_step")
        on_case = kwargs.get("on_case")
        story = kwargs["story"]
        settings = kwargs["settings"]

        results: list[ResultModel] = []
        for case, status in zip(cases, statuses, strict=True):
            step = StepResult(
                index=0,
                tool="navigate",
                arguments={"url": "/login"},
                ok=True,
                duration_ms=5,
            )
            if on_step is not None:
                on_step(case.id, step)
            result = ResultModel(
                case_id=case.id,
                title=case.title,
                status=status,
                reason=(
                    "The dashboard is shown."
                    if status is Status.PASS
                    else "The dashboard was never shown."
                ),
                duration_ms=10,
                steps=[step],
            )
            results.append(result)
            if on_case is not None:
                on_case(result)

        return RunReport(
            run_id=artifacts.run_id,
            spec_id=story.id,
            base_url=story.base_url,
            model=settings.gemini_model,
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            results=results,
            finished_at=utcnow(),
        )

    monkeypatch.setattr(cli, "run_cases", fake_run_cases)
    return calls


def test_run_executes_approved_cases_and_writes_json_and_junit(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    monkeypatch.setattr(cli, "load_spec", lambda path, **kwargs: make_story())
    spec = make_spec(tmp_path)
    write_cases(tmp_path / "example_login.cases.json", [make_case()])
    calls = install_run_fake(monkeypatch, [Status.PASS])

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            str(spec),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "cli-run",
            "--no-live",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert len(calls) == 1
    assert [case.id for case in calls[0]["cases"]] == ["tc-01-login"]
    assert isinstance(calls[0]["human_prompt"], ConsoleHumanActionPrompt)

    run_root = tmp_path / "runs" / "cli-run"
    results = json.loads((run_root / "results.json").read_text(encoding="utf-8"))
    assert results["summary"] == {
        "total": 1,
        "passed": 1,
        "failed": 0,
        "errors": 0,
    }
    junit = ET.parse(run_root / "junit.xml").getroot()
    assert junit.get("tests") == "1"
    assert junit.get("failures") == "0"

    assert "Run summary" in outcome.output
    assert "1 passed" in outcome.output
    assert "Run folder" in outcome.output
    assert "JUnit report" in outcome.output


def test_run_preapproves_categories_and_denies_by_default(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    monkeypatch.setattr(cli, "load_spec", lambda path, **kwargs: make_story())
    spec = make_spec(tmp_path)
    write_cases(tmp_path / "example_login.cases.json", [make_case()])
    calls = install_run_fake(monkeypatch, [Status.PASS])

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            str(spec),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "approve-run",
            "--approve",
            "pay",
            "--approve",
            "PAY",
            "--non-interactive",
            "--no-live",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert calls[0]["approvals"] == ("pay",)
    assert isinstance(calls[0]["approver"], DenyingApprover)
    assert isinstance(calls[0]["human_prompt"], NonInteractiveHumanActionPrompt)
    assert "Pre-approved categories: pay" in outcome.output


def test_run_rejects_an_unknown_approval_category(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    monkeypatch.setattr(cli, "load_spec", lambda path, **kwargs: make_story())
    spec = make_spec(tmp_path)
    write_cases(tmp_path / "example_login.cases.json", [make_case()])
    install_run_fake(monkeypatch, [Status.PASS])

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            str(spec),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--approve",
            "destroy",
            "--no-live",
        ],
    )

    assert outcome.exit_code == 1
    assert "unknown approval category: destroy" in outcome.output
    assert "delete, pay, send" in outcome.output


def test_run_passes_known_placeholders_to_load_spec(
    monkeypatch: Any, tmp_path: Path
) -> None:
    captured: dict[str, Any] = {}

    def fake_load_spec(path: Any, **kwargs: Any) -> Story:
        captured.update(kwargs)
        return make_story()

    monkeypatch.setattr(
        cli,
        "get_settings",
        lambda: Settings(
            google_api_key=SecretStr("fake-api-key-for-tests"),
            gemini_model="gemini-test",
            base_url="http://localhost:5173",
            allowed_hosts=["localhost:5173"],
            headless=True,
            extra_secrets={"ADMIN_PASSWORD": SecretStr("s3cret-value")},
        ),
    )
    monkeypatch.setattr(cli, "load_spec", fake_load_spec)
    spec = make_spec(tmp_path)
    write_cases(tmp_path / "example_login.cases.json", [make_case()])
    install_run_fake(monkeypatch, [Status.PASS])

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            str(spec),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "placeholders",
            "--no-live",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert "ADMIN_PASSWORD" in captured["known_placeholders"]
    assert "GOOGLE_API_KEY" in captured["known_placeholders"]


def test_run_exits_nonzero_when_a_case_fails(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    monkeypatch.setattr(cli, "load_spec", lambda path, **kwargs: make_story())
    spec = make_spec(tmp_path)
    write_cases(tmp_path / "example_login.cases.json", [make_case()])
    install_run_fake(monkeypatch, [Status.FAIL])

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            str(spec),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "failed-run",
            "--no-live",
        ],
    )

    assert outcome.exit_code == 1
    assert "1 failed" in outcome.output
    junit = tmp_path / "runs" / "failed-run" / "junit.xml"
    assert "<failure" in junit.read_text(encoding="utf-8")


def test_run_generates_and_reviews_cases_when_the_approved_file_is_missing(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    monkeypatch.setattr(cli, "load_spec", lambda path, **kwargs: make_story())
    case = make_case()
    monkeypatch.setattr(
        cli,
        "_generate_and_review",
        lambda story, **kwargs: ReviewResult(approved=(case,)),
    )
    spec = make_spec(tmp_path)
    calls = install_run_fake(monkeypatch, [Status.PASS])

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            str(spec),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "generated-run",
            "--yes",
            "--no-live",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    cases_path = tmp_path / "example_login.cases.json"
    assert cases_path.is_file()
    assert json.loads(cases_path.read_text(encoding="utf-8"))["cases"][0]["id"] == (
        "tc-01-login"
    )
    assert calls


def test_run_with_no_generate_requires_an_approved_cases_file(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    monkeypatch.setattr(cli, "load_spec", lambda path, **kwargs: make_story())
    spec = make_spec(tmp_path)

    outcome = runner.invoke(
        cli.app,
        ["run", str(spec), "--no-generate"],
    )

    assert outcome.exit_code == 1
    assert "No approved cases found" in outcome.output


def test_run_reports_a_config_error_before_touching_the_browser(
    monkeypatch: Any, tmp_path: Path
) -> None:
    def fail() -> Settings:
        raise ConfigError("GOOGLE_API_KEY is not set")

    monkeypatch.setattr(cli, "get_settings", fail)
    spec = make_spec(tmp_path)

    outcome = runner.invoke(cli.app, ["run", str(spec)])

    assert outcome.exit_code == 1
    assert "GOOGLE_API_KEY is not set" in outcome.output


def test_run_rejects_an_invalid_cases_file(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    monkeypatch.setattr(cli, "load_spec", lambda path, **kwargs: make_story())
    spec = make_spec(tmp_path)
    (tmp_path / "example_login.cases.json").write_text(
        json.dumps({"cases": [{"id": "bad id"}]}),
        encoding="utf-8",
    )

    outcome = runner.invoke(cli.app, ["run", str(spec), "--no-live"])

    assert outcome.exit_code == 1
    assert "Invalid cases file" in outcome.output or "invalid" in outcome.output.lower()


def test_report_rerenders_json_and_junit_for_a_run_folder(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-1"
    run_dir.mkdir()
    report = RunReport(
        run_id="run-1",
        spec_id="login-smoke",
        base_url="http://localhost:5173",
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        results=[
            ResultModel(
                case_id="tc-01-login",
                title="Valid login",
                status=Status.PASS,
                reason="The dashboard is shown.",
                duration_ms=10,
            )
        ],
        audit={
            "tool": {"name": "agentest", "version": "3.8.0"},
            "counts": {"pass": 2, "fail": 0, "n/a": 1, "not-run": 0},
            "total": 3,
            "decided": 2,
            "results": [],
        },
        finished_at=utcnow(),
    )
    write_json_report(report, run_dir / "results.json")

    outcome = runner.invoke(cli.app, ["report", str(run_dir)])

    assert outcome.exit_code == 0, outcome.output
    assert (run_dir / "junit.xml").is_file()
    payload = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    assert payload["summary"]["passed"] == 1
    assert "Run summary" in outcome.output
    assert "separate from the app verdict" in outcome.output
    assert "2/3 checks decided" in outcome.output
    assert "JSON report" in outcome.output
    assert "JUnit report" in outcome.output


def test_report_rejects_a_run_folder_without_results(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-1"
    run_dir.mkdir()

    outcome = runner.invoke(cli.app, ["report", str(run_dir)])

    assert outcome.exit_code == 1
    assert "No results file found" in outcome.output
