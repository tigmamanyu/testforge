"""Unit tests for JUnit XML reports (M8)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path

from webtest_agent.models import RunReport, StepResult
from webtest_agent.models import TestResult as ResultModel
from webtest_agent.models import TestStatus as Status
from webtest_agent.reporting.junit_report import (
    build_junit_tree,
    write_junit_report,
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


def test_junit_maps_pass_fail_and_error() -> None:
    root = build_junit_tree(make_report())

    assert root.tag == "testsuites"
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.get("tests") == "3"
    assert suite.get("failures") == "1"
    assert suite.get("errors") == "1"
    assert suite.get("skipped") == "0"
    assert suite.get("time") == "2.400"

    cases = suite.findall("testcase")
    assert [case.get("name") for case in cases] == [
        "tc-01-login: Valid login",
        "tc-02-invalid: Invalid password",
        "tc-03-error: Network error",
    ]
    assert cases[0].find("failure") is None
    assert cases[1].find("failure") is not None
    assert cases[2].find("error") is not None
    assert cases[0].find("system-out") is not None


def test_junit_includes_redacted_step_evidence() -> None:
    report = make_report()
    report.results[1].reason = "the password hunter2 was rejected"
    report.results[1].steps = [
        StepResult(
            index=0,
            tool="fill",
            arguments={"selector": "#password", "text": "hunter2"},
            ok=True,
            duration_ms=25,
            url="http://localhost:5173/login",
        ),
        StepResult(
            index=1,
            tool="assert_visible",
            arguments={"selector": "#error"},
            ok=False,
            error="the error message was not visible",
        ),
    ]

    root = build_junit_tree(
        report, redactor=SecretRedactor({PLACEHOLDER_PASSWORD: "hunter2"})
    )
    suite = root.find("testsuite")
    assert suite is not None
    failure = suite.findall("testcase")[1].find("failure")
    assert failure is not None
    assert failure.get("message") is not None
    assert "hunter2" not in ET.tostring(root, encoding="unicode")
    assert PLACEHOLDER_PASSWORD in failure.get("message", "")
    assert "#01 fill ok" in (failure.text or "")
    assert "#02 assert_visible failed" in (failure.text or "")


def test_junit_escapes_xml_and_removes_illegal_control_characters() -> None:
    report = make_report()
    report.results[0].title = 'A < B & "C" > D'
    report.results[0].reason = "reason with <markup> & \x00 control"

    root = build_junit_tree(report)
    raw = ET.tostring(root, encoding="unicode")

    assert "A &lt; B &amp; &quot;C&quot; &gt; D" in raw
    assert "\x00" not in raw
    parsed = ET.fromstring(raw)
    first = parsed.find("testsuite").findall("testcase")[0]
    assert first.get("name") == 'tc-01-login: A < B & "C" > D'


def test_junit_writes_the_file_with_an_xml_declaration(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "junit.xml"

    written = write_junit_report(make_report(), target)

    assert written == target
    text = target.read_text(encoding="utf-8")
    assert text.startswith("<?xml version='1.0' encoding='utf-8'?>")
    assert not target.with_name("junit.xml.tmp").exists()
    root = ET.parse(target).getroot()
    assert root.get("tests") == "3"


def test_junit_handles_an_empty_report() -> None:
    report = RunReport(
        run_id="empty",
        spec_id="login-smoke",
        base_url="http://localhost:5173",
    )

    root = build_junit_tree(report)
    suite = root.find("testsuite")

    assert suite is not None
    assert suite.get("tests") == "0"
    assert suite.findall("testcase") == []


def test_junit_uses_a_custom_suite_name() -> None:
    root = build_junit_tree(make_report(), suite_name="nightly")

    assert root.get("name") == "nightly"
    assert root.find("testsuite").get("name") == "nightly"
