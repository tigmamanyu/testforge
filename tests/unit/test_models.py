"""Unit tests for the shared Pydantic models."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from webtest_agent import models


def make_story(**overrides: object) -> models.Story:
    values: dict[str, object] = {
        "id": "login-smoke",
        "title": "Registered user can log in",
        "base_url": "http://localhost:5173",
        "user_story": "As a registered user I want to log in.",
        "acceptance_criteria": [{"id": "ac-1", "criterion": "Valid credentials log in."}],
    }
    values.update(overrides)
    return models.Story.model_validate(values)


def make_result(case_id: str, status: models.TestStatus) -> models.TestResult:
    return models.TestResult(case_id=case_id, title=f"Case {case_id}", status=status)


def test_story_accepts_a_valid_spec() -> None:
    story = make_story()

    assert story.id == "login-smoke"
    assert story.acceptance_criteria[0].id == "ac-1"
    assert story.test_data == {}
    assert story.tags == []


def test_story_requires_at_least_one_acceptance_criterion() -> None:
    with pytest.raises(ValidationError, match="acceptance_criteria"):
        make_story(acceptance_criteria=[])


def test_story_rejects_duplicate_criterion_ids() -> None:
    with pytest.raises(ValidationError, match="duplicate acceptance criterion"):
        make_story(
            acceptance_criteria=[
                {"id": "ac-1", "criterion": "First."},
                {"id": "ac-1", "criterion": "Second."},
            ]
        )


def test_story_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        make_story(unexpected="typo")


@pytest.mark.parametrize(
    "bad_url",
    [
        "localhost:5173",
        "ftp://example.com",
        "http://user:secret@example.com",
        "http://example.com/#fragment",
    ],
)
def test_story_rejects_invalid_base_urls(bad_url: str) -> None:
    with pytest.raises(ValidationError, match="base_url"):
        make_story(base_url=bad_url)


def test_story_cleans_and_dedupes_tags() -> None:
    story = make_story(tags=[" smoke ", "smoke", "", "auth"])

    assert story.tags == ["smoke", "auth"]


def test_test_case_requires_at_least_one_expected_outcome() -> None:
    with pytest.raises(ValidationError, match="expected"):
        models.TestCase(id="tc-1", title="Login", goal="Log in", expected=[])


def test_test_case_applies_defaults() -> None:
    case = models.TestCase(
        id="tc-1", title="Login", goal="Log in", expected=["Dashboard is shown"]
    )

    assert case.preconditions == []
    assert case.data == {}
    assert case.tags == []


def test_step_result_records_the_execution_outcome() -> None:
    step = models.StepResult(
        index=0,
        tool="click",
        arguments={"role": "button", "name": "Sign in"},
        ok=True,
        url="http://localhost:5173/dashboard",
        duration_ms=42,
    )

    assert step.ok is True
    assert step.error is None
    assert step.arguments["name"] == "Sign in"


def test_step_result_rejects_negative_index_or_duration() -> None:
    with pytest.raises(ValidationError):
        models.StepResult(index=-1, tool="click", ok=True)
    with pytest.raises(ValidationError):
        models.StepResult(index=0, tool="click", ok=True, duration_ms=-5)


def test_test_result_exposes_passed_property() -> None:
    assert make_result("tc-1", models.TestStatus.PASS).passed is True
    assert make_result("tc-2", models.TestStatus.FAIL).passed is False


def test_test_result_records_attempts_and_rejects_zero() -> None:
    assert make_result("tc-1", models.TestStatus.PASS).attempts == 1

    with pytest.raises(ValidationError):
        models.TestResult(
            case_id="tc-1",
            title="Login",
            status=models.TestStatus.PASS,
            attempts=0,
        )


def test_test_result_normalises_naive_timestamps_to_utc() -> None:
    result = models.TestResult(
        case_id="tc-1",
        title="Login",
        status=models.TestStatus.PASS,
        started_at=datetime(2026, 1, 1, 12, 0),
    )

    assert result.started_at.tzinfo is UTC


def test_test_result_rejects_finish_before_start() -> None:
    with pytest.raises(ValidationError, match="finished_at"):
        models.TestResult(
            case_id="tc-1",
            title="Login",
            status=models.TestStatus.PASS,
            started_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
            finished_at=datetime(2026, 1, 1, 11, 0, tzinfo=UTC),
        )


def test_run_report_counts_results_and_keeps_the_audit_separate() -> None:
    report = models.RunReport(
        run_id="2026-01-01T00-00-00Z",
        spec_id="login-smoke",
        base_url="http://localhost:5173",
        results=[
            make_result("tc-1", models.TestStatus.PASS),
            make_result("tc-2", models.TestStatus.FAIL),
            make_result("tc-3", models.TestStatus.ERROR),
        ],
        audit={"verdict": "warn", "checks": {"tool_use": "pass"}},
    )

    assert report.summary() == {"total": 3, "passed": 1, "failed": 1, "errors": 1}
    assert report.audit == {"verdict": "warn", "checks": {"tool_use": "pass"}}
    assert "verdict" not in report.summary()


def test_run_report_rejects_duplicate_case_ids() -> None:
    with pytest.raises(ValidationError, match="duplicate test result"):
        models.RunReport(
            run_id="2026-01-01T00-00-00Z",
            spec_id="login-smoke",
            base_url="http://localhost:5173",
            results=[
                make_result("tc-1", models.TestStatus.PASS),
                make_result("tc-1", models.TestStatus.FAIL),
            ],
        )


def test_models_serialise_enums_as_plain_strings() -> None:
    result = make_result("tc-1", models.TestStatus.PASS)

    assert result.model_dump(mode="json")["status"] == "pass"
