"""Pydantic models shared across webtest-agent.

These models are the contract between the spec loader, the generator, the
harness and the reporters. They contain no I/O or framework imports so they
stay cheap to validate in unit tests.

Two verdicts are intentionally kept apart: :class:`TestResult` (and therefore
:class:`RunReport`) describes the application under test, while
``RunReport.audit`` holds the agentest verdict about the testing agent.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Self
from urllib.parse import urljoin, urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

NonEmptyStr = Annotated[str, Field(min_length=1)]

# Ids end up in folder names (``runs/<ts>/artifacts/<case_id>``), so keep them
# free of spaces and path separators.
Identifier = Annotated[str, Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")]


def utcnow() -> datetime:
    """Return the current time as an aware UTC datetime."""
    return datetime.now(UTC)


def validate_http_url(value: str) -> str:
    """Validate an absolute http(s) URL and return it unchanged.

    Shared by the spec loader and the runtime settings so both reject the same
    bad values (missing scheme, embedded credentials, fragments).
    """
    candidate = value.strip()
    parts = urlsplit(candidate)
    if parts.scheme not in {"http", "https"}:
        raise ValueError("must be an absolute http(s) URL, e.g. http://localhost:5173")
    if not parts.netloc:
        raise ValueError("must include a host, e.g. http://localhost:5173")
    if parts.username or parts.password:
        raise ValueError("must not embed credentials; use TEST_USERNAME/TEST_PASSWORD instead")
    if parts.fragment:
        raise ValueError("must not contain a fragment")
    return candidate


def format_validation_error(error: ValidationError, *, source: str | None = None) -> str:
    """Render a Pydantic error as a short, readable, multi-line message."""
    heading = f"Invalid {source}" if source else "Validation failed"
    lines = [f"{heading}:"]
    for item in error.errors():
        location = ".".join(str(part) for part in item["loc"]) or "<root>"
        lines.append(f"  - {location}: {item['msg']}")
    return "\n".join(lines)


def _dedupe(values: list[str]) -> list[str]:
    """Drop blanks and duplicates while preserving order."""
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _SpecModel(BaseModel):
    """Base for spec-facing models.

    Specs evolve independently of the agent, so unknown keys are preserved
    rather than rejected. A newer YAML file therefore still loads on an older
    checkout; required fields keep their strict validation.
    """

    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)


class Expectation(_SpecModel):
    """Observable outcome attached to one acceptance criterion.

    ``url_path`` and ``text_visible`` map directly onto the ``assert_url`` and
    ``assert_text`` browser tools. Unknown keys are kept so a spec can carry a
    future assertion type without breaking the loader.
    """

    url_path: NonEmptyStr | None = None
    text_visible: NonEmptyStr | None = None


class Hints(_SpecModel):
    """Navigation hints that keep the agent from exploring unrelated pages."""

    known_routes: dict[str, NonEmptyStr] = Field(default_factory=dict)
    out_of_scope: list[str] = Field(default_factory=list)

    @field_validator("out_of_scope")
    @classmethod
    def _clean_out_of_scope(cls, values: list[str]) -> list[str]:
        return _dedupe([value.strip() for value in values])


class Limits(_SpecModel):
    """Per-spec overrides for runtime limits."""

    max_steps: int | None = Field(default=None, ge=1, le=200)


class NetworkWatch(_SpecModel):
    """A request the story expects to be sent, or expects not to be sent.

    ``expect`` defaults to ``"absent"``, so existing specs keep their
    "forbidden request" meaning. A ``"present"`` entry is a positive assertion
    and may carry the HTTP ``status`` the response must have. ``status`` is
    meaningless for a forbidden request and is rejected there.
    """

    method: NonEmptyStr
    url_pattern: NonEmptyStr
    mode: Literal["contains", "equals", "regex"] = "contains"
    expect: Literal["present", "absent"] = "absent"
    status: int | None = Field(default=None, ge=100, le=599)
    description: str = ""

    @field_validator("method")
    @classmethod
    def _normalise_method(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("mode")
    @classmethod
    def _valid_mode(cls, value: str) -> str:
        if value not in {"contains", "equals", "regex"}:
            raise ValueError("mode must be contains, equals or regex")
        return value

    @model_validator(mode="after")
    def _valid_watch(self) -> NetworkWatch:
        if self.mode == "regex":
            try:
                re.compile(self.url_pattern)
            except re.error as error:
                raise ValueError(f"invalid url_pattern regex: {error}") from error
        if self.status is not None and self.expect != "present":
            raise ValueError("status is only valid when expect is 'present'")
        return self


class AcceptanceCriterion(_SpecModel):
    """One testable acceptance criterion from a story spec."""

    id: Identifier
    criterion: NonEmptyStr
    expect: Expectation | None = None


class Story(_SpecModel):
    """A user story plus its acceptance criteria and test data."""

    id: Identifier
    title: NonEmptyStr
    base_url: NonEmptyStr
    start_path: str | None = None
    user_story: NonEmptyStr
    preconditions: list[str] = Field(default_factory=list)
    acceptance_criteria: Annotated[list[AcceptanceCriterion], Field(min_length=1)]
    test_data: dict[str, Any] = Field(default_factory=dict)
    network_watch: list[NetworkWatch] = Field(default_factory=list)
    human_actions: list[NonEmptyStr] = Field(default_factory=list)
    hints: Hints = Field(default_factory=Hints)
    limits: Limits = Field(default_factory=Limits)
    tags: list[str] = Field(default_factory=list)

    @field_validator("base_url")
    @classmethod
    def _valid_base_url(cls, value: str) -> str:
        return validate_http_url(value)

    @field_validator("start_path")
    @classmethod
    def _valid_start_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        candidate = value.strip()
        if not candidate:
            return None
        if candidate.startswith("//"):
            raise ValueError(
                "must be a site-relative path such as /login or an absolute http(s) URL"
            )
        if candidate.startswith("/"):
            return candidate
        return validate_http_url(candidate)

    @field_validator("preconditions")
    @classmethod
    def _clean_preconditions(cls, values: list[str]) -> list[str]:
        return _dedupe([value.strip() for value in values])

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, tags: list[str]) -> list[str]:
        return _dedupe([tag.strip() for tag in tags])

    @model_validator(mode="after")
    def _unique_criteria(self) -> Self:
        seen: set[str] = set()
        duplicates: set[str] = set()
        for criterion in self.acceptance_criteria:
            if criterion.id in seen:
                duplicates.add(criterion.id)
            seen.add(criterion.id)
        if duplicates:
            listed = ", ".join(sorted(duplicates))
            raise ValueError(f"duplicate acceptance criterion id(s): {listed}")
        return self

    def start_url(self) -> str:
        """Return the absolute first page to open.

        ``start_path`` may be a site-relative path (``/login``) or an absolute
        URL. Without one, the story's ``base_url`` is the starting point.
        """
        if not self.start_path:
            return self.base_url
        return urljoin(self.base_url, self.start_path)

    def effective_max_steps(self, default: int) -> int:
        """Return the per-spec step budget, falling back to ``default``."""
        if self.limits.max_steps is None:
            return default
        return self.limits.max_steps


class TestCase(_Model):
    """A single generated (and human-approved) test case."""

    id: Identifier
    title: NonEmptyStr
    goal: NonEmptyStr
    preconditions: list[str] = Field(default_factory=list)
    expected: Annotated[list[NonEmptyStr], Field(min_length=1)]
    data: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    rule_ids: list[str] = Field(default_factory=list)

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, tags: list[str]) -> list[str]:
        return _dedupe([tag.strip() for tag in tags])

    @field_validator("rule_ids")
    @classmethod
    def _clean_rule_ids(cls, ids: list[str]) -> list[str]:
        return _dedupe([value.strip() for value in ids])


class Step(_Model):
    """A tool call the agent decided to make."""

    index: int = Field(ge=0)
    tool: NonEmptyStr
    arguments: dict[str, Any] = Field(default_factory=dict)
    rationale: str | None = None


class StepResult(Step):
    """The outcome of executing a :class:`Step`."""

    ok: bool
    error: str | None = None
    url: str | None = None
    duration_ms: int | None = Field(default=None, ge=0)


class ApprovalScope(StrEnum):
    """How long a human approval lasts."""

    ONCE = "once"
    CASE = "case"
    RUN = "run"


class ApprovalSource(StrEnum):
    """Where an approval decision came from.

    Only a human can produce a granted decision: the console prompt, the
    ``--approve`` flag, or (fail-closed) the non-interactive denier. Nothing
    derived from a story, a generated case or the model output may set these.
    """

    PROMPT = "prompt"
    PREAPPROVAL = "preapproval"
    NON_INTERACTIVE = "non_interactive"


class ApprovalRecord(_Model):
    """One human decision about a blocked action category.

    Persisted as a ``record_type: "approval"`` row in ``steps.jsonl`` and
    emitted as an ``agentest.approval`` span. ``target`` is the redacted action
    text the pattern matched, which is what makes the audit traceable without
    exposing an argument value.
    """

    case_id: str = ""
    step: int = Field(ge=0)
    tool: NonEmptyStr
    label: NonEmptyStr
    granted: bool
    scope: ApprovalScope | None = None
    approver: str = ""
    reason: str = ""
    source: ApprovalSource
    policy_version: NonEmptyStr
    target: str = ""
    timestamp: datetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _denied_has_no_scope(self) -> Self:
        if self.granted and self.scope is None:
            raise ValueError("a granted approval needs a scope")
        if not self.granted and self.scope is not None:
            raise ValueError("a denied approval cannot carry a scope")
        return self



class TestStatus(StrEnum):
    """Final classification of a test case."""

    PASS = "pass"
    FAIL = "fail"
    ERROR = "error"


class TestResult(_Model):
    """The outcome of one test case, including its step log."""

    case_id: Identifier
    title: NonEmptyStr
    status: TestStatus
    reason: str | None = None
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
    duration_ms: int | None = Field(default=None, ge=0)
    steps: list[StepResult] = Field(default_factory=list)
    approvals: list[ApprovalRecord] = Field(default_factory=list)
    artifacts_dir: str | None = None
    error: str | None = None
    attempts: int = Field(default=1, ge=1)

    @field_validator("started_at", "finished_at")
    @classmethod
    def _as_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _timestamps_in_order(self) -> Self:
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("finished_at must not be earlier than started_at")
        return self

    @property
    def passed(self) -> bool:
        return self.status is TestStatus.PASS


class RunReport(_Model):
    """Everything a single run produced: app results plus the agent audit.

    ``results`` is the app verdict. ``audit`` is the agentest verdict and is
    never folded into the counts below.
    """

    run_id: NonEmptyStr
    spec_id: Identifier
    base_url: NonEmptyStr
    model: str | None = None
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
    results: list[TestResult] = Field(default_factory=list)
    audit: dict[str, Any] | None = None

    @field_validator("base_url")
    @classmethod
    def _valid_base_url(cls, value: str) -> str:
        return validate_http_url(value)

    @field_validator("started_at", "finished_at")
    @classmethod
    def _as_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _unique_results(self) -> Self:
        seen: set[str] = set()
        duplicates: set[str] = set()
        for result in self.results:
            if result.case_id in seen:
                duplicates.add(result.case_id)
            seen.add(result.case_id)
        if duplicates:
            listed = ", ".join(sorted(duplicates))
            raise ValueError(f"duplicate test result for case id(s): {listed}")
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("finished_at must not be earlier than started_at")
        return self

    @property
    def total_count(self) -> int:
        return len(self.results)

    @property
    def passed_count(self) -> int:
        return sum(1 for result in self.results if result.status is TestStatus.PASS)

    @property
    def failed_count(self) -> int:
        return sum(1 for result in self.results if result.status is TestStatus.FAIL)

    @property
    def error_count(self) -> int:
        return sum(1 for result in self.results if result.status is TestStatus.ERROR)

    def summary(self) -> dict[str, int]:
        """Return the app-verdict counts (never the agent audit)."""
        return {
            "total": self.total_count,
            "passed": self.passed_count,
            "failed": self.failed_count,
            "errors": self.error_count,
        }

    def approval_summary(self) -> dict[str, int]:
        """Count human approval decisions across every case.

        ``requested`` is the number of recorded decisions (one per prompt or
        pre-approval), so it always equals ``granted + denied``.
        """
        records = [record for result in self.results for record in result.approvals]
        granted = sum(1 for record in records if record.granted)
        return {
            "requested": len(records),
            "granted": granted,
            "denied": len(records) - granted,
            "once": sum(
                1
                for record in records
                if record.granted and record.scope is ApprovalScope.ONCE
            ),
            "case": sum(
                1
                for record in records
                if record.granted and record.scope is ApprovalScope.CASE
            ),
            "run": sum(
                1
                for record in records
                if record.granted and record.scope is ApprovalScope.RUN
            ),
        }
