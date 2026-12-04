"""JUnit XML reports (M8).

One ``testsuite`` is emitted for the run. A case with status ``fail`` becomes a
``<failure>`` (the application's verdict), while status ``error`` becomes an
``<error>`` (the harness could not decide). Both include the reason, attempt
count and redacted step log as text, so CI can show evidence without opening
the run folder.
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from webtest_agent.models import RunReport, StepResult, TestResult, TestStatus
from webtest_agent.reporting import ReportError
from webtest_agent.safety.redact import SecretRedactor

JUNIT_FILENAME = "junit.xml"

# XML 1.0 forbids most C0 control characters, even when escaped. Page text and
# Playwright errors occasionally contain them, so strip rather than emit an
# invalid report.
_ILLEGAL_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def write_junit_report(
    report: RunReport,
    path: Path | str,
    *,
    redactor: SecretRedactor | None = None,
    suite_name: str | None = None,
) -> Path:
    """Write ``report`` as JUnit XML to ``path`` and return the path."""
    target = Path(path)
    root = build_junit_tree(report, redactor=redactor, suite_name=suite_name)
    ET.indent(root, space="  ")
    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f"{target.name}.tmp")
        temporary.write_bytes(data + b"\n")
        os.replace(temporary, target)
    except OSError as error:
        raise ReportError(f"could not write JUnit report {target}: {error}") from error
    return target


def build_junit_tree(
    report: RunReport,
    *,
    redactor: SecretRedactor | None = None,
    suite_name: str | None = None,
) -> ET.Element:
    """Build the ``<testsuites>`` element for ``report``."""
    safe = redactor or SecretRedactor()
    summary = report.summary()
    suite = suite_name or f"webtest_agent.{report.spec_id}"
    total_seconds = _total_seconds(report)

    root = ET.Element(
        "testsuites",
        {
            "name": _clean(safe.redact(suite)),
            "tests": str(summary["total"]),
            "failures": str(summary["failed"]),
            "errors": str(summary["errors"]),
            "time": f"{total_seconds:.3f}",
        },
    )
    testsuite = ET.SubElement(
        root,
        "testsuite",
        {
            "name": _clean(safe.redact(suite)),
            "tests": str(summary["total"]),
            "failures": str(summary["failed"]),
            "errors": str(summary["errors"]),
            "skipped": "0",
            "time": f"{total_seconds:.3f}",
            "timestamp": report.started_at.isoformat(),
        },
    )

    for result in report.results:
        _add_testcase(testsuite, report, result, safe)
    return root


def _add_testcase(
    parent: ET.Element,
    report: RunReport,
    result: TestResult,
    redactor: SecretRedactor,
) -> None:
    case = ET.SubElement(
        parent,
        "testcase",
        {
            "name": _clean(redactor.redact(f"{result.case_id}: {result.title}")),
            "classname": _clean(redactor.redact(f"webtest_agent.{report.spec_id}")),
            "time": _seconds(result.duration_ms),
        },
    )

    if result.status is TestStatus.FAIL:
        failure = ET.SubElement(
            case,
            "failure",
            {
                "message": _short(redactor.redact(result.reason or "test failed")),
                "type": "assertion",
            },
        )
        failure.text = _details(result, redactor)
    elif result.status is TestStatus.ERROR:
        error = ET.SubElement(
            case,
            "error",
            {
                "message": _short(
                    redactor.redact(result.error or result.reason or "test error")
                ),
                "type": "error",
            },
        )
        error.text = _details(result, redactor)

    stdout = ET.SubElement(case, "system-out")
    stdout.text = _steps(result, redactor)


def _details(result: TestResult, redactor: SecretRedactor) -> str:
    """Render the redacted failure/error details shown by a CI runner."""
    lines = [redactor.redact(result.reason or result.error or "no reason recorded")]
    if result.error and result.error != result.reason:
        lines.append(f"error: {redactor.redact(result.error)}")
    lines.append(f"attempts: {result.attempts}")
    if result.duration_ms is not None:
        lines.append(f"duration_ms: {result.duration_ms}")
    if result.artifacts_dir:
        lines.append(f"artifacts: {redactor.redact(result.artifacts_dir)}")
    steps = _steps(result, redactor)
    if steps:
        lines.extend(("", steps))
    return _clean("\n".join(lines))


def _steps(result: TestResult, redactor: SecretRedactor) -> str:
    if not result.steps:
        return ""
    lines: list[str] = []
    for step in result.steps:
        lines.append(_step_line(step, redactor))
    return _clean("\n".join(lines))


def _step_line(step: StepResult, redactor: SecretRedactor) -> str:
    status = "ok" if step.ok else "failed"
    line = f"#{step.index + 1:02d} {step.tool} {status}"
    if step.error:
        line += f": {_short(step.error)}"
    elif step.rationale:
        line += f": {_short(step.rationale)}"
    if step.duration_ms is not None:
        line += f" ({step.duration_ms}ms)"
    if step.url:
        line += f" url={step.url}"
    return redactor.redact(line)


def _short(value: str, *, limit: int = 300) -> str:
    first_line = next((line.strip() for line in str(value).splitlines() if line.strip()), "")
    if len(first_line) > limit:
        return first_line[: limit - 1] + "…"
    return first_line


def _clean(value: str) -> str:
    return _ILLEGAL_XML_CHARS.sub("", value)


def _seconds(duration_ms: int | None) -> str:
    return f"{(duration_ms or 0) / 1000:.3f}"


def _total_seconds(report: RunReport) -> float:
    return sum(result.duration_ms or 0 for result in report.results) / 1000
