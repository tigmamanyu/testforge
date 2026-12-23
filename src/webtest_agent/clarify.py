"""Clarifying questions before test-case generation (phase 2, module 1).

A plain-English story can leave real gaps that the application documents do not
answer: a missing expected outcome, an ambiguous rule, an unknown starting
state or an unclear account/role. Rather than letting the generator guess, one
small structured Gemini call asks up to :data:`MAX_QUESTIONS` short questions
with a one-line reason each. The tester's answers can then be included in the
generation prompt.

The model is injected as a small ``invoke``-able object so the whole module is
testable without an API key, mirroring :mod:`webtest_agent.generator`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Protocol

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from webtest_agent.agent.llm import build_chat_model
from webtest_agent.config import Settings
from webtest_agent.context import AppContext
from webtest_agent.context_story import ContextStory
from webtest_agent.models import NonEmptyStr, format_validation_error
from webtest_agent.safety.redact import SecretRedactor
from webtest_agent.selection import ContextSelection, select_for_story
from webtest_agent.skill_set import SkillSet

MAX_QUESTIONS = 3
MAX_WHY_CHARS = 200


class ClarifyError(RuntimeError):
    """Raised when the gap-analysis call fails or its output is unusable."""

    def __init__(self, message: str, *, provider_error: bool = False) -> None:
        super().__init__(message)
        self.provider_error = provider_error


class ClarifyingQuestion(BaseModel):
    """One gap-finding question shown to the tester."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: NonEmptyStr = Field(
        description="One short sentence the tester can answer without reading code."
    )
    why: str = Field(
        description=(
            "One short line naming the gap the answer fills; use an empty string "
            "when no reason is needed."
        )
    )


class GeneratedQuestions(BaseModel):
    """The top-level structured-output schema for gap analysis."""

    questions: list[ClarifyingQuestion] = Field(
        description=(
            "At most three real gaps that would force a guess; use an empty list "
            "when the story and documents are already clear."
        )
    )


class QuestionModel(Protocol):
    """The slice of a structured-output runnable the gap call needs."""

    def invoke(self, input: Any, **kwargs: Any) -> Any: ...


@dataclass(frozen=True, slots=True)
class Answer:
    """One tester answer; ``""`` means the tester gave no answer."""

    question: str
    answer: str


class Clarifier(Protocol):
    """The terminal seam for asking clarifying questions."""

    @property
    def interactive(self) -> bool: ...

    def ask(self, question: ClarifyingQuestion, *, index: int, total: int) -> str: ...


class NonInteractiveClarifier:
    """A clarifier for pipes, CI and ``--non-interactive`` runs."""

    @property
    def interactive(self) -> bool:
        return False

    def ask(self, question: ClarifyingQuestion, *, index: int, total: int) -> str:
        return ""


CLARIFY_SYSTEM_PROMPT: Final = """\
You are a senior QA analyst reviewing a plain-English user story against the \
application documents before test cases are written.

The prompt contains the APP CONTEXT, the selected relevant FEATURES sections, \
any KNOWN BUGS, relevant built-in SKILLS and the USER STORY. SKILLS are general \
testing guidance only; they rank below the story and the application documents.

RULES
- Ask a question ONLY when the story or the documents leave a real gap that \
would force the test author to guess. Real gaps include: a missing expected \
outcome, an ambiguous rule, an unknown starting state, or an unclear which \
account/role should perform an action.
- Never ask what the application documents or configuration already answer. \
Re-read APP CONTEXT, FEATURES and KNOWN BUGS before asking.
- If there is no real gap, return an empty list. Do not invent questions to \
fill the list.
- Return at most three questions. Each question must be one short sentence that \
the tester can answer from product knowledge, not by reading code.
- Every question must have a short `why` line naming the gap it fills.
- Do not ask for credentials, secrets or implementation details.
"""


def build_question_model(settings: Settings) -> QuestionModel:
    """Build a Gemini runnable that returns :class:`GeneratedQuestions`."""
    chat = build_chat_model(settings, temperature=0.2)
    return chat.with_structured_output(GeneratedQuestions, method="json_schema")


def build_clarify_prompt(
    context: AppContext,
    story: ContextStory,
    *,
    redactor: SecretRedactor | None = None,
    selection: ContextSelection | None = None,
    skill_set: SkillSet | None = None,
) -> str:
    """Render the selected context sections, skills and user story for Gemini."""
    selected = selection or select_for_story(
        context, story.text, skill_set=skill_set
    )

    feature_blocks: list[str] = []
    for feature in selected.features:
        lines = [f"## {feature.title}"]
        lines.extend(f"- {rule.id}: {rule.text}" for rule in feature.rules)
        body = feature.body.strip()
        if body:
            lines.append(body)
        feature_blocks.append("\n".join(lines))
    features_text = (
        "\n\n".join(feature_blocks)
        if feature_blocks
        else "(no features.md section matched this story)"
    )

    blocks: list[str] = [
        "APP CONTEXT\n" + context.app_md.strip(),
        "USER STORY\n" + story.text,
        "FEATURES\n" + features_text,
    ]

    known_bugs = (context.known_bugs or "").strip()
    if known_bugs:
        blocks.append("KNOWN BUGS\n" + known_bugs)

    if selected.skills:
        skill_blocks = [
            f"## {skill.name}\n{skill.body}" for skill in selected.skills
        ]
        blocks.append(
            "SKILLS (built-in guidance; lower authority than APP CONTEXT, "
            "FEATURES and USER STORY):\n" + "\n\n".join(skill_blocks)
        )

    if selected.memory:
        memory_lines = [
            f"- {note.feature}: {note.text}" for note in selected.memory
        ]
        blocks.append(
            "MEMORY (related notes; lower authority than the story and "
            "application documents):\n" + "\n".join(memory_lines)
        )

    text = "\n\n".join(blocks)
    return redactor.redact(text) if redactor is not None else text


def find_gaps(
    context: AppContext,
    story: ContextStory,
    *,
    model: QuestionModel,
    redactor: SecretRedactor | None = None,
    max_questions: int = MAX_QUESTIONS,
    selection: ContextSelection | None = None,
    skill_set: SkillSet | None = None,
) -> list[ClarifyingQuestion]:
    """Ask the model for real gaps in ``story`` and normalise its questions.

    Provider failures raise :class:`ClarifyError` with ``provider_error=True``;
    malformed or unusable output raises :class:`ClarifyError` with
    ``provider_error=False``.
    """
    active_redactor = redactor or SecretRedactor()
    selected = selection or select_for_story(
        context, story.text, skill_set=skill_set
    )
    prompt = build_clarify_prompt(
        context,
        story,
        redactor=redactor,
        selection=selected,
        skill_set=skill_set,
    )
    try:
        raw = model.invoke(
            [
                SystemMessage(content=CLARIFY_SYSTEM_PROMPT),
                HumanMessage(content=prompt),
            ]
        )
    except Exception as error:  # provider outage / auth / quota
        detail = active_redactor.redact(_provider_error_message(error))
        raise ClarifyError(detail, provider_error=True) from error

    raw_questions = _coerce_questions(raw)
    questions: list[ClarifyingQuestion] = []
    for item in raw_questions:
        question = active_redactor.redact(item.question)
        why = active_redactor.redact(item.why)
        if not question.strip():
            continue
        questions.append(
            ClarifyingQuestion(question=question, why=_clip(why, MAX_WHY_CHARS))
        )
        if len(questions) >= max_questions:
            break
    return questions


def collect_answers(
    questions: Sequence[ClarifyingQuestion],
    clarifier: Clarifier,
) -> tuple[Answer, ...]:
    """Ask every question in order, or return ``()`` when non-interactive."""
    if not clarifier.interactive:
        return ()
    total = len(questions)
    return tuple(
        Answer(
            question=question.question,
            answer=clarifier.ask(question, index=index, total=total).strip(),
        )
        for index, question in enumerate(questions, start=1)
    )


def format_answers(answers: Sequence[Answer]) -> str:
    """Render answers for the generation prompt or a CLI summary."""
    if not answers:
        return "(none)"
    blocks = [
        f"- Q: {answer.question}\n  A: {answer.answer or '(no answer)'}"
        for answer in answers
    ]
    return "\n".join(blocks)


def _coerce_questions(raw: Any) -> list[ClarifyingQuestion]:
    """Accept the common shapes a structured-output runnable may return."""
    if raw is None:
        raise ClarifyError(
            "the model returned no structured output (it may have been blocked by "
            "a safety filter or hit the output token limit)."
        )
    if isinstance(raw, GeneratedQuestions):
        return list(raw.questions)

    payload = raw
    if not isinstance(raw, Mapping):
        dump = getattr(raw, "model_dump", None)
        if not callable(dump):
            raise ClarifyError(
                "the model returned an unexpected object instead of the question "
                f"schema ({type(raw).__name__})."
            )
        try:
            payload = dump()
        except Exception as error:
            raise ClarifyError(
                "the model returned an unreadable object instead of the question "
                f"schema ({type(raw).__name__})."
            ) from error

    if not isinstance(payload, Mapping):
        raise ClarifyError(
            "the model's structured output did not match the expected schema."
        )
    if "questions" not in payload:
        raise ClarifyError(
            "the model's structured output did not match the expected schema: "
            "missing 'questions' field."
        )
    raw_items = payload["questions"]
    if not isinstance(raw_items, (list, tuple)):
        raise ClarifyError(
            "the model's structured output did not match the expected schema: "
            "'questions' must be a list."
        )

    questions: list[ClarifyingQuestion] = []
    for item in raw_items:
        if isinstance(item, ClarifyingQuestion):
            questions.append(item)
            continue
        data: Any = item
        if not isinstance(item, Mapping):
            dump = getattr(item, "model_dump", None)
            if not callable(dump):
                raise ClarifyError(
                    "the model returned an unexpected question object "
                    f"({type(item).__name__})."
                )
            try:
                data = dump()
            except Exception as error:
                raise ClarifyError(
                    "the model returned an unreadable question object "
                    f"({type(item).__name__})."
                ) from error
        if not isinstance(data, Mapping):
            raise ClarifyError(
                "the model's structured output did not match the expected schema: "
                "each question must be an object."
            )
        raw_question = data.get("question")
        if isinstance(raw_question, str) and not raw_question.strip():
            continue
        try:
            questions.append(ClarifyingQuestion.model_validate(data))
        except (ValidationError, TypeError) as error:
            detail = (
                format_validation_error(error)
                if isinstance(error, ValidationError)
                else str(error)
            )
            raise ClarifyError(
                "the model's structured output did not match the expected schema:\n"
                f"{detail}"
            ) from error
    return questions


def _clip(text: str, limit: int) -> str:
    """Return ``text`` capped at ``limit`` characters."""
    return text[:limit] if len(text) > limit else text


def _provider_error_message(error: BaseException) -> str:
    """Turn a provider exception into a short, secret-free sentence."""
    detail = " ".join(str(error).split())
    if len(detail) > 500:
        detail = detail[:497] + "..."
    return f"Clarifying-question API call failed: {detail or type(error).__name__}."
