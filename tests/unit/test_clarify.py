"""Unit tests for clarifying-question gap analysis.

The Gemini runnable is replaced by a fake object with ``invoke`` so no test
needs an API key or makes a network call.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from webtest_agent.clarify import (
    CLARIFY_SYSTEM_PROMPT,
    MAX_QUESTIONS,
    MAX_WHY_CHARS,
    Answer,
    Clarifier,
    ClarifyError,
    ClarifyingQuestion,
    GeneratedQuestions,
    NonInteractiveClarifier,
    build_clarify_prompt,
    collect_answers,
    find_gaps,
    format_answers,
)
from webtest_agent.context import AppContext, load_app_context, parse_features
from webtest_agent.context_story import ContextStory, make_context_story
from webtest_agent.safety.redact import SecretRedactor
from webtest_agent.selection import MemoryNote, select_for_story
from webtest_agent.skill_set import Skill

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_CONTEXT = REPO_ROOT / "tests" / "fixtures" / "app-context"

STORY_TEXT = (
    "A vendor should not be able to create a product without filling "
    "required fields."
)


class FakeQuestionModel:
    """A structured-output stand-in that records invoke calls."""

    def __init__(
        self,
        result: Any = None,
        *,
        error: BaseException | None = None,
    ) -> None:
        self.result = result
        self.error = error
        self.calls: list[list[Any]] = []

    def invoke(self, input: Any, **kwargs: Any) -> Any:  # noqa: A002
        self.calls.append((input, kwargs))
        if self.error is not None:
            raise self.error
        return self.result


class FakeClarifier:
    """Records every question and returns scripted answers in order."""

    def __init__(self, *answers: str, interactive: bool = True) -> None:
        self.interactive = interactive
        self._answers = list(answers)
        self.calls: list[tuple[ClarifyingQuestion, int, int]] = []

    def ask(self, question: ClarifyingQuestion, *, index: int, total: int) -> str:
        self.calls.append((question, index, total))
        if not self._answers:
            return ""
        return self._answers.pop(0)


@pytest.fixture()
def app_context() -> AppContext:
    return load_app_context(FIXTURE_CONTEXT, env={})


@pytest.fixture()
def story(app_context: AppContext) -> ContextStory:
    return make_context_story(app_context, STORY_TEXT)


# 1. a mapping with two questions yields two ClarifyingQuestions in order
def test_find_gaps_returns_questions_from_a_mapping_in_order(
    app_context: AppContext, story: ContextStory
) -> None:
    model = FakeQuestionModel(
        {
            "questions": [
                {
                    "question": "What message appears when a required field is empty?",
                    "why": "Expected outcome is not stated.",
                },
                {
                    "question": "Which account should create the product?",
                    "why": "The role is unclear.",
                },
            ]
        }
    )

    questions = find_gaps(app_context, story, model=model)

    assert [question.question for question in questions] == [
        "What message appears when a required field is empty?",
        "Which account should create the product?",
    ]
    assert [question.why for question in questions] == [
        "Expected outcome is not stated.",
        "The role is unclear.",
    ]
    assert all(isinstance(question, ClarifyingQuestion) for question in questions)

    assert len(model.calls) == 1
    messages, kwargs = model.calls[0]
    assert kwargs == {}
    assert isinstance(messages, list)
    assert isinstance(messages[0], SystemMessage)
    assert messages[0].content == CLARIFY_SYSTEM_PROMPT
    assert isinstance(messages[1], HumanMessage)
    assert STORY_TEXT in messages[1].content


# 2. empty questions -> []
def test_find_gaps_returns_empty_list_when_model_finds_no_gaps(
    app_context: AppContext, story: ContextStory
) -> None:
    model = FakeQuestionModel({"questions": []})

    assert find_gaps(app_context, story, model=model) == []


def test_find_gaps_accepts_generated_questions_instances(
    app_context: AppContext, story: ContextStory
) -> None:
    model = FakeQuestionModel(
        GeneratedQuestions(
            questions=[
                ClarifyingQuestion(
                    question="Which role creates the product?",
                    why="Role is ambiguous.",
                )
            ]
        )
    )

    questions = find_gaps(app_context, story, model=model)

    assert len(questions) == 1
    assert questions[0].question == "Which role creates the product?"


def test_find_gaps_accepts_objects_with_model_dump(
    app_context: AppContext, story: ContextStory
) -> None:
    class Dumpable:
        def model_dump(self) -> dict[str, Any]:
            return {
                "questions": [
                    {"question": "Is the SKU unique?", "why": "Rule is unclear."}
                ]
            }

    questions = find_gaps(app_context, story, model=FakeQuestionModel(Dumpable()))

    assert [question.question for question in questions] == ["Is the SKU unique?"]


# 3. cap at MAX_QUESTIONS, drop blanks, clip long why
def test_find_gaps_caps_drops_blanks_and_clips_why(
    app_context: AppContext, story: ContextStory
) -> None:
    long_why = "x" * (MAX_WHY_CHARS + 50)
    model = FakeQuestionModel(
        {
            "questions": [
                {"question": "First real question?", "why": long_why},
                {"question": "   ", "why": "Blank question should be dropped."},
                {"question": "Second real question?", "why": "Reason two."},
                {"question": "Third real question?", "why": "Reason three."},
                {"question": "Fourth real question?", "why": "Should be capped."},
            ]
        }
    )

    questions = find_gaps(app_context, story, model=model)

    assert len(questions) == MAX_QUESTIONS
    assert [question.question for question in questions] == [
        "First real question?",
        "Second real question?",
        "Third real question?",
    ]
    assert len(questions[0].why) == MAX_WHY_CHARS
    assert questions[0].why == long_why[:MAX_WHY_CHARS]


def test_find_gaps_honours_a_smaller_max_questions(
    app_context: AppContext, story: ContextStory
) -> None:
    model = FakeQuestionModel(
        {
            "questions": [
                {"question": "One?", "why": ""},
                {"question": "Two?", "why": ""},
                {"question": "Three?", "why": ""},
            ]
        }
    )

    questions = find_gaps(app_context, story, model=model, max_questions=2)

    assert [question.question for question in questions] == ["One?", "Two?"]


# 4. prompt includes app context, rule IDs, known bugs and story text
def test_build_clarify_prompt_includes_context_rules_bugs_and_story(
    app_context: AppContext, story: ContextStory
) -> None:
    prompt = build_clarify_prompt(app_context, story)

    assert "APP CONTEXT" in prompt
    assert "Acme Store" in prompt
    assert "FEATURES" in prompt
    assert "## Vendor adds a product" in prompt
    assert "- VENDOR-ADD-1: After a successful login" in prompt
    assert "- ADMIN-VENDOR-3: A vendor account trying to open" in prompt
    assert "KNOWN BUGS" in prompt
    assert "Do not test password reset emails" in prompt
    assert "USER STORY" in prompt
    assert STORY_TEXT in prompt


def test_build_clarify_prompt_omits_known_bugs_when_absent(
    app_context: AppContext, story: ContextStory
) -> None:
    context_without_bugs = replace(app_context, known_bugs=None)

    prompt = build_clarify_prompt(context_without_bugs, story)

    assert "KNOWN BUGS" not in prompt
    assert STORY_TEXT in prompt


def test_build_clarify_prompt_sends_only_matching_features_and_skills(
    app_context: AppContext,
) -> None:
    synthetic = parse_features(
        "## Checkout summary\n"
        "Tags: checkout, payments\n"
        "\n"
        "Checkout and payments prose.\n"
        "\n"
        "- CHECKOUT-1: Payment summary shows the total.\n"
    )
    focused = replace(app_context, features=(*synthetic, *app_context.features))
    story = make_context_story(focused, STORY_TEXT)

    prompt = build_clarify_prompt(focused, story)

    assert "APP CONTEXT" in prompt
    assert "KNOWN BUGS" in prompt
    assert "USER STORY" in prompt
    assert STORY_TEXT in prompt
    assert "## Vendor adds a product" in prompt
    assert "## Admin reviews vendors" in prompt
    assert "VENDOR-ADD-1" in prompt
    assert "ADMIN-VENDOR-3" in prompt
    assert "Checkout summary" not in prompt
    assert "CHECKOUT-1" not in prompt
    assert (
        "SKILLS (built-in guidance; lower authority than APP CONTEXT, "
        "FEATURES and USER STORY):"
    ) in prompt
    assert "## browser-interactions" in prompt
    assert "Forms and validation" in prompt


def test_build_clarify_prompt_renders_memory_only_when_present(
    app_context: AppContext, story: ContextStory
) -> None:
    note = MemoryNote(
        feature="Vendor adds a product",
        text="Confirmed edge case: empty SKU blocks submission.",
    )
    base = select_for_story(app_context, story.text)
    selection = replace(base, memory=(note,))
    empty_selection = replace(base, memory=())

    prompt = build_clarify_prompt(app_context, story, selection=selection)
    prompt_without_memory = build_clarify_prompt(
        app_context, story, selection=empty_selection
    )

    assert (
        "MEMORY (related notes; lower authority than the story and "
        "application documents):"
    ) in prompt
    assert (
        "- Vendor adds a product: Confirmed edge case: empty SKU blocks submission."
    ) in prompt
    assert "MEMORY (" not in prompt_without_memory


def test_build_clarify_prompt_notes_when_no_feature_matches(
    app_context: AppContext,
) -> None:
    story = make_context_story(app_context, "Zebra quasar nebula.")

    prompt = build_clarify_prompt(app_context, story)

    assert "FEATURES" in prompt
    assert "(no features.md section matched this story)" in prompt
    assert "## Vendor adds a product" not in prompt
    assert "VENDOR-ADD-1" not in prompt
    assert "ADMIN-VENDOR-3" not in prompt


def test_literal_secret_is_redacted_from_skill_and_memory_blocks(
    app_context: AppContext, story: ContextStory
) -> None:
    secret = "ultra-private-skill-value-789"
    redactor = SecretRedactor({"{{API_KEY}}": secret})
    base = select_for_story(app_context, story.text)
    selection = replace(
        base,
        skills=(
            Skill(
                name="leaky-skill",
                description="Leaky skill.",
                body=f"# Leaky Guide\n\nNever echo {secret}.",
            ),
        ),
        memory=(
            MemoryNote(
                feature="VENDOR-ADD-7",
                text=f"Observed leak: {secret}",
            ),
        ),
    )

    prompt = build_clarify_prompt(
        app_context,
        story,
        redactor=redactor,
        selection=selection,
    )

    assert secret not in prompt
    assert prompt.count("{{API_KEY}}") >= 2
    assert "## leaky-skill" in prompt
    assert "- VENDOR-ADD-7:" in prompt


# 5. a literal secret is redacted in the prompt and in returned questions
def test_literal_secret_is_redacted_in_prompt_and_questions(
    app_context: AppContext,
) -> None:
    secret = "ultra-private-value-123"
    redactor = SecretRedactor({"{{API_KEY}}": secret})
    context_with_secret = replace(
        app_context,
        app_md=app_context.app_md + f"\nDebug key: {secret}\n",
    )
    story = make_context_story(
        context_with_secret,
        f"A vendor signs in with {secret} and adds a product.",
    )
    model = FakeQuestionModel(
        {
            "questions": [
                {
                    "question": f"Should the vendor type {secret} on the login page?",
                    "why": f"The story mentions {secret}.",
                }
            ]
        }
    )

    prompt = build_clarify_prompt(
        context_with_secret, story, redactor=redactor
    )
    assert secret not in prompt
    assert "{{API_KEY}}" in prompt

    questions = find_gaps(
        context_with_secret, story, model=model, redactor=redactor
    )
    assert len(questions) == 1
    assert secret not in questions[0].question
    assert secret not in questions[0].why
    assert "{{API_KEY}}" in questions[0].question
    assert "{{API_KEY}}" in questions[0].why


# 6. a provider exception raises ClarifyError(provider_error=True) without secrets
def test_provider_exception_raises_clarify_error_without_secret(
    app_context: AppContext, story: ContextStory
) -> None:
    secret = "ultra-private-value-456"
    redactor = SecretRedactor({"{{API_KEY}}": secret})
    model = FakeQuestionModel(
        error=RuntimeError(f"401 unauthorized for API key {secret}")
    )

    with pytest.raises(ClarifyError) as info:
        find_gaps(app_context, story, model=model, redactor=redactor)

    assert info.value.provider_error is True
    message = str(info.value)
    assert secret not in message
    assert "{{API_KEY}}" in message


# 7. an unusable output shape raises ClarifyError
@pytest.mark.parametrize(
    "result",
    [
        None,
        {"foo": "bar"},
        {"questions": "not a list"},
        {"questions": [{"why": "missing question"}]},
        {"questions": [{"question": "Missing why?"}]},
        {"questions": [{"question": 123, "why": "wrong type"}]},
        123,
    ],
)
def test_unusable_output_shape_raises_clarify_error(
    app_context: AppContext, story: ContextStory, result: Any
) -> None:
    with pytest.raises(ClarifyError) as info:
        find_gaps(app_context, story, model=FakeQuestionModel(result))

    assert info.value.provider_error is False


# 8. collect_answers: interactive asks in order, non-interactive returns ()
def test_collect_answers_asks_every_question_in_order() -> None:
    questions = [
        ClarifyingQuestion(question="First?", why=""),
        ClarifyingQuestion(question="Second?", why=""),
        ClarifyingQuestion(question="Third?", why=""),
    ]
    clarifier = FakeClarifier("  Yes  ", "", "   ")

    answers = collect_answers(questions, clarifier)

    assert answers == (
        Answer(question="First?", answer="Yes"),
        Answer(question="Second?", answer=""),
        Answer(question="Third?", answer=""),
    )
    assert [(question.question, index, total) for question, index, total in clarifier.calls] == [
        ("First?", 1, 3),
        ("Second?", 2, 3),
        ("Third?", 3, 3),
    ]


def test_collect_answers_non_interactive_returns_empty_and_never_asks() -> None:
    questions = [
        ClarifyingQuestion(question="First?", why=""),
        ClarifyingQuestion(question="Second?", why=""),
    ]
    clarifier = FakeClarifier("Yes", interactive=False)

    answers = collect_answers(questions, clarifier)

    assert answers == ()
    assert clarifier.calls == []


def test_non_interactive_clarifier_never_asks() -> None:
    clarifier: Clarifier = NonInteractiveClarifier()
    question = ClarifyingQuestion(question="First?", why="")

    assert clarifier.interactive is False
    assert clarifier.ask(question, index=1, total=1) == ""


# 9. format_answers renders questions/answers, (no answer) and (none)
def test_format_answers_renders_questions_and_answers() -> None:
    rendered = format_answers(
        [
            Answer(question="Should the vendor see an error?", answer="Yes"),
            Answer(question="Which account is used?", answer=""),
        ]
    )

    assert rendered == (
        "- Q: Should the vendor see an error?\n"
        "  A: Yes\n"
        "- Q: Which account is used?\n"
        "  A: (no answer)"
    )


def test_format_answers_empty_is_none() -> None:
    assert format_answers(()) == "(none)"
