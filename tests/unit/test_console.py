"""Unit tests for the Rich live console and summary (M8)."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta

from rich.console import Console

from webtest_agent.models import RunReport, StepResult
from webtest_agent.models import TestCase as CaseModel
from webtest_agent.models import TestResult as ResultModel
from webtest_agent.models import TestStatus as Status
from webtest_agent.reporting.console import RunConsole, print_summary, render_summary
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
            ),
            ResultModel(
                case_id="tc-02-invalid",
                title="Invalid password",
                status=Status.FAIL,
                reason="An error message was not shown.",
                duration_ms=800,
            ),
        ],
    )


def make_case() -> CaseModel:
    return CaseModel(
        id="tc-01-login",
        title="Valid login",
        goal="Log in.",
        expected=["The dashboard is shown."],
    )


def make_console() -> tuple[Console, io.StringIO]:
    stream = io.StringIO()
    console = Console(
        file=stream,
        width=120,
        force_terminal=False,
        color_system=None,
    )
    return console, stream


def test_live_panel_shows_tool_arguments_and_redacts_secrets() -> None:
    console, stream = make_console()
    view = RunConsole(
        console=console,
        redactor=SecretRedactor({PLACEHOLDER_PASSWORD: "hunter2"}),
        use_live=False,
    ).configure(
        run_id="run-1",
        spec_id="login-smoke",
        base_url="http://localhost:5173",
        cases=[make_case()],
        model="gemini-test",
    )

    view.on_step(
        "tc-01-login",
        StepResult(
            index=0,
            tool="fill",
            arguments={"selector": "#password", "text": "hunter2"},
            ok=True,
            duration_ms=12,
        ),
    )
    console.print(view.render())
    output = stream.getvalue()

    assert "fill" in output
    assert PLACEHOLDER_PASSWORD in output
    assert "hunter2" not in output
    assert "ok" in output
    assert "1/1" in output


def test_live_panel_shows_failed_steps() -> None:
    console, stream = make_console()
    view = RunConsole(console=console, use_live=False).configure(
        run_id="run-1",
        spec_id="login-smoke",
        base_url="http://localhost:5173",
        cases=[make_case()],
    )

    view.on_step(
        "tc-01-login",
        StepResult(
            index=0,
            tool="assert_visible",
            arguments={"selector": "#error"},
            ok=False,
            error="the error message was not visible",
        ),
    )
    console.print(view.render())
    output = stream.getvalue()

    assert "assert_visible" in output
    assert "failed" in output
    assert "not visible" in output


def test_finish_prints_the_final_panel_and_summary() -> None:
    console, stream = make_console()
    view = RunConsole(console=console, use_live=False).configure(
        run_id="run-1",
        spec_id="login-smoke",
        base_url="http://localhost:5173",
        cases=[make_case()],
    )

    view.on_case(make_report().results[0])
    view.finish(make_report())
    output = stream.getvalue()

    assert "Run summary" in output
    assert "run-1" in output
    assert "1 passed" in output
    assert "1 failed" in output
    assert "tc-01-login" in output
    assert "PASS" in output
    assert "FAIL" in output


def test_finish_is_idempotent() -> None:
    console, stream = make_console()
    view = RunConsole(console=console, use_live=False)
    report = make_report()

    view.finish(report)
    first = stream.getvalue()
    view.finish(report)
    second = stream.getvalue()

    assert second == first


def test_render_summary_keeps_the_agent_audit_separate() -> None:
    console, stream = make_console()
    report = make_report()
    report.audit = {"verdict": "ok"}

    console.print(render_summary(report))
    output = stream.getvalue()

    assert "Agent audit attached" in output
    assert report.summary() == {"total": 2, "passed": 1, "failed": 1, "errors": 0}


def test_print_summary_redacts_dynamic_text() -> None:
    console, stream = make_console()
    report = make_report()
    report.results[1].reason = "the password hunter2 was rejected"

    print_summary(
        report,
        console=console,
        redactor=SecretRedactor({PLACEHOLDER_PASSWORD: "hunter2"}),
    )
    output = stream.getvalue()

    assert "hunter2" not in output
    assert PLACEHOLDER_PASSWORD in output


def test_run_console_validates_its_options() -> None:
    import pytest

    with pytest.raises(ValueError, match="max_steps"):
        RunConsole(max_steps=0)
    with pytest.raises(ValueError, match="refresh_per_second"):
        RunConsole(refresh_per_second=0)
