"""Unit tests for the terminal review step (M7)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from webtest_agent.models import Story
from webtest_agent.models import TestCase as Case
from webtest_agent.review import (
    CaseReviewer,
    ReviewError,
    ReviewResult,
    RichPrompter,
    review_cases,
    write_review,
)
from webtest_agent.safety.redact import SecretRedactor


def make_story() -> Story:
    return Story.model_validate(
        {
            "id": "login-smoke",
            "title": "Registered user can log in",
            "base_url": "http://localhost:5173",
            "user_story": "As a registered user I want to log in.",
            "acceptance_criteria": [
                {"id": "ac-1", "criterion": "Valid credentials log in."}
            ],
            "test_data": {"password": "{{TEST_PASSWORD}}"},
            "tags": ["smoke"],
        }
    )


def make_case(case_id: str = "tc-01-login", **overrides: Any) -> Case:
    values: dict[str, Any] = {
        "id": case_id,
        "title": "Valid login",
        "goal": "Log in with valid credentials.",
        "preconditions": [],
        "expected": ["The dashboard is shown."],
        "data": {"password": "{{TEST_PASSWORD}}"},
        "tags": ["smoke", "positive"],
    }
    values.update(overrides)
    return Case.model_validate(values)


class ScriptedPrompter:
    """Prompter that returns pre-recorded answers and records what it showed."""

    def __init__(self, answers: Sequence[str]) -> None:
        self.answers = list(answers)
        self.questions: list[str] = []
        self.shown: list[tuple[str, int, int]] = []
        self.infos: list[str] = []
        self.warnings: list[str] = []

    def show_case(self, case: Case, *, index: int, total: int) -> None:
        self.shown.append((case.id, index, total))

    def ask(self, question: str, *, default: str = "") -> str:
        self.questions.append(question)
        if not self.answers:
            raise AssertionError(f"unexpected prompt: {question}")
        return self.answers.pop(0)

    def info(self, message: str) -> None:
        self.infos.append(message)

    def warning(self, message: str) -> None:
        self.warnings.append(message)


def test_approve_and_drop_split_the_cases() -> None:
    first, second = make_case("tc-01-login"), make_case("tc-02-logout")
    prompter = ScriptedPrompter(["a", "d"])

    result = CaseReviewer(prompter).review([first, second])

    assert [case.id for case in result.approved] == ["tc-01-login"]
    assert [case.id for case in result.dropped] == ["tc-02-logout"]
    assert result.edited == ()
    assert prompter.shown == [("tc-01-login", 1, 2), ("tc-02-logout", 2, 2)]


def test_approve_all_remaining_approves_the_rest_without_prompting() -> None:
    first, second = make_case("tc-01-login"), make_case("tc-02-logout")
    prompter = ScriptedPrompter(["A"])

    result = CaseReviewer(prompter).review([first, second])

    assert [case.id for case in result.approved] == ["tc-01-login", "tc-02-logout"]
    assert result.dropped == ()
    assert len(prompter.questions) == 1


def test_quit_drops_the_current_case_and_the_remaining_ones() -> None:
    first, second = make_case("tc-01-login"), make_case("tc-02-logout")
    prompter = ScriptedPrompter(["q"])

    result = CaseReviewer(prompter).review([first, second])

    assert result.approved == ()
    assert [case.id for case in result.dropped] == ["tc-01-login", "tc-02-logout"]


def test_edit_title_then_approve_records_the_change() -> None:
    case = make_case()
    prompter = ScriptedPrompter(["e", "t", "Better title", "f", "a"])

    result = CaseReviewer(prompter).review([case])

    assert result.approved[0].title == "Better title"
    assert result.approved[0].id == "tc-01-login"
    assert result.edited == ("tc-01-login",)


def test_edit_expected_accepts_pipe_separated_values() -> None:
    case = make_case()
    prompter = ScriptedPrompter(["e", "x", "First outcome | Second outcome", "f", "a"])

    result = CaseReviewer(prompter).review([case])

    assert result.approved[0].expected == ["First outcome", "Second outcome"]


def test_edit_expected_accepts_a_json_list() -> None:
    case = make_case()
    prompter = ScriptedPrompter(
        ["e", "x", '["First outcome", "Second outcome"]', "f", "a"]
    )

    result = CaseReviewer(prompter).review([case])

    assert result.approved[0].expected == ["First outcome", "Second outcome"]


def test_edit_data_accepts_a_json_object() -> None:
    case = make_case()
    prompter = ScriptedPrompter(
        ["e", "d", '{"username": "{{TEST_USERNAME}}"}', "f", "a"]
    )

    result = CaseReviewer(prompter).review([case])

    assert result.approved[0].data == {"username": "{{TEST_USERNAME}}"}


def test_edit_rule_ids_sets_new_ids_and_marks_the_case_edited() -> None:
    case = make_case()
    prompter = ScriptedPrompter(["e", "r", "VENDOR-ADD-1 | VENDOR-ADD-2", "f", "a"])

    result = CaseReviewer(prompter).review([case])

    assert result.approved[0].rule_ids == ["VENDOR-ADD-1", "VENDOR-ADD-2"]
    assert result.edited == ("tc-01-login",)


def test_rich_prompter_show_case_renders_rule_ids() -> None:
    buffer = StringIO()
    console = Console(
        file=buffer,
        width=200,
        force_terminal=False,
        color_system=None,
    )
    prompter = RichPrompter(console=console)
    case = make_case(rule_ids=["VENDOR-ADD-1", "VENDOR-ADD-2"])

    prompter.show_case(case, index=1, total=1)

    output = buffer.getvalue()
    assert "Rules: VENDOR-ADD-1, VENDOR-ADD-2" in output


def test_rich_prompter_show_case_renders_none_when_rule_ids_are_empty() -> None:
    buffer = StringIO()
    console = Console(
        file=buffer,
        width=200,
        force_terminal=False,
        color_system=None,
    )
    prompter = RichPrompter(console=console)

    prompter.show_case(make_case(), index=1, total=1)

    output = buffer.getvalue()
    assert "Rules: none" in output


def test_invalid_edit_is_rejected_and_the_case_is_kept() -> None:
    case = make_case()
    prompter = ScriptedPrompter(["e", "t", "", "f", "a"])

    result = CaseReviewer(prompter).review([case])

    assert result.approved[0].title == "Valid login"
    assert result.edited == ()
    assert len(prompter.warnings) == 1
    assert "title" in prompter.warnings[0]


def test_unknown_menu_choice_warns_and_reprompts() -> None:
    case = make_case()
    prompter = ScriptedPrompter(["z", "a"])

    result = CaseReviewer(prompter).review([case])

    assert len(result.approved) == 1
    assert len(prompter.warnings) == 1


def test_auto_approve_skips_the_prompter() -> None:
    cases = [make_case("tc-01-login"), make_case("tc-02-logout")]

    result = CaseReviewer(ScriptedPrompter([]), auto_approve=True).review(cases)

    assert [case.id for case in result.approved] == ["tc-01-login", "tc-02-logout"]
    assert result.dropped == ()
    assert result.edited == ()


def test_rich_prompter_keeps_the_raw_default(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_ask(
        question: str,
        *,
        default: str = "",
        console: Any = None,
        show_default: bool = True,
    ) -> str:
        seen["default"] = default
        return default

    monkeypatch.setattr("webtest_agent.review.Prompt.ask", fake_ask)
    prompter = RichPrompter(console=Console(file=StringIO()))

    assert prompter.ask("Keep?", default="[value]") == "[value]"
    assert seen["default"] == "[value]"


def test_review_result_rejects_a_case_in_both_sets() -> None:
    case = make_case()

    with pytest.raises(ReviewError, match="both approved and dropped"):
        ReviewResult(approved=(case,), dropped=(case,))


def test_review_result_rejects_duplicate_ids() -> None:
    case = make_case()

    with pytest.raises(ReviewError, match="duplicate ids"):
        ReviewResult(approved=(case, case))


def test_review_result_rejects_edited_ids_that_are_not_approved() -> None:
    case = make_case()

    with pytest.raises(ReviewError, match="edited ids"):
        ReviewResult(approved=(), dropped=(case,), edited=(case.id,))


def test_review_summary_counts_every_bucket() -> None:
    first, second = make_case("tc-01-login"), make_case("tc-02-logout")
    result = ReviewResult(approved=(first,), dropped=(second,), edited=(first.id,))

    assert result.total == 2
    assert result.summary() == {
        "generated": 2,
        "approved": 1,
        "dropped": 1,
        "edited": 1,
    }


def test_review_cases_helper_returns_the_split() -> None:
    case = make_case()

    result = review_cases([case], prompter=ScriptedPrompter(["a"]))

    assert result.approved == (case,)


def test_write_review_writes_only_approved_cases_and_redacts(tmp_path: Path) -> None:
    story = make_story()
    approved = make_case(data={"password": "s3cret-value"})
    dropped = make_case("tc-02-logout")
    result = ReviewResult(approved=(approved,), dropped=(dropped,))
    target = tmp_path / "nested" / "cases.json"
    redactor = SecretRedactor({"{{TEST_PASSWORD}}": "s3cret-value"})

    written = write_review(result, target, story=story, model="gemini-test", redactor=redactor)

    text = written.read_text(encoding="utf-8")
    payload = json.loads(text)
    assert "s3cret-value" not in text
    assert payload["spec_id"] == "login-smoke"
    assert payload["model"] == "gemini-test"
    assert payload["approved_count"] == 1
    assert payload["dropped_count"] == 1
    assert payload["dropped_case_ids"] == ["tc-02-logout"]
    assert [case["id"] for case in payload["cases"]] == ["tc-01-login"]
    assert payload["cases"][0]["data"]["password"] == "{{TEST_PASSWORD}}"


def test_write_review_writes_rule_ids_and_redacts_secret_values(tmp_path: Path) -> None:
    story = make_story()
    first = make_case(
        "tc-01-login",
        rule_ids=["VENDOR-ADD-1"],
        data={"password": "s3cret-value"},
    )
    second = make_case("tc-02-logout", rule_ids=["AUTH-2", "s3cret-value"])
    result = ReviewResult(approved=(first, second))
    target = tmp_path / "cases.json"
    redactor = SecretRedactor({"{{TEST_PASSWORD}}": "s3cret-value"})

    written = write_review(result, target, story=story, redactor=redactor)

    text = written.read_text(encoding="utf-8")
    payload = json.loads(text)
    assert "s3cret-value" not in text
    assert [case["rule_ids"] for case in payload["cases"]] == [
        ["VENDOR-ADD-1"],
        ["AUTH-2", "{{TEST_PASSWORD}}"],
    ]
    assert payload["cases"][0]["data"]["password"] == "{{TEST_PASSWORD}}"


def test_write_review_refuses_to_write_an_empty_approval(tmp_path: Path) -> None:
    result = ReviewResult(dropped=(make_case(),))

    with pytest.raises(ReviewError, match="no cases were approved"):
        write_review(result, tmp_path / "cases.json", story=make_story())
