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


def test_story_keeps_unknown_fields_for_forward_compatibility() -> None:
    story = make_story(future_field={"nested": True})

    assert story.model_extra == {"future_field": {"nested": True}}


def test_story_applies_defaults_for_the_new_spec_fields() -> None:
    story = make_story()

    assert story.start_path is None
    assert story.preconditions == []
    assert story.hints.known_routes == {}
    assert story.hints.out_of_scope == []
    assert story.limits.max_steps is None
    assert story.start_url() == story.base_url
    assert story.effective_max_steps(25) == 25


def test_story_parses_the_new_spec_fields() -> None:
    story = make_story(
        start_path="/login",
        preconditions=[" user exists ", "user exists", ""],
        acceptance_criteria=[
            {
                "id": "ac-1",
                "criterion": "Valid credentials log in.",
                "expect": {"url_path": "/dashboard", "text_visible": "Welcome"},
            }
        ],
        hints={"known_routes": {"login": "/login"}, "out_of_scope": ["sign-up"]},
        limits={"max_steps": 12},
        future_field="kept",
    )

    assert story.start_path == "/login"
    assert story.preconditions == ["user exists"]
    assert story.acceptance_criteria[0].expect is not None
    assert story.acceptance_criteria[0].expect.url_path == "/dashboard"
    assert story.acceptance_criteria[0].expect.text_visible == "Welcome"
    assert story.hints.known_routes == {"login": "/login"}
    assert story.hints.out_of_scope == ["sign-up"]
    assert story.limits.max_steps == 12
    assert story.effective_max_steps(25) == 12
    assert story.start_url() == "http://localhost:5173/login"
    assert story.model_extra == {"future_field": "kept"}


def test_story_accepts_an_absolute_start_path() -> None:
    story = make_story(start_path="http://localhost:5173/app")

    assert story.start_url() == "http://localhost:5173/app"


@pytest.mark.parametrize(
    "bad_start_path",
    [
        "login",
        "ftp://example.com",
        "http://user:secret@example.com",
    ],
)
def test_story_rejects_invalid_start_paths(bad_start_path: str) -> None:
    with pytest.raises(ValidationError, match="start_path"):
        make_story(start_path=bad_start_path)


@pytest.mark.parametrize("bad_max_steps", [0, -1, 201])
def test_story_rejects_out_of_range_max_steps(bad_max_steps: int) -> None:
    with pytest.raises(ValidationError, match="max_steps"):
        make_story(limits={"max_steps": bad_max_steps})


def test_criterion_expect_keeps_unknown_assertion_keys() -> None:
    story = make_story(
        acceptance_criteria=[
            {
                "id": "ac-1",
                "criterion": "Two rows are shown.",
                "expect": {"url_path": "/rows", "count": 2},
            }
        ]
    )

    expect = story.acceptance_criteria[0].expect
    assert expect is not None
    assert expect.model_extra == {"count": 2}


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
    assert case.rule_ids == []


def test_test_case_defaults_rule_ids_for_old_cases_files() -> None:
    case = models.TestCase.model_validate(
        {
            "id": "tc-1",
            "title": "Login",
            "goal": "Log in",
            "expected": ["Dashboard is shown"],
            "data": {"password": "{{TEST_PASSWORD}}"},
            "tags": ["smoke"],
        }
    )

    assert case.rule_ids == []


def test_test_case_cleans_and_dedupes_rule_ids() -> None:
    case = models.TestCase(
        id="tc-1",
        title="Login",
        goal="Log in",
        expected=["Dashboard is shown"],
        rule_ids=[
            " VENDOR-ADD-1 ",
            "VENDOR-ADD-2",
            "",
            "VENDOR-ADD-1",
            "  ",
            "VENDOR-ADD-3",
        ],
    )

    assert case.rule_ids == ["VENDOR-ADD-1", "VENDOR-ADD-2", "VENDOR-ADD-3"]


@pytest.mark.parametrize(
    "bad_rule_ids",
    ["VENDOR-ADD-1", 42, {"VENDOR-ADD-1": True}],
)
def test_test_case_rejects_non_list_rule_ids(bad_rule_ids: object) -> None:
    with pytest.raises(ValidationError, match="rule_ids"):
        models.TestCase.model_validate(
            {
                "id": "tc-1",
                "title": "Login",
                "goal": "Log in",
                "expected": ["Dashboard is shown"],
                "rule_ids": bad_rule_ids,
            }
        )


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


def test_network_watch_normalises_method_and_strips() -> None:
    watch = models.NetworkWatch.model_validate(
        {"method": " post ", "url_pattern": " /vendor/products ", "mode": "contains"}
    )

    assert watch.method == "POST"
    assert watch.url_pattern == "/vendor/products"
    assert watch.mode == "contains"


def test_network_watch_rejects_invalid_mode_and_regex() -> None:
    with pytest.raises(ValidationError, match="mode"):
        models.NetworkWatch.model_validate({"method": "POST", "url_pattern": "/x", "mode": "glob"})

    with pytest.raises(ValidationError, match="invalid url_pattern regex"):
        models.NetworkWatch.model_validate({"method": "POST", "url_pattern": "(", "mode": "regex"})


def test_network_watch_defaults_to_an_absent_request() -> None:
    watch = models.NetworkWatch.model_validate(
        {"method": "POST", "url_pattern": "/vendor/products"}
    )

    assert watch.expect == "absent"
    assert watch.status is None


def test_network_watch_accepts_an_expected_request_with_a_status() -> None:
    watch = models.NetworkWatch.model_validate(
        {
            "method": "post",
            "url_pattern": "/vendor/products",
            "expect": "present",
            "status": 201,
        }
    )

    assert watch.expect == "present"
    assert watch.status == 201


def test_network_watch_rejects_a_status_on_an_absent_request() -> None:
    with pytest.raises(ValidationError, match="status is only valid"):
        models.NetworkWatch.model_validate(
            {
                "method": "POST",
                "url_pattern": "/vendor/products",
                "status": 201,
            }
        )


def test_network_watch_rejects_an_unknown_expectation() -> None:
    with pytest.raises(ValidationError, match="expect"):
        models.NetworkWatch.model_validate(
            {
                "method": "POST",
                "url_pattern": "/vendor/products",
                "expect": "maybe",
            }
        )


def test_story_accepts_network_watch_and_human_actions_in_order() -> None:
    story = make_story(
        network_watch=[
            {"method": "POST", "url_pattern": "/vendor/products", "description": "no create"},
            {"method": "put", "url_pattern": "/vendor/products", "mode": "equals"},
        ],
        human_actions=["Attach a product image from disk.", "Upload the file."],
    )

    assert [watch.method for watch in story.network_watch] == ["POST", "PUT"]
    assert story.network_watch[0].description == "no create"
    assert story.network_watch[1].mode == "equals"
    assert story.human_actions == ["Attach a product image from disk.", "Upload the file."]
