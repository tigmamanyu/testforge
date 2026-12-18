"""Unit tests for ``generate`` in application-context mode (no live LLM calls)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import SecretStr
from typer.testing import CliRunner

import webtest_agent.cli as cli
from webtest_agent.clarify import Answer, ClarifyingQuestion, GeneratedQuestions
from webtest_agent.config import Settings
from webtest_agent.context_story import ContextStory, make_story_id
from webtest_agent.models import TestCase as Case
from webtest_agent.review import ReviewResult

runner = CliRunner()

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_CONTEXT = REPO_ROOT / "tests" / "fixtures" / "app-context"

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


def make_settings() -> Settings:
    return Settings(
        google_api_key=SecretStr("fake-api-key-for-tests"),
        gemini_model="gemini-test",
        extra_secrets={
            name: SecretStr(f"fake-{name.lower()}-value")
            for name in PLACEHOLDER_NAMES
        },
    )


def make_cases() -> list[Case]:
    return [
        Case(
            id="tc-01-empty-required-field",
            title="Submitting with an empty required field is blocked",
            goal="Show validation when a required field is empty.",
            expected=["The browser validation message is shown."],
            rule_ids=["VENDOR-ADD-7"],
        ),
        Case(
            id="tc-02-create-product",
            title="Vendor creates a product with valid details",
            goal="Create a product from the vendor dashboard.",
            expected=["The new product appears in /vendor/products."],
            rule_ids=["VENDOR-ADD-8"],
        ),
    ]


def install_fakes(
    monkeypatch: Any,
    *,
    cases: list[Case] | None = None,
    result: ReviewResult | None = None,
) -> dict[str, Any]:
    """Replace the generator and review with recording fakes."""
    fake_cases = cases if cases is not None else make_cases()
    recorder: dict[str, Any] = {"init": [], "generated": [], "review": []}

    class FakeGenerator:
        def __init__(self, *, settings: Any, config: Any, redactor: Any) -> None:
            recorder["init"].append(
                {"settings": settings, "config": config, "redactor": redactor}
            )

        def generate(self, story: Any) -> list[Case]:
            raise AssertionError("YAML generate must not be called in context mode")

        def generate_from_context(
            self, story: ContextStory, *, answers: tuple[Answer, ...] = ()
        ) -> list[Case]:
            recorder["generated"].append(
                {"story": story, "answers": tuple(answers)}
            )
            return list(fake_cases)

    def fake_review(cases_arg: Any, **kwargs: Any) -> ReviewResult:
        recorder["review"].append({"cases": list(cases_arg), **kwargs})
        if result is not None:
            return result
        return ReviewResult(approved=tuple(fake_cases))

    monkeypatch.setattr(cli, "TestCaseGenerator", FakeGenerator)
    monkeypatch.setattr(cli, "review_cases", fake_review)
    return recorder


def make_question() -> ClarifyingQuestion:
    return ClarifyingQuestion(question=QUESTION_TEXT, why=QUESTION_WHY)


def install_question_model(
    monkeypatch: Any, *, questions: list[ClarifyingQuestion] | None = None
) -> None:
    fake_questions = questions if questions is not None else [make_question()]

    class FakeQuestionModel:
        def invoke(self, messages: Any, **kwargs: Any) -> GeneratedQuestions:
            return GeneratedQuestions(questions=list(fake_questions))

    model = FakeQuestionModel()
    monkeypatch.setattr(cli, "build_question_model", lambda settings: model)


class FakeClarifier:
    def __init__(self, *, interactive: bool, reply: str = "") -> None:
        self.interactive = interactive
        self.reply = reply
        self.asked: list[tuple[str, int, int]] = []

    def ask(self, question: ClarifyingQuestion, *, index: int, total: int) -> str:
        self.asked.append((question.question, index, total))
        return self.reply


def flat_output(outcome: Any) -> str:
    """Collapse rich line wrapping so message assertions are stable."""
    return " ".join(outcome.output.split())


# 1. no story input at all -> our CliError, not a Click path error
def test_generate_without_any_story_input_reports_a_cli_error(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())

    outcome = runner.invoke(cli.app, ["generate"])

    assert outcome.exit_code == 1, outcome.output
    flat = flat_output(outcome)
    assert "Error:" in flat
    assert "spec" in flat
    assert "--story" in flat
    assert "--story-file" in flat
    assert "Traceback" not in outcome.output


# 2. positional spec plus --story is ambiguous
def test_generate_rejects_spec_and_story_together(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    spec_path = tmp_path / "story.yaml"
    spec_path.write_text("id: demo\n", encoding="utf-8")

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            str(spec_path),
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
        ],
    )

    assert outcome.exit_code == 1, outcome.output
    flat = flat_output(outcome)
    assert "Error:" in flat
    assert "exactly one" in flat.lower()
    assert "SPEC" in flat
    assert "--story" in flat


# 3. --no-clarify + --yes writes the approved context cases
def test_generate_from_story_with_no_clarify_writes_approved_cases(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())

    def fail_question_model(_settings: Any) -> Any:
        raise AssertionError("build_question_model must not be called with --no-clarify")

    monkeypatch.setattr(cli, "build_question_model", fail_question_model)
    recorder = install_fakes(monkeypatch)
    target = tmp_path / "output.json"

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
            "--no-clarify",
            "--yes",
            "--output",
            str(target),
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert target.is_file()
    payload = json.loads(target.read_text(encoding="utf-8"))
    derived_id = make_story_id(STORY_TEXT)
    assert payload["spec_id"] == derived_id
    assert payload["title"] == STORY_TEXT
    assert payload["base_url"] == "http://localhost:5173"
    assert [case["rule_ids"] for case in payload["cases"]] == [
        ["VENDOR-ADD-7"],
        ["VENDOR-ADD-8"],
    ]
    assert payload["approved_count"] == 2

    story = recorder["generated"][0]["story"]
    assert isinstance(story, ContextStory)
    assert story.id == derived_id
    assert story.text == STORY_TEXT
    assert story.context.base_url == "http://localhost:5173"
    assert recorder["generated"][0]["answers"] == ()
    assert recorder["review"][0]["auto_approve"] is True


# 4a. clarifying questions are asked when the clarifier is interactive
def test_generate_asks_clarifying_questions_when_interactive(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    recorder = install_fakes(monkeypatch)
    install_question_model(monkeypatch)
    reply = "The form shows a validation message and does not submit."
    clarifier = FakeClarifier(interactive=True, reply=reply)
    factory_calls: list[dict[str, Any]] = []

    def fake_console_clarifier(**kwargs: Any) -> FakeClarifier:
        factory_calls.append(kwargs)
        return clarifier

    monkeypatch.setattr(cli, "ConsoleClarifier", fake_console_clarifier)
    target = tmp_path / "output.json"

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
            "--yes",
            "--output",
            str(target),
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert clarifier.asked == [(QUESTION_TEXT, 1, 1)]
    assert len(factory_calls) == 1
    assert "console" in factory_calls[0]
    assert "redactor" in factory_calls[0]
    answers = recorder["generated"][0]["answers"]
    assert answers == (Answer(question=QUESTION_TEXT, answer=reply),)


# 4b. non-interactive clarifier warns and still generates with no answers
def test_generate_warns_when_clarifier_is_not_interactive(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    recorder = install_fakes(monkeypatch)
    install_question_model(monkeypatch)
    clarifier = FakeClarifier(interactive=False)
    monkeypatch.setattr(cli, "ConsoleClarifier", lambda **kwargs: clarifier)
    target = tmp_path / "output.json"

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
            "--yes",
            "--output",
            str(target),
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    flat = flat_output(outcome)
    assert "Not asking (no interactive terminal)" in flat
    assert QUESTION_TEXT in flat
    assert clarifier.asked == []
    assert recorder["generated"][0]["answers"] == ()
    assert len(recorder["generated"]) == 1
    assert target.is_file()


# 5. --story-file reads UTF-8 text; blank and unreadable files exit 1
def test_generate_reads_story_from_a_utf8_file(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    recorder = install_fakes(monkeypatch)
    story_text = "A vendor shouldn't create a café product without required fields."
    story_file = tmp_path / "story.txt"
    story_file.write_text(f"{story_text}\n", encoding="utf-8")
    target = tmp_path / "output.json"

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story-file",
            str(story_file),
            "--context",
            str(FIXTURE_CONTEXT),
            "--no-clarify",
            "--yes",
            "--output",
            str(target),
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    story = recorder["generated"][0]["story"]
    assert story.text == story_text
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["spec_id"] == make_story_id(story_text)


def test_generate_rejects_a_blank_story_file(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    recorder = install_fakes(monkeypatch)
    story_file = tmp_path / "story.txt"
    story_file.write_text("  \n\t\n", encoding="utf-8")

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story-file",
            str(story_file),
            "--context",
            str(FIXTURE_CONTEXT),
            "--no-clarify",
        ],
    )

    assert outcome.exit_code == 1, outcome.output
    flat = flat_output(outcome)
    assert "Error:" in flat
    assert "story text is empty" in flat
    assert recorder["generated"] == []


def test_generate_reports_an_unreadable_story_file(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    recorder = install_fakes(monkeypatch)
    story_file = tmp_path / "bad-story.txt"
    story_file.write_bytes(b"\xff\xfe\x00\x01")

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story-file",
            str(story_file),
            "--context",
            str(FIXTURE_CONTEXT),
            "--no-clarify",
        ],
    )

    assert outcome.exit_code == 1, outcome.output
    flat = flat_output(outcome)
    assert "Error:" in flat
    assert "could not read story file" in flat
    assert "bad-story.txt" in flat
    assert recorder["generated"] == []


# 6. --story-id overrides the derived id and the default output path
def test_generate_story_id_sets_default_specs_path(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    monkeypatch.chdir(tmp_path)
    recorder = install_fakes(monkeypatch)

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
            "--story-id",
            "my-story",
            "--no-clarify",
            "--yes",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    target = tmp_path / "specs" / "my-story.cases.json"
    assert target.is_file()
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["spec_id"] == "my-story"
    assert recorder["generated"][0]["story"].id == "my-story"
    assert "my-story.cases.json" in flat_output(outcome)


# 7a. --dry-run writes nothing
def test_generate_context_dry_run_writes_nothing(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    monkeypatch.chdir(tmp_path)
    recorder = install_fakes(monkeypatch)

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
            "--no-clarify",
            "--dry-run",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert "Dry run" in flat_output(outcome)
    assert not (tmp_path / "specs").exists()
    assert len(recorder["generated"]) == 1


# 7b. dropped cases are excluded from the written file
def test_generate_context_writes_only_approved_cases(
    monkeypatch: Any, tmp_path: Path
) -> None:
    cases = make_cases()
    result = ReviewResult(approved=(cases[0],), dropped=(cases[1],))
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    install_fakes(monkeypatch, cases=cases, result=result)
    target = tmp_path / "approved.json"

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
            "--no-clarify",
            "--output",
            str(target),
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert target.is_file()
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert [case["id"] for case in payload["cases"]] == [cases[0].id]
    assert payload["cases"][0]["rule_ids"] == cases[0].rule_ids
    assert payload["dropped_case_ids"] == [cases[1].id]
    assert payload["generated_count"] == 2
    assert payload["approved_count"] == 1
    assert payload["dropped_count"] == 1
    flat = flat_output(outcome)
    assert "dropped 1" in flat
    assert "written to" in flat


def test_generate_context_with_no_approved_cases_does_not_write(
    monkeypatch: Any, tmp_path: Path
) -> None:
    cases = make_cases()
    result = ReviewResult(dropped=tuple(cases))
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    install_fakes(monkeypatch, cases=cases, result=result)
    target = tmp_path / "nothing.json"

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
            "--no-clarify",
            "--output",
            str(target),
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    assert "No cases approved" in flat_output(outcome)
    assert not target.exists()


# 8. a missing app-context directory is a user-facing error
def test_generate_reports_a_missing_context_directory(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    recorder = install_fakes(monkeypatch)
    missing = tmp_path / "no-such-context"

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story",
            STORY_TEXT,
            "--context",
            str(missing),
            "--no-clarify",
        ],
    )

    assert outcome.exit_code == 1, outcome.output
    flat = flat_output(outcome)
    assert "Error:" in flat
    assert "App context file not found" in flat
    assert recorder["generated"] == []


def test_generate_reports_a_clarify_error(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    recorder = install_fakes(monkeypatch)

    class FailingQuestionModel:
        def invoke(self, messages: Any, **kwargs: Any) -> Any:
            raise RuntimeError("quota exceeded")

    monkeypatch.setattr(
        cli, "build_question_model", lambda settings: FailingQuestionModel()
    )
    target = tmp_path / "output.json"

    outcome = runner.invoke(
        cli.app,
        [
            "generate",
            "--story",
            STORY_TEXT,
            "--context",
            str(FIXTURE_CONTEXT),
            "--yes",
            "--output",
            str(target),
        ],
    )

    assert outcome.exit_code == 1, outcome.output
    flat = flat_output(outcome)
    assert "Error:" in flat
    assert "Clarifying-question API call failed" in flat
    assert "quota exceeded" in flat
    assert recorder["generated"] == []
