"""Run and per-case artifact storage (M6).

Every execution writes one folder under ``runs/`` (PLAN.md §4)::

    runs/<run_id>/
    ├── cases.json              # the approved cases this run executed
    ├── results.json            # the RunReport, rewritten after each case
    ├── junit.xml               # written by the reporter (M8)
    ├── traces/                 # OTel JSONL (M9)
    ├── artifacts/<case_id>/
    │   ├── steps.jsonl         # one redacted StepResult per line
    │   ├── trace.zip           # Playwright trace (trace-<n>.zip on retries)
    │   └── failure.png         # screenshot of a failed/erroring page
    └── audit/                  # agentest output (M9)

This module only knows about paths and JSON/JSONL files. It does not start a
browser: the runner passes a live session to :meth:`CaseArtifacts.capture_screenshot`.

Case ids are validated for the spec and report layers, but they may contain
characters that are invalid in a Windows path (``:``), so folder names are
sanitised and de-duplicated. The original id always stays in the JSON records.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from webtest_agent.models import ApprovalRecord, RunReport, StepResult, TestCase
from webtest_agent.safety.redact import SecretRedactor

if TYPE_CHECKING:
    from webtest_agent.browser.session import BrowserSession

_UNSAFE_PATH_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
# Windows refuses to create these names, with or without an extension.
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{index}" for index in range(1, 10)),
        *(f"lpt{index}" for index in range(1, 10)),
    }
)


class ArtifactError(RuntimeError):
    """Raised when the run folder or an artifact file cannot be created."""


def utc_stamp(moment: datetime | None = None) -> str:
    """Return a folder-safe UTC timestamp such as ``20260101T120000Z``."""
    current = moment or datetime.now(UTC)
    return current.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def safe_name(value: str, *, fallback: str = "case") -> str:
    """Turn an arbitrary id into a single, cross-platform folder name."""
    candidate = _UNSAFE_PATH_CHARS.sub("_", value.strip()).strip(" .")
    if not candidate:
        candidate = fallback
    root = candidate.split(".", 1)[0].lower()
    if root in _WINDOWS_RESERVED_NAMES:
        candidate = f"{candidate}_{fallback}"
    return candidate


@dataclass(slots=True)
class CaseArtifacts:
    """Artifact paths for one case, plus redacted JSONL step logging."""

    case_id: str
    directory: Path
    redactor: SecretRedactor

    @property
    def steps_path(self) -> Path:
        return self.directory / "steps.jsonl"

    def trace_path(self, attempt: int = 1) -> Path:
        """Playwright trace for ``attempt``.

        The first attempt keeps the canonical ``trace.zip``; a retry writes a
        separate file so the failing trace is not overwritten.
        """
        if attempt <= 1:
            return self.directory / "trace.zip"
        return self.directory / f"trace-{attempt}.zip"

    def screenshot_path(self, attempt: int = 1) -> Path:
        """Screenshot of a failed/erroring attempt."""
        if attempt <= 1:
            return self.directory / "failure.png"
        return self.directory / f"failure-{attempt}.png"

    def ensure_directory(self) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        return self.directory

    def append_step(self, step: StepResult, *, attempt: int = 1) -> None:
        """Append one redacted step record to ``steps.jsonl``.

        The attempt number is included because a retry appends to the same
        file, so a reader can tell the two execution attempts apart.
        ``record_type`` distinguishes a tool step from an approval decision,
        which shares the file so the two stay in execution order.
        """
        payload = {
            "attempt": attempt,
            "record_type": "step",
            **step.model_dump(mode="json"),
        }
        self._append_record(payload)

    def append_approval(self, record: ApprovalRecord, *, attempt: int = 1) -> None:
        """Append one human approval decision to ``steps.jsonl``.

        The record is already redacted by the guardrail; redaction runs again
        as defence in depth. It never contains a raw argument value.
        """
        payload = {
            "attempt": attempt,
            "record_type": "approval",
            **record.model_dump(mode="json"),
        }
        self._append_record(payload)

    def _append_record(self, payload: dict[str, Any]) -> None:
        record = self.redactor.redact_data(payload)
        line = json.dumps(record, ensure_ascii=False, default=str)
        self.ensure_directory()
        with self.steps_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def capture_screenshot(
        self, session: BrowserSession, *, attempt: int = 1
    ) -> Path | None:
        """Save a viewport screenshot from a live session.

        Screenshot failures are non-fatal: a crashed page must not turn an
        already-recorded verdict into a second, unrelated error.
        """
        target = self.screenshot_path(attempt)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            session.page.screenshot(path=str(target))
        except Exception:  # a dead page cannot be captured
            return None
        return target


@dataclass(slots=True)
class RunArtifacts:
    """The run folder and its known artifact locations."""

    root: Path
    run_id: str
    redactor: SecretRedactor = field(default_factory=SecretRedactor)
    _case_names: dict[str, str] = field(default_factory=dict, init=False, repr=False)

    @classmethod
    def create(
        cls,
        runs_dir: Path | str | None = None,
        *,
        run_id: str | None = None,
        redactor: SecretRedactor | None = None,
    ) -> RunArtifacts:
        """Create the run folder, choosing a fresh timestamp when needed."""
        base = Path(runs_dir) if runs_dir is not None else Path("runs")
        requested = safe_name(run_id, fallback="run") if run_id else utc_stamp()

        root = base / requested
        suffix = 2
        while root.exists():
            root = base / f"{requested}-{suffix}"
            suffix += 1

        try:
            for path in (
                root,
                root / "artifacts",
                root / "traces",
                root / "audit",
            ):
                path.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise ArtifactError(f"could not create run folder {root}: {error}") from error

        return cls(root=root, run_id=root.name, redactor=redactor or SecretRedactor())

    @property
    def cases_path(self) -> Path:
        return self.root / "cases.json"

    @property
    def results_path(self) -> Path:
        return self.root / "results.json"

    @property
    def junit_path(self) -> Path:
        """Reserved for the JUnit reporter (M8)."""
        return self.root / "junit.xml"

    @property
    def traces_dir(self) -> Path:
        return self.root / "traces"

    @property
    def artifacts_dir(self) -> Path:
        return self.root / "artifacts"

    @property
    def audit_dir(self) -> Path:
        return self.root / "audit"

    def case(self, case_id: str) -> CaseArtifacts:
        """Return the artifact folder for ``case_id``.

        Folder names are sanitised and de-duplicated so two distinct ids such
        as ``login:1`` and ``login_1`` never share a directory.
        """
        name = self._case_names.get(case_id)
        if name is None:
            base = safe_name(case_id)
            name = base
            used = set(self._case_names.values())
            suffix = 2
            while name in used:
                name = f"{base}-{suffix}"
                suffix += 1
            self._case_names[case_id] = name
        return CaseArtifacts(
            case_id=case_id,
            directory=self.artifacts_dir / name,
            redactor=self.redactor,
        )

    def write_cases(
        self,
        cases: Sequence[TestCase],
        *,
        spec_id: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
    ) -> Path:
        """Write the approved cases (and run metadata) to ``cases.json``."""
        payload: dict[str, Any] = {
            "run_id": self.run_id,
            "spec_id": spec_id,
            "base_url": base_url,
            "model": model,
            "case_count": len(cases),
            "cases": [case.model_dump(mode="json") for case in cases],
        }
        return self._write_json(self.cases_path, payload)

    def write_results(self, report: RunReport) -> Path:
        """Write the current :class:`RunReport` to ``results.json``.

        The runner calls this after every case, so an interrupted run still
        leaves a readable partial report behind.
        """
        return self._write_json(self.results_path, report.model_dump(mode="json"))

    def _write_json(self, path: Path, payload: Mapping[str, Any]) -> Path:
        safe_payload = self.redactor.redact_data(dict(payload))
        text = json.dumps(safe_payload, ensure_ascii=False, indent=2, default=str)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f"{path.name}.tmp")
            temporary.write_text(text + "\n", encoding="utf-8")
            os.replace(temporary, path)
        except OSError as error:
            raise ArtifactError(f"could not write {path}: {error}") from error
        return path
