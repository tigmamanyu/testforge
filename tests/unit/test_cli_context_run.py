"""Unit tests for ``run`` in application-context mode (no browser/LLM)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import SecretStr
from typer.testing import CliRunner

import webtest_agent.cli as cli
from webtest_agent.config import Settings
from webtest_agent.context_story import make_story_id
from webtest_agent.models import RunReport, StepResult, Story, utcnow
from webtest_agent.models import TestCase as CaseModel
from webtest_agent.models import TestResult as ResultModel
from webtest_agent.models import TestStatus as Status
from webtest_agent.review import ReviewResult

runner = CliRunner()

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_CONTEXT = REPO_ROOT / "tests" / "fixtures" / "app-context"

STORY_TEXT = (
    "A vendor should not be able to create a product without filling "
    "required fields."
)
PLACEHOLDER_NAMES = (
    "VENDOR_USERNAME",
    "VENDOR_PASSWORD",
    "ADMIN_USERNAME",
    "ADMIN_PASSWORD",
)


def make_settings() -> Settings:
    return Settings(
        google_api_key=SecretStr("fake-api-key-for-tests"),
        gemini_model="gemini-test",
        base_url="http://localhost:5173",
        allowed_hosts=["settings.example.test"],
        headless=True,
        extra_secrets={
            name: SecretStr(f"fake-{name.lower()}-value")
            for name in PLACEHOLDER_NAMES
        },
    )


def make_case() -> CaseModel:
    return CaseModel(
        id="tc-01-empty-required-field",
        title="Submitting with an empty required field is blocked",
        goal="Show validation when a required field is empty.",
        expected=["The browser validation message is shown."],
        rule_ids=["VENDOR-ADD-7"],
    )


def make_second_case() -> CaseModel:
    return CaseModel(
        id="tc-02-create-product",
        title="Vendor creates a product with valid details",
        goal="Create a product from the vendor dashboard.",
        expected=["The new product appears in /vendor/products."],
        rule_ids=["VENDOR-ADD-8"],
    )


def write_cases(path: Path, cases: list[CaseModel]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "spec_id": "story",
                "cases": [case.model_dump(mode="json") for case in cases],
            }
        ),
        encoding="utf-8",
    )
    return path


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
                    "The browser validation message is shown."
                    if status is Status.PASS
                    else "The browser validation message was never shown."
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


def flat_output(outcome: Any) -> str:
    """Collapse rich line wrapping so message assertions are stable."""
    return " ".join(outcome.output.split())


def install_failing_generator(monkeypatch: Any) -> list[Any]:
    calls: list[Any] = []

    def fail_generate(*args: Any, **kwargs: Any) -> ReviewResult:
        calls.append((args, kwargs))
        raise AssertionError("generation must not run in this test")

    monkeypatch.setattr(cli, "_generate_context_and_review", fail_generate)
    return calls


# 1. no spec, --story or --story-file -> clear CliError (not a Click error)
def test_run_without_any_story_input_reports_a_cli_error(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())

    outcome = runner.invoke(cli.app, ["run"])

    assert outcome.exit_code == 1, outcome.output
    flat = flat_output(outcome)
    assert "Error:" in flat
    assert "exactly one" in flat.lower()
    assert "--story" in flat
    assert "--story-file" in flat
    assert "Traceback" not in outcome.output


# 2. --story + existing cases: synthetic Story from cited rule IDs, config hosts
def test_run_from_context_executes_approved_cases_with_config_hosts(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    generated = install_failing_generator(monkeypatch)
    cases_path = write_cases(tmp_path / "cases.json", [make_case()])
    calls = install_run_fake(monkeypatch, [Status.PASS])

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
            "--cases",
            str(cases_path),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "context-run",
            "--no-live",
            "--no-audit",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert generated == []
    assert len(calls) == 1
    story = calls[0]["story"]
    assert isinstance(story, Story)
    assert story.id == make_story_id(STORY_TEXT)
    assert story.base_url == "http://localhost:5173"
    assert story.start_path == "/login"
    assert story.user_story == STORY_TEXT
    assert [criterion.id for criterion in story.acceptance_criteria] == [
        "VENDOR-ADD-7"
    ]
    assert story.acceptance_criteria[0].criterion.startswith(
        "Submitting the form with a required field empty shows the browser "
        "validation message"
    )
    assert calls[0]["settings"].allowed_hosts == ["localhost"]
    assert [case.id for case in calls[0]["cases"]] == ["tc-01-empty-required-field"]

    run_root = tmp_path / "runs" / "context-run"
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
    assert "1 passed" in outcome.output
    assert "Run folder" in outcome.output
    assert "JUnit report" in outcome.output


# 3. missing cases file + --generate: generate, review, write, then run
def test_run_from_context_generates_missing_cases_then_runs_them(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    monkeypatch.chdir(tmp_path)
    cases = [make_case(), make_second_case()]
    generation_calls: list[dict[str, Any]] = []

    def fake_generate(story: Any, **kwargs: Any) -> ReviewResult:
        generation_calls.append({"story": story, **kwargs})
        return ReviewResult(approved=tuple(cases))

    monkeypatch.setattr(cli, "_generate_context_and_review", fake_generate)
    calls = install_run_fake(monkeypatch, [Status.PASS, Status.PASS])

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
            "--story-id",
            "vendor-add",
            "--yes",
            "--no-clarify",
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "generated-context-run",
            "--no-live",
            "--no-audit",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert len(generation_calls) == 1
    assert generation_calls[0]["story"].id == "vendor-add"
    assert generation_calls[0]["approve_all"] is True
    assert generation_calls[0]["no_clarify"] is True

    cases_path = tmp_path / "specs" / "vendor-add.cases.json"
    assert cases_path.is_file()
    payload = json.loads(cases_path.read_text(encoding="utf-8"))
    assert payload["spec_id"] == "vendor-add"
    assert [case["id"] for case in payload["cases"]] == [case.id for case in cases]
    assert [case["rule_ids"] for case in payload["cases"]] == [
        ["VENDOR-ADD-7"],
        ["VENDOR-ADD-8"],
    ]

    assert len(calls) == 1
    story = calls[0]["story"]
    assert [case.id for case in calls[0]["cases"]] == [case.id for case in cases]
    assert [criterion.id for criterion in story.acceptance_criteria] == [
        "VENDOR-ADD-7",
        "VENDOR-ADD-8",
    ]
    assert calls[0]["settings"].allowed_hosts == ["localhost"]
    assert "Approved cases written to" in flat_output(outcome)
    assert "2 passed" in outcome.output


# 4a. missing cases file + --no-generate -> clear hint, no generation
def test_run_from_context_with_no_generate_requires_approved_file(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    monkeypatch.chdir(tmp_path)
    generated = install_failing_generator(monkeypatch)
    calls = install_run_fake(monkeypatch, [Status.PASS])

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
            "--no-generate",
            "--no-live",
            "--no-audit",
        ],
    )

    assert outcome.exit_code == 1, outcome.output
    flat = flat_output(outcome)
    assert "Error:" in flat
    assert "No approved cases found" in flat
    assert "webtest-agent generate" in flat
    assert "--cases" in flat
    assert generated == []
    assert calls == []


# 4b. --regenerate --no-generate is rejected in context mode too
def test_run_from_context_rejects_regenerate_with_no_generate(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    generated = install_failing_generator(monkeypatch)
    cases_path = write_cases(tmp_path / "cases.json", [make_case()])
    calls = install_run_fake(monkeypatch, [Status.PASS])

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
            "--cases",
            str(cases_path),
            "--regenerate",
            "--no-generate",
            "--no-live",
            "--no-audit",
        ],
    )

    assert outcome.exit_code == 1, outcome.output
    flat = flat_output(outcome)
    assert "Error:" in flat
    assert "--regenerate cannot be combined with --no-generate" in flat
    assert generated == []
    assert calls == []


# 5. broken context directory (missing features.md) -> Error and exit 1
def test_run_from_context_reports_a_context_loading_failure(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    incomplete = tmp_path / "incomplete-context"
    incomplete.mkdir()
    (incomplete / "app.md").write_text("# App\n", encoding="utf-8")
    (incomplete / "config.yaml").write_text(
        'base_url: "http://localhost:5173"\n', encoding="utf-8"
    )
    generated = install_failing_generator(monkeypatch)
    calls = install_run_fake(monkeypatch, [Status.PASS])

    outcome = runner.invoke(
        cli.app,
        [
            "run",
            "--story",
            STORY_TEXT,
            "--context",
            str(incomplete),
            "--no-live",
            "--no-audit",
        ],
    )

    assert outcome.exit_code == 1, outcome.output
    flat = flat_output(outcome)
    assert "Error:" in flat
    assert "App context file not found" in flat
    assert "features.md" in flat
    assert generated == []
    assert calls == []
