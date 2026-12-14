"""Unit tests for harness retry/classification logic (M6).

The browser and the agent graph are replaced by a fake attempt method, so these
tests are fast and prove the policy the milestone cares about: one retry for
infrastructure errors, no retry for a genuine fail, and a complete report.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from webtest_agent.config import Settings
from webtest_agent.harness.artifacts import RunArtifacts
from webtest_agent.harness.runner import (
    AttemptOutcome,
    HarnessConfigError,
    is_retryable_error,
    run_cases,
)
from webtest_agent.harness.runner import TestRunner as Runner
from webtest_agent.models import (
    ApprovalRecord,
    ApprovalScope,
    ApprovalSource,
    RunReport,
    StepResult,
    Story,
)
from webtest_agent.models import TestCase as CaseModel
from webtest_agent.models import TestResult as ResultModel
from webtest_agent.models import TestStatus as Status
from webtest_agent.safety.approval import APPROVAL_POLICY_VERSION, RunAbortedError
from webtest_agent.safety.human import HumanActionDecision, HumanActionRequest


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "base_url": "http://localhost:5173",
        "allowed_hosts": ["localhost:5173"],
        "max_steps_per_test": 5,
        "run_timeout_s": 10.0,
        "headless": True,
    }
    values.update(overrides)
    return Settings.model_validate(values)


def make_case(case_id: str = "tc-1") -> CaseModel:
    return CaseModel(
        id=case_id,
        title="Log in",
        goal="Log in with the test account.",
        expected=["The dashboard is shown."],
    )


def make_story(**overrides: object) -> Story:
    values: dict[str, object] = {
        "id": "login-smoke",
        "title": "Registered user can log in",
        "base_url": "http://story-host:9000",
        "user_story": "As a registered user I want to log in.",
        "acceptance_criteria": [{"id": "ac-1", "criterion": "Valid credentials log in."}],
    }
    values.update(overrides)
    return Story.model_validate(values)


def make_runner(
    tmp_path: Path,
    *,
    settings: Settings | None = None,
    max_attempts: int = 2,
    run_id: str = "run-1",
    **kwargs: object,
) -> tuple[Runner, RunArtifacts]:
    resolved = settings or make_settings()
    artifacts = RunArtifacts.create(tmp_path / "runs", run_id=run_id)
    runner = Runner(
        settings=resolved,
        base_url=resolved.base_url or "http://localhost:5173",
        spec_id="login-smoke",
        artifacts=artifacts,
        max_attempts=max_attempts,
        **kwargs,  # type: ignore[arg-type]
    )
    return runner, artifacts


def finish_step() -> StepResult:
    return StepResult(index=0, tool="finish", ok=True, rationale="done")


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("the model call failed: provider is down", True),
        ("could not start a browser session: target closed", True),
        ("the harness could not run the case: page crashed", True),
        ("step limit reached: 5 of 5 steps used", False),
        ("run time limit exceeded: 10.0s elapsed", False),
        ("GOOGLE_API_KEY is not set", False),
        ("No allowed hosts configured.", False),
        ("aborted by human", False),
        ("human reported the action was not done: not done", False),
        ("browser crashed", True),
    ],
)
def test_only_infrastructure_errors_are_retryable(
    reason: str, expected: bool
) -> None:
    assert is_retryable_error(reason) is expected


def test_an_infrastructure_error_is_retried_once_then_can_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    outcomes = [
        AttemptOutcome(
            status=Status.ERROR,
            reason="the model call failed: provider is down",
            error="the model call failed: provider is down",
        ),
        AttemptOutcome(
            status=Status.PASS,
            reason="Both outcomes verified.",
            steps=(finish_step(),),
        ),
    ]

    def fake_attempt(
        self: Runner, case: CaseModel, artifacts: object, attempt: int
    ) -> AttemptOutcome:
        calls.append(attempt)
        return outcomes.pop(0)

    monkeypatch.setattr(Runner, "_execute_attempt", fake_attempt)
    runner, _ = make_runner(tmp_path)

    report = runner.run([make_case()])

    result = report.results[0]
    assert calls == [1, 2]
    assert result.status is Status.PASS
    assert result.attempts == 2
    assert result.steps == [finish_step()]
    assert result.reason == "Both outcomes verified."
    assert result.artifacts_dir is not None


def test_a_genuine_failure_is_never_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def fake_attempt(
        self: Runner, case: CaseModel, artifacts: object, attempt: int
    ) -> AttemptOutcome:
        calls.append(attempt)
        return AttemptOutcome(
            status=Status.FAIL,
            reason="The dashboard was never shown.",
        )

    monkeypatch.setattr(Runner, "_execute_attempt", fake_attempt)
    runner, _ = make_runner(tmp_path)

    report = runner.run([make_case()])

    result = report.results[0]
    assert calls == [1]
    assert result.status is Status.FAIL
    assert result.attempts == 1
    assert result.error is None


def test_a_non_retryable_error_stops_after_one_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def fake_attempt(
        self: Runner, case: CaseModel, artifacts: object, attempt: int
    ) -> AttemptOutcome:
        calls.append(attempt)
        return AttemptOutcome(
            status=Status.ERROR,
            reason="step limit reached: 5 of 5 steps used",
            error="step limit reached: 5 of 5 steps used",
        )

    monkeypatch.setattr(Runner, "_execute_attempt", fake_attempt)
    runner, _ = make_runner(tmp_path)

    result = runner.run([make_case()]).results[0]

    assert calls == [1]
    assert result.status is Status.ERROR
    assert result.attempts == 1


def test_a_persistent_error_reports_the_attempt_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_attempt(
        self: Runner, case: CaseModel, artifacts: object, attempt: int
    ) -> AttemptOutcome:
        return AttemptOutcome(
            status=Status.ERROR,
            reason="the browser crashed",
            error="the browser crashed",
        )

    monkeypatch.setattr(Runner, "_execute_attempt", fake_attempt)
    runner, _ = make_runner(tmp_path)

    result = runner.run([make_case()]).results[0]

    assert result.status is Status.ERROR
    assert result.attempts == 2
    assert "after 2 attempts" in (result.reason or "")


def test_an_abort_stops_the_run_and_marks_the_remaining_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake_attempt(
        self: Runner, case: CaseModel, artifacts: object, attempt: int
    ) -> AttemptOutcome:
        calls.append(case.id)
        if case.id == "tc-2":
            raise RunAbortedError("aborted by the human operator")
        return AttemptOutcome(status=Status.PASS, reason="ok")

    monkeypatch.setattr(Runner, "_execute_attempt", fake_attempt)
    runner, _ = make_runner(tmp_path)

    report = runner.run([make_case("tc-1"), make_case("tc-2"), make_case("tc-3")])

    assert calls == ["tc-1", "tc-2"]
    assert [result.status for result in report.results] == [
        Status.PASS,
        Status.ERROR,
        Status.ERROR,
    ]
    assert report.results[1].reason == "aborted by human"
    assert report.results[2].reason == "aborted by human; case not run"
    assert "aborted by human" in (report.results[1].error or "")


def test_approvals_are_carried_on_the_case_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = ApprovalRecord(
        case_id="tc-1",
        step=1,
        tool="click",
        label="pay",
        granted=True,
        scope=ApprovalScope.ONCE,
        approver="human:cli",
        source=ApprovalSource.PROMPT,
        policy_version=APPROVAL_POLICY_VERSION,
        target="click text=Place order",
    )

    def fake_attempt(
        self: Runner, case: CaseModel, artifacts: object, attempt: int
    ) -> AttemptOutcome:
        return AttemptOutcome(
            status=Status.PASS, reason="ok", approvals=(record,)
        )

    monkeypatch.setattr(Runner, "_execute_attempt", fake_attempt)
    runner, _ = make_runner(tmp_path)

    result = runner.run([make_case()]).results[0]

    assert result.approvals == [record]


def test_run_writes_cases_and_results_and_notifies_the_callback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_attempt(
        self: Runner, case: CaseModel, artifacts: object, attempt: int
    ) -> AttemptOutcome:
        return AttemptOutcome(status=Status.PASS, reason="ok", steps=(finish_step(),))

    monkeypatch.setattr(Runner, "_execute_attempt", fake_attempt)
    seen: list[ResultModel] = []
    runner, artifacts = make_runner(tmp_path, on_case=seen.append)

    report = runner.run([make_case()])

    assert [result.case_id for result in seen] == ["tc-1"]
    cases_payload = json.loads(artifacts.cases_path.read_text(encoding="utf-8"))
    results_payload = json.loads(artifacts.results_path.read_text(encoding="utf-8"))
    assert cases_payload["cases"][0]["id"] == "tc-1"
    assert results_payload["results"][0]["case_id"] == "tc-1"
    assert report.finished_at is not None


def test_duplicate_case_ids_are_rejected_before_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_attempt(
        self: Runner, case: CaseModel, artifacts: object, attempt: int
    ) -> AttemptOutcome:
        raise AssertionError("no attempt should run")

    monkeypatch.setattr(Runner, "_execute_attempt", fake_attempt)
    runner, _ = make_runner(tmp_path)

    with pytest.raises(HarnessConfigError, match="duplicate test case id"):
        runner.run([make_case("tc-1"), make_case("tc-1")])


def test_run_cases_prefers_the_story_base_url_and_spec_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_attempt(
        self: Runner, case: CaseModel, artifacts: object, attempt: int
    ) -> AttemptOutcome:
        return AttemptOutcome(status=Status.PASS, reason="ok")

    monkeypatch.setattr(Runner, "_execute_attempt", fake_attempt)
    settings = make_settings(base_url=None, allowed_hosts=["story-host:9000"])

    report = run_cases(
        [make_case()],
        story=make_story(),
        settings=settings,
        runs_dir=tmp_path / "runs",
        run_id="story-run",
    )

    assert report.base_url == "http://story-host:9000"
    assert report.spec_id == "login-smoke"
    assert report.run_id == "story-run"


def test_run_cases_applies_the_story_max_steps_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, int] = {}

    def fake_run(self: Runner, cases: object) -> RunReport:
        captured["max_steps"] = self.settings.max_steps_per_test
        return RunReport(
            run_id=self.artifacts.run_id,
            spec_id=self.spec_id,
            base_url=self.base_url,
        )

    monkeypatch.setattr(Runner, "run", fake_run)
    settings = make_settings(max_steps_per_test=5)

    report = run_cases(
        [make_case()],
        story=make_story(limits={"max_steps": 9}),
        settings=settings,
        runs_dir=tmp_path / "runs",
    )

    assert captured["max_steps"] == 9
    # The caller's settings object is not mutated.
    assert settings.max_steps_per_test == 5
    assert report.base_url == "http://story-host:9000"


class _DummyHumanPrompt:
    @property
    def interactive(self) -> bool:
        return True

    def ask(self, request: HumanActionRequest) -> HumanActionDecision:
        return HumanActionDecision(done=False, note="not used")


def test_runner_stores_human_prompt(tmp_path: Path) -> None:
    prompt = _DummyHumanPrompt()
    runner, _ = make_runner(tmp_path, human_prompt=prompt)

    assert runner.human_prompt is prompt


def test_run_cases_forwards_human_prompt_to_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt = _DummyHumanPrompt()
    captured: dict[str, object] = {}

    class StubRunner:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

        def run(self, cases: object) -> RunReport:
            return RunReport(
                run_id="run-1",
                spec_id="spec",
                base_url="http://localhost:5173",
            )

        def close(self) -> None:
            return None

    monkeypatch.setattr("webtest_agent.harness.runner.TestRunner", StubRunner)

    report = run_cases(
        [make_case()],
        settings=make_settings(),
        runs_dir=tmp_path / "runs",
        human_prompt=prompt,
    )

    assert captured["human_prompt"] is prompt
    assert report.run_id == "run-1"


def test_run_cases_requires_a_base_url(tmp_path: Path) -> None:
    settings = make_settings(base_url=None, allowed_hosts=[])

    with pytest.raises(HarnessConfigError, match="No base URL configured"):
        run_cases(
            [make_case()],
            settings=settings,
            runs_dir=tmp_path / "runs",
        )


def test_max_attempts_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(HarnessConfigError, match="max_attempts"):
        make_runner(tmp_path, max_attempts=0)
