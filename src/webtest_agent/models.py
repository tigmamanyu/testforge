"""Pydantic models shared across webtest-agent.

These models are the contract between the spec loader, the generator, the
harness and the reporters. They contain no I/O or framework imports so they
stay cheap to validate in unit tests.

Two verdicts are intentionally kept apart: :class:`TestResult` (and therefore
:class:`RunReport`) describes the application under test, while
``RunReport.audit`` holds the agentest verdict about the testing agent.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Self
from urllib.parse import urlsplit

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


class AcceptanceCriterion(_Model):
    """One testable acceptance criterion from a story spec."""

    id: Identifier
    criterion: NonEmptyStr


class Story(_Model):
    """A user story plus its acceptance criteria and test data."""

    id: Identifier
    title: NonEmptyStr
    base_url: NonEmptyStr
    user_story: NonEmptyStr
    acceptance_criteria: Annotated[list[AcceptanceCriterion], Field(min_length=1)]
    test_data: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)

    @field_validator("base_url")
    @classmethod
    def _valid_base_url(cls, value: str) -> str:
        return validate_http_url(value)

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


class TestCase(_Model):
    """A single generated (and human-approved) test case."""

    id: Identifier
    title: NonEmptyStr
    goal: NonEmptyStr
    preconditions: list[str] = Field(default_factory=list)
    expected: Annotated[list[NonEmptyStr], Field(min_length=1)]
    data: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, tags: list[str]) -> list[str]:
        return _dedupe([tag.strip() for tag in tags])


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
