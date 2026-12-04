"""JSON run reports (M8).

The harness already writes a partial ``results.json`` after every case so an
interrupted run leaves a readable file behind. This module is the reporting
boundary around that file:

* :func:`write_json_report` renders the final payload, adds the app-verdict
  summary, redacts secrets once more and replaces the file atomically;
* :func:`load_json_report` validates a report from disk for ``webtest-agent
  report`` and rejects malformed or empty run folders with a readable message.

The two verdicts stay separate: ``summary`` describes the application under
test, while the optional ``audit`` key is the agentest verdict about the
testing agent.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from webtest_agent.models import RunReport, format_validation_error
from webtest_agent.reporting import ReportError
from webtest_agent.safety.redact import SecretRedactor

RESULTS_FILENAME = "results.json"


def report_payload(
    report: RunReport, *, redactor: SecretRedactor | None = None
) -> dict[str, Any]:
    """Return the JSON payload for ``report``.

    The payload mirrors ``runs/<id>/results.json`` and adds a human-readable
    ``summary`` block. It is intentionally a plain dictionary so callers can
    inspect or extend it without reaching into Pydantic internals.
    """
    payload = report.model_dump(mode="json")
    payload["summary"] = report.summary()
    return (redactor or SecretRedactor()).redact_data(payload)


def write_json_report(
    report: RunReport,
    path: Path | str,
    *,
    redactor: SecretRedactor | None = None,
) -> Path:
    """Write ``report`` as indented JSON to ``path`` and return the path."""
    target = Path(path)
    text = json.dumps(
        report_payload(report, redactor=redactor),
        ensure_ascii=False,
        indent=2,
        default=str,
    )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f"{target.name}.tmp")
        temporary.write_text(text + "\n", encoding="utf-8")
        os.replace(temporary, target)
    except OSError as error:
        raise ReportError(f"could not write JSON report {target}: {error}") from error
    return target


def load_json_report(path: Path | str) -> tuple[RunReport, Path]:
    """Load and validate a run report.

    ``path`` may point at a run folder (``results.json`` is used) or directly
    at the JSON file. Reporting-only keys such as ``summary`` are ignored so a
    file written by :func:`write_json_report` can be read back.
    """
    source = Path(path)
    target = source / RESULTS_FILENAME if source.is_dir() else source

    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise ReportError(
            f"No results file found at {target}. Run `webtest-agent run` first."
        ) from error
    except OSError as error:
        raise ReportError(f"could not read run report {target}: {error}") from error

    try:
        raw = json.loads(text)
    except json.JSONDecodeError as error:
        raise ReportError(f"run report {target} is not valid JSON: {error}") from error

    if not isinstance(raw, dict):
        raise ReportError(
            f"run report {target} must contain a JSON object, got {type(raw).__name__}"
        )

    data = dict(raw)
    # ``summary`` is produced by write_json_report for humans; it is derived,
    # not part of the RunReport model, so drop it before strict validation.
    data.pop("summary", None)
    try:
        report = RunReport.model_validate(data)
    except ValidationError as error:
        raise ReportError(
            format_validation_error(error, source=f"run report {target}")
        ) from error
    return report, target
