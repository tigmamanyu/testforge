"""End-to-end integration test for plain-English story + application context.

The structured models, clarifier and harness are fakes, but the CLI, context
loader, generator, review and cases writer are real. No live LLM, no browser
and no TTY are used.
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

import webtest_agent.cli as cli
from webtest_agent.clarify import ClarifyingQuestion, GeneratedQuestions
from webtest_agent.config import Settings
from webtest_agent.context import load_app_context
from webtest_agent.context_story import make_story_id
from webtest_agent.generator import (
    GeneratedContextCase,
    GeneratedContextCases,
)
from webtest_agent.generator import TestCaseGenerator as RealTestCaseGenerator
from webtest_agent.models import (
    RunReport,
    StepResult,
    Story,
    TestResult,
    TestStatus,
    utcnow,
)

pytestmark = pytest.mark.integration

runner = CliRunner()

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_CONTEXT = REPO_ROOT / "tests" / "fixtures" / "app-context"
SHIPPED_CONTEXT = REPO_ROOT / "docs" / "app-context"

STORY_TEXT = (
    "A vendor should not be able to create a product without filling "
    "required fields."
)
PLACEHOLDER_NAMES = (
    "VENDOR_USERNAME",
    "VENDOR_PASSWORD",
    "ADMIN_USERNAME",
    "ADMIN_PASSWORD",
)
QUESTION_TEXT = "What should happen when a required field is empty?"
QUESTION_WHY = "The story does not say whether empty fields block submission."
TESTER_ANSWER = "The form shows a validation message and does not submit."


class FakeQuestionModel:
    """Return one scripted clarifying question without calling Gemini."""

    def __init__(self, questions: list[ClarifyingQuestion]) -> None:
        self.questions = list(questions)
        self.calls = 0

    def invoke(self, input: Any, **kwargs: Any) -> GeneratedQuestions:
        self.calls += 1
        return GeneratedQuestions(questions=list(self.questions))


class FakeClarifier:
    """Answer clarifying questions with a fixed scripted reply."""

    def __init__(self, *, interactive: bool, reply: str = "") -> None:
        self.interactive = interactive
        self.reply = reply
        self.asked: list[tuple[str, int, int]] = []

    def ask(self, question: ClarifyingQuestion, *, index: int, total: int) -> str:
        self.asked.append((question.question, index, total))
        return self.reply


class FakeContextModel:
    """Inspect the generation prompt, then return two valid context cases."""

    def __init__(self, *, expected_answer: str | None) -> None:
        self.expected_answer = expected_answer
        self.prompts: list[str] = []

    def invoke(self, input: Any, **kwargs: Any) -> GeneratedContextCases:
        prompt = str(input[-1].content)
        self.prompts.append(prompt)
        for rule_id in ("VENDOR-ADD-1", "VENDOR-ADD-4"):
            assert rule_id in prompt, f"prompt is missing rule {rule_id}"
        if self.expected_answer is not None:
            assert self.expected_answer in prompt, "prompt is missing the answer"
        else:
            assert "TESTER ANSWERS" not in prompt
        return GeneratedContextCases(
            cases=[
                GeneratedContextCase(
                    title="Empty required field is rejected",
                    goal="Show validation when a required field is empty.",
                    category="negative",
                    rule_ids=["VENDOR-ADD-4"],
                    preconditions=["The vendor is on /vendor/products/new."],
                    expected=[
                        "A validation message is shown for the empty field.",
                        "No request is sent to /vendor/products.",
                    ],
                    data=[],
                    tags=["products"],
                ),
                GeneratedContextCase(
                    title="Empty product name boundary",
                    goal="Prove the empty boundary is rejected safely.",
                    category="boundary",
                    rule_ids=["VENDOR-ADD-1"],
                    preconditions=["The vendor is signed in."],
                    expected=["The product name field shows a required message."],
                    data=[],
                    tags=["products"],
                ),
            ]
        )


def make_settings() -> Settings:
    return Settings(
        google_api_key=SecretStr("fake-api-key-for-tests"),
        gemini_model="gemini-test",
        allowed_hosts=[],
        extra_secrets={
            name: SecretStr(f"fake-{name.lower()}-value")
            for name in PLACEHOLDER_NAMES
        },
    )


def copy_fixture_context(tmp_path: Path) -> Path:
    target = tmp_path / "docs" / "app-context"
    shutil.copytree(FIXTURE_CONTEXT, target)
    return target


def install_question_model(
    monkeypatch: pytest.MonkeyPatch, model: FakeQuestionModel
) -> None:
    monkeypatch.setattr(cli, "build_question_model", lambda settings: model)


def install_generator(
    monkeypatch: pytest.MonkeyPatch, model: FakeContextModel
) -> None:
    def factory(*, settings: Any, config: Any, redactor: Any) -> RealTestCaseGenerator:
        return RealTestCaseGenerator(
            model=model, config=config, redactor=redactor
        )

    monkeypatch.setattr(cli, "TestCaseGenerator", factory)


def install_run_fake(
    monkeypatch: pytest.MonkeyPatch, statuses: list[TestStatus]
) -> list[dict[str, Any]]:
    """Replace the harness with a scripted run that still calls the callbacks."""
    calls: list[dict[str, Any]] = []

    def fake_run_cases(cases: list[Any], **kwargs: Any) -> RunReport:
        calls.append({"cases": list(cases), **kwargs})
        artifacts = kwargs["artifacts"]
        on_step = kwargs.get("on_step")
        on_case = kwargs.get("on_case")
        story = kwargs["story"]
        settings = kwargs["settings"]

        results: list[TestResult] = []
        for case, status in zip(cases, statuses, strict=True):
            step = StepResult(
                index=0,
                tool="navigate",
                arguments={"url": "/login"},
                ok=True,
                duration_ms=5,
            )
            if on_step is not None:
                on_step(case.id, step)
            result = TestResult(
                case_id=case.id,
                title=case.title,
                status=status,
                reason=(
                    "The expected outcome was observed."
                    if status is TestStatus.PASS
                    else "The expected outcome was not observed."
                ),
                duration_ms=10,
                steps=[step],
            )
            results.append(result)
            if on_case is not None:
                on_case(result)

        return RunReport(
            run_id=artifacts.run_id,
            spec_id=story.id,
            base_url=story.base_url,
            model=settings.gemini_model,
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            results=results,
            finished_at=utcnow(),
        )

    monkeypatch.setattr(cli, "run_cases", fake_run_cases)
    return calls


def flat_output(outcome: Any) -> str:
    """Collapse rich line wrapping so message assertions are stable."""
    return " ".join(outcome.output.split())


def test_shipped_app_context_templates_load() -> None:
    context = load_app_context(
        SHIPPED_CONTEXT,
        env={},
        known_placeholders=PLACEHOLDER_NAMES,
    )

    assert context.rules
    assert context.base_url == "http://localhost:5173"
    assert context.start_path == "/login"
    assert context.allowed_hosts == ("localhost",)
    assert len(context.features) >= 3
    assert context.known_bugs is not None
    assert context.test_data == {
        "vendor_username": "{{VENDOR_USERNAME}}",
        "vendor_password": "{{VENDOR_PASSWORD}}",
        "admin_username": "{{ADMIN_USERNAME}}",
        "admin_password": "{{ADMIN_PASSWORD}}",
    }


def test_generate_then_run_context_story_with_fake_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    copy_fixture_context(tmp_path)
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())

    question_model = FakeQuestionModel(
        [ClarifyingQuestion(question=QUESTION_TEXT, why=QUESTION_WHY)]
    )
    install_question_model(monkeypatch, question_model)
    clarifier = FakeClarifier(interactive=True, reply=TESTER_ANSWER)
    monkeypatch.setattr(cli, "ConsoleClarifier", lambda **kwargs: clarifier)
    model = FakeContextModel(expected_answer=TESTER_ANSWER)
    install_generator(monkeypatch, model)
    cases_path = tmp_path / "cases.json"

    generate_outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story",
            STORY_TEXT,
            "--yes",
            "--output",
            str(cases_path),
        ],
    )

    assert generate_outcome.exit_code == 0, generate_outcome.output
    assert question_model.calls == 1
    assert clarifier.asked == [(QUESTION_TEXT, 1, 1)]
    assert len(model.prompts) == 1
    assert TESTER_ANSWER in model.prompts[0]

    payload = json.loads(cases_path.read_text(encoding="utf-8"))
    assert payload["spec_id"].startswith("story-")
    assert payload["spec_id"] == make_story_id(STORY_TEXT)
    assert payload["base_url"] == "http://localhost:5173"
    assert len(payload["cases"]) == 2
    assert [case["rule_ids"] for case in payload["cases"]] == [
        ["VENDOR-ADD-4"],
        ["VENDOR-ADD-1"],
    ]

    calls = install_run_fake(monkeypatch, [TestStatus.PASS, TestStatus.PASS])
    run_outcome = runner.invoke(
        cli.app,
        [
            "run",
            "--story",
            STORY_TEXT,
            "--cases",
            str(cases_path),
            "--no-audit",
            "--no-live",
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "context-flow",
        ],
    )

    assert run_outcome.exit_code == 0, run_outcome.output
    assert len(calls) == 1
    story = calls[0]["story"]
    assert isinstance(story, Story)
    assert story.id == payload["spec_id"]
    assert [criterion.id for criterion in story.acceptance_criteria] == [
        "VENDOR-ADD-1",
        "VENDOR-ADD-4",
    ]
    assert calls[0]["settings"].allowed_hosts == ["localhost"]


def test_non_interactive_generation_skips_questions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    copy_fixture_context(tmp_path)
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())

    question_model = FakeQuestionModel(
        [ClarifyingQuestion(question=QUESTION_TEXT, why=QUESTION_WHY)]
    )
    install_question_model(monkeypatch, question_model)
    clarifier = FakeClarifier(interactive=False)
    monkeypatch.setattr(cli, "ConsoleClarifier", lambda **kwargs: clarifier)
    model = FakeContextModel(expected_answer=None)
    install_generator(monkeypatch, model)
    cases_path = tmp_path / "cases.json"

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story",
            STORY_TEXT,
            "--yes",
            "--output",
            str(cases_path),
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert question_model.calls == 1
    assert clarifier.asked == []
    assert cases_path.is_file()
    payload = json.loads(cases_path.read_text(encoding="utf-8"))
    assert len(payload["cases"]) == 2
    flat = flat_output(outcome)
    assert "Not asking (no interactive terminal)" in flat
    assert QUESTION_TEXT in flat
    assert len(model.prompts) == 1
    assert "TESTER ANSWERS" not in model.prompts[0]
