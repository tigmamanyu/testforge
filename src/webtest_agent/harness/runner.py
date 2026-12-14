"""Sequential test-case harness (M6).

The runner owns the *lifecycle* around the M5 agent loop; the graph still owns
one case's observe/decide/act loop. For every case the harness:

1. opens a fresh browser context with tracing enabled (fresh cookies/storage),
2. runs the case under per-case guardrails (step cap + run timeout),
3. records each step to ``steps.jsonl`` and forwards it to the live console,
4. captures a screenshot when the case fails or errors, then closes the context
   so Playwright writes ``trace.zip``,
5. classifies the case as **pass**, **fail** or **error**.

Only infrastructure errors are retried, and only once (``max_attempts=2`` by
default). A genuine assertion failure is the application's verdict: retrying it
would just buy a different random outcome, so the harness never does (PLAN.md
§6/M6). Step/run limits and configuration errors are deterministic and are not
retried either; a provider outage, a dead browser or a crashed graph is.

The two verdicts stay apart: this module returns a :class:`RunReport` whose
``results`` are the app verdict. The agentest audit is attached later (M9).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

from webtest_agent.agent.graph import ToolCallingModel, run_test_case
from webtest_agent.agent.prompts import PromptConfig
from webtest_agent.browser.session import (
    BrowserManager,
    BrowserSession,
    BrowserSessionConfig,
    short_error,
)
from webtest_agent.config import ConfigError, Settings, get_settings
from webtest_agent.harness.artifacts import CaseArtifacts, RunArtifacts
from webtest_agent.models import (
    ApprovalRecord,
    RunReport,
    StepResult,
    Story,
    TestCase,
    TestResult,
    TestStatus,
    utcnow,
)
from webtest_agent.safety.approval import ApprovalLedger, Approver, RunAbortedError
from webtest_agent.safety.guardrails import Guardrails
from webtest_agent.safety.human import HumanActionPrompt
from webtest_agent.safety.redact import SecretRedactor
from webtest_agent.telemetry.otel import TelemetryRecorder

StepListener = Callable[[str, StepResult], None]
CaseListener = Callable[[TestResult], None]
ApprovalListener = Callable[[ApprovalRecord], None]
ModelFactory = Callable[[], ToolCallingModel]

DEFAULT_MAX_ATTEMPTS: Final = 2

# An ERROR with one of these reasons will not become a different result on a
# retry: the limit or the configuration is deterministic. Everything else --
# provider outage, browser crash, graph failure -- is infrastructure noise.
NON_RETRYABLE_ERROR_MARKERS: Final[tuple[str, ...]] = (
    "step limit reached",
    "run time limit exceeded",
    "needs a model",
    "google_api_key is not set",
    "gemini_model is not set",
    "no allowed hosts configured",
    "at least one allowed host",
    "aborted by human",
    "human reported",
)


class HarnessConfigError(ConfigError):
    """Raised when the harness cannot be configured for a run."""


def is_retryable_error(reason: str | None) -> bool:
    """Return whether an ``ERROR`` reason is an infrastructure failure."""
    if not reason:
        return True
    lowered = reason.lower()
    return not any(marker in lowered for marker in NON_RETRYABLE_ERROR_MARKERS)


@dataclass(slots=True)
class AttemptOutcome:
    """The internal result of one attempt at one test case."""

    status: TestStatus
    reason: str
    steps: tuple[StepResult, ...] = ()
    approvals: tuple[ApprovalRecord, ...] = ()
    error: str | None = None
    duration_ms: int = 0

    @property
    def retryable(self) -> bool:
        return self.status is TestStatus.ERROR and is_retryable_error(self.reason)


class TestRunner:
    """Run a list of approved cases sequentially and record their artifacts."""

    def __init__(
        self,
        *,
        settings: Settings,
        base_url: str,
        spec_id: str,
        artifacts: RunArtifacts,
        story: Story | None = None,
        model_factory: ModelFactory | None = None,
        case_timeout_s: float | None = None,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        headless: bool | None = None,
        manager: BrowserManager | None = None,
        on_step: StepListener | None = None,
        on_case: CaseListener | None = None,
        on_approval: ApprovalListener | None = None,
        redactor: SecretRedactor | None = None,
        telemetry: TelemetryRecorder | None = None,
        approver: Approver | None = None,
        approvals: Iterable[str] = (),
        human_prompt: HumanActionPrompt | None = None,
    ) -> None:
        if max_attempts < 1:
            raise HarnessConfigError("max_attempts must be at least 1")
        if case_timeout_s is not None and case_timeout_s <= 0:
            raise HarnessConfigError("case_timeout_s must be greater than zero")
        if story is not None and story.limits.max_steps is not None:
            settings = settings.model_copy(
                update={"max_steps_per_test": story.limits.max_steps}
            )

        self.settings = settings
        self.base_url = base_url
        self.spec_id = spec_id
        self.artifacts = artifacts
        self.story = story
        self.model_factory = model_factory
        self.case_timeout_s = case_timeout_s or settings.run_timeout_s
        self.max_attempts = max_attempts
        self.headless = settings.headless if headless is None else headless
        self.on_step = on_step
        self.on_case = on_case
        self.on_approval = on_approval
        self.redactor = redactor or artifacts.redactor
        self.telemetry = telemetry or TelemetryRecorder(
            artifacts.traces_dir, redactor=self.redactor
        )
        # No approver and no pre-approval means no HITL channel: guardrails keep
        # their original fail-closed behaviour and no approval record is written.
        preapproved = tuple(approvals)
        self.ledger = (
            ApprovalLedger(approver=approver, approvals=preapproved)
            if approver is not None or preapproved
            else None
        )
        self.human_prompt = human_prompt
        self._aborted = False
        self._manager = manager
        self._owns_manager = manager is None

    def run(self, cases: Sequence[TestCase]) -> RunReport:
        """Execute ``cases`` in order and return the app-verdict report."""
        self._assert_unique_ids(cases)
        self.artifacts.write_cases(
            cases,
            spec_id=self.spec_id,
            base_url=self.base_url,
            model=self.settings.gemini_model,
        )
        report = RunReport(
            run_id=self.artifacts.run_id,
            spec_id=self.spec_id,
            base_url=self.base_url,
            model=self.settings.gemini_model,
        )
        try:
            for index, case in enumerate(cases):
                result = self.run_case(case)
                report.results.append(result)
                # Keep a readable partial report even if a later case kills the run.
                self.artifacts.write_results(report)
                self._notify_case(result)
                if self._aborted:
                    for remaining in cases[index + 1 :]:
                        report.results.append(
                            TestResult(
                                case_id=remaining.id,
                                title=remaining.title,
                                status=TestStatus.ERROR,
                                reason="aborted by human; case not run",
                                error="aborted by human; case not run",
                            )
                        )
                    break
        finally:
            self.close()
            report.finished_at = utcnow()
            self.artifacts.write_results(report)
        return report

    def run_case(self, case: TestCase) -> TestResult:
        """Run one case, with at most one retry for an infrastructure error."""
        started_at = utcnow()
        started = time.perf_counter()
        case_artifacts = self.artifacts.case(case.id)
        if self.ledger is not None:
            self.ledger.begin_case(case.id)
        # Every approval for this case is in the ledger, including one recorded
        # just before an abort (whose attempt outcome never returns). Slice from
        # the case start so a retry does not hide the first attempt's decisions.
        record_start = len(self.ledger.records) if self.ledger is not None else 0
        attempts_used = 0
        outcome = AttemptOutcome(
            status=TestStatus.ERROR,
            reason="the case did not run",
            error="the case did not run",
        )

        for attempt in range(1, self.max_attempts + 1):
            attempts_used = attempt
            try:
                outcome = self._execute_attempt(case, case_artifacts, attempt)
            except RunAbortedError:
                self._aborted = True
                outcome = AttemptOutcome(
                    status=TestStatus.ERROR,
                    reason="aborted by human",
                    error="aborted by human",
                )
                break
            if not outcome.retryable:
                break

        reason, error = outcome.reason, outcome.error
        if outcome.status is TestStatus.ERROR and attempts_used > 1:
            reason = f"{reason} (after {attempts_used} attempts)"
            error = reason

        approvals = (
            list(self.ledger.records[record_start:])
            if self.ledger is not None
            else list(outcome.approvals)
        )

        return TestResult(
            case_id=case.id,
            title=case.title,
            status=outcome.status,
            reason=reason,
            started_at=started_at,
            finished_at=utcnow(),
            duration_ms=round((time.perf_counter() - started) * 1000),
            steps=list(outcome.steps),
            approvals=approvals,
            artifacts_dir=str(case_artifacts.directory),
            error=error,
            attempts=attempts_used,
        )

    def close(self) -> None:
        """Close the browser manager this runner owns. Never raises."""
        manager = self._manager
        self._manager = None
        if manager is not None and self._owns_manager:
            manager.close()

    def __enter__(self) -> TestRunner:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # -- internals ---------------------------------------------------------

    def _execute_attempt(
        self, case: TestCase, artifacts: CaseArtifacts, attempt: int
    ) -> AttemptOutcome:
        """Run one attempt, including browser lifecycle and artifact capture."""
        started = time.perf_counter()
        approvals: list[ApprovalRecord] = []
        if self.ledger is not None:
            self.ledger.begin_attempt()

        def elapsed() -> int:
            return round((time.perf_counter() - started) * 1000)

        try:
            model = self.model_factory() if self.model_factory is not None else None
            guardrails = self._build_guardrails()
        except Exception as error:
            message = self.redactor.redact(
                f"the harness could not start the case: {short_error(error)}"
            )
            return AttemptOutcome(
                status=TestStatus.ERROR, reason=message, error=message, duration_ms=elapsed()
            )

        session: BrowserSession | None = None
        outcome = AttemptOutcome(
            status=TestStatus.ERROR,
            reason="the case did not run",
            error="the case did not run",
        )
        try:
            session = self._manager_for_run().new_session(
                BrowserSessionConfig(
                    headless=self.headless,
                    step_timeout_s=self.settings.step_timeout_s,
                    base_url=self.base_url,
                    trace_path=artifacts.trace_path(attempt),
                )
            )
            session.start()
        except Exception as error:
            message = self.redactor.redact(
                f"could not start a browser session: {short_error(error)}"
            )
            if session is not None:
                session.close()
            # A dead browser cannot serve the retry either; discard a manager
            # this runner owns so the next attempt launches a fresh one.
            self._reset_owned_manager()
            return AttemptOutcome(
                status=TestStatus.ERROR, reason=message, error=message, duration_ms=elapsed()
            )

        def record_step(step: StepResult) -> None:
            artifacts.append_step(step, attempt=attempt)
            if self.on_step is None:
                return
            try:
                self.on_step(case.id, step)
            except Exception:  # a console listener must not break a test
                pass

        telemetry = self.telemetry.case(
            case_id=case.id,
            input_text=case.goal,
            attempt=attempt,
            conversation_id=f"{self.artifacts.run_id}/{case.id}",
        )

        def record_approval(record: ApprovalRecord) -> None:
            approvals.append(record)
            artifacts.append_approval(record, attempt=attempt)
            telemetry.record_approval(
                action=record.tool,
                granted=record.granted,
                approver=record.approver,
                target=record.target,
                policy_version=record.policy_version,
                reason=record.reason,
                kind="step_up",
            )
            if self.on_approval is None:
                return
            try:
                self.on_approval(record)
            except Exception:  # a console listener must not break a test
                pass

        if self.ledger is not None:
            self.ledger.on_record = record_approval
        try:
            result = run_test_case(
                case,
                session=session,
                story=self.story,
                model=model,
                settings=self.settings,
                guardrails=guardrails,
                prompt_config=PromptConfig.from_settings(self.settings),
                on_step=record_step,
                redactor=self.redactor,
                telemetry=telemetry,
                human_prompt=self.human_prompt,
            )
            outcome = AttemptOutcome(
                status=result.status,
                reason=result.reason,
                steps=result.steps,
                approvals=tuple(approvals),
                error=result.reason if result.status is TestStatus.ERROR else None,
                duration_ms=result.duration_ms if result.duration_ms is not None else elapsed(),
            )
        except RunAbortedError:
            outcome = AttemptOutcome(
                status=TestStatus.ERROR,
                reason="aborted by human",
                error="aborted by human",
                approvals=tuple(approvals),
                duration_ms=elapsed(),
            )
            raise
        except Exception as error:  # a browser/tool crash is infrastructure noise
            message = self.redactor.redact(
                f"the harness could not run the case: {short_error(error)}"
            )
            outcome = AttemptOutcome(
                status=TestStatus.ERROR,
                reason=message,
                error=message,
                approvals=tuple(approvals),
                duration_ms=elapsed(),
            )
        finally:
            if self.ledger is not None:
                self.ledger.on_record = None
            try:
                if outcome.status is not TestStatus.PASS:
                    artifacts.capture_screenshot(session, attempt=attempt)
            finally:
                session.close()
                telemetry.finish(
                    status=outcome.status,
                    reason=outcome.reason,
                    output_text=outcome.reason,
                    duration_ms=outcome.duration_ms or elapsed(),
                    error=outcome.error,
                )

        return AttemptOutcome(
            status=outcome.status,
            reason=outcome.reason,
            steps=outcome.steps,
            approvals=tuple(approvals),
            error=outcome.error,
            duration_ms=outcome.duration_ms or elapsed(),
        )

    def _build_guardrails(self) -> Guardrails:
        hosts = list(self.settings.allowed_hosts)
        if not hosts:
            netloc = urlsplit(self.base_url).netloc
            if not netloc:
                raise HarnessConfigError(
                    "No allowed hosts configured and the base URL has no host."
                )
            hosts.append(netloc)
        return Guardrails(
            hosts,
            max_steps=self.settings.max_steps_per_test,
            run_timeout_s=self.case_timeout_s,
            redactor=self.redactor,
            ledger=self.ledger,
        )

    def _manager_for_run(self) -> BrowserManager:
        if self._manager is None:
            manager = BrowserManager(headless=self.headless)
            try:
                manager.start()
            except Exception:
                manager.close()
                raise
            self._manager = manager
        return self._manager

    def _reset_owned_manager(self) -> None:
        """Close and forget a manager this runner owns, so retry starts fresh."""
        if not self._owns_manager:
            return
        manager = self._manager
        self._manager = None
        if manager is not None:
            manager.close()

    def _notify_case(self, result: TestResult) -> None:
        if self.on_case is None:
            return
        try:
            self.on_case(result)
        except Exception:  # a reporter must not break a run
            pass

    @staticmethod
    def _assert_unique_ids(cases: Sequence[TestCase]) -> None:
        seen: set[str] = set()
        duplicates: set[str] = set()
        for case in cases:
            if case.id in seen:
                duplicates.add(case.id)
            seen.add(case.id)
        if duplicates:
            listed = ", ".join(sorted(duplicates))
            raise HarnessConfigError(f"duplicate test case id(s): {listed}")


def run_cases(
    cases: Sequence[TestCase],
    *,
    story: Story | None = None,
    settings: Settings | None = None,
    base_url: str | None = None,
    spec_id: str | None = None,
    model: ToolCallingModel | None = None,
    model_factory: ModelFactory | None = None,
    runs_dir: Path | str | None = None,
    run_id: str | None = None,
    artifacts: RunArtifacts | None = None,
    case_timeout_s: float | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    headless: bool | None = None,
    manager: BrowserManager | None = None,
    on_step: StepListener | None = None,
    on_case: CaseListener | None = None,
    on_approval: ApprovalListener | None = None,
    redactor: SecretRedactor | None = None,
    telemetry: TelemetryRecorder | None = None,
    approver: Approver | None = None,
    approvals: Iterable[str] = (),
    human_prompt: HumanActionPrompt | None = None,
) -> RunReport:
    """Run approved cases sequentially and return the app verdict.

    ``base_url`` wins over ``story.base_url``, which wins over
    ``settings.base_url``. Pass ``model`` for one reusable model, or
    ``model_factory`` to build a fresh model per attempt; with neither, the
    agent graph builds a Gemini client from ``settings`` on every attempt.

    ``manager`` lets a caller share an existing Chromium process (tests and the
    CLI); the runner only closes a manager it created itself.

    With no ``human_prompt``, ``wait_for_human`` refuses in every case.
    """
    if model is not None and model_factory is not None:
        raise HarnessConfigError("pass either model or model_factory, not both")

    resolved_settings = settings or get_settings()
    if story is not None and story.limits.max_steps is not None:
        # A spec-level limit wins over MAX_STEPS_PER_TEST for this run. The
        # copied settings keep the caller's object untouched while making the
        # prompt budget and the guardrail cap agree.
        resolved_settings = resolved_settings.model_copy(
            update={"max_steps_per_test": story.limits.max_steps}
        )
    story_base = story.base_url if story is not None else None
    resolved_base_url = base_url or story_base or resolved_settings.base_url
    if not resolved_base_url:
        raise HarnessConfigError(
            "No base URL configured. Pass base_url, use a story with base_url, "
            "or set BASE_URL in .env."
        )
    resolved_spec_id = spec_id or (story.id if story is not None else None) or "run"

    resolved_redactor = redactor or (
        artifacts.redactor
        if artifacts is not None
        else SecretRedactor.from_settings(resolved_settings)
    )
    resolved_artifacts = artifacts or RunArtifacts.create(
        runs_dir, run_id=run_id, redactor=resolved_redactor
    )

    if model_factory is None and model is not None:

        def single_model_factory() -> ToolCallingModel:
            return model

        model_factory = single_model_factory

    runner = TestRunner(
        settings=resolved_settings,
        base_url=resolved_base_url,
        spec_id=resolved_spec_id,
        artifacts=resolved_artifacts,
        story=story,
        model_factory=model_factory,
        case_timeout_s=case_timeout_s,
        max_attempts=max_attempts,
        headless=headless,
        manager=manager,
        on_step=on_step,
        on_case=on_case,
        on_approval=on_approval,
        redactor=resolved_redactor,
        telemetry=telemetry,
        approver=approver,
        approvals=approvals,
        human_prompt=human_prompt,
    )
    try:
        return runner.run(cases)
    finally:
        runner.close()
