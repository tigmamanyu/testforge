"""Turn a user story into reviewed-ready test cases with Gemini (M7).

The generator asks Gemini for *structured* output, so the model never has to be
parsed out of prose. The response schema below is intentionally simpler than
:class:`~webtest_agent.models.TestCase`: it uses no free-form dictionaries and
no defaults, because those are the shapes Gemini's structured-output API is
least reliable at. :func:`_to_cases` maps the model's output into the stricter
domain model, assigns deterministic ids and enforces the quality rules from
PLAN.md §6/M7:

* every acceptance criterion must be covered by at least one case;
* at least one negative case and one boundary case must be present;
* the number of cases is capped so one prompt cannot blow up cost;
* secrets stay placeholders, and a model that tries to replace a placeholder
  with invented data is ignored in favour of the story's test data.

The model is injected as a small ``invoke``-able object, which keeps the whole
module testable without an API key.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, Protocol

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field, ValidationError

from webtest_agent.agent.llm import build_chat_model
from webtest_agent.agent.prompts import format_test_data
from webtest_agent.clarify import Answer, format_answers
from webtest_agent.config import ConfigError, Settings
from webtest_agent.context import AppContext
from webtest_agent.context_story import ContextStory
from webtest_agent.models import Expectation, Story, TestCase, format_validation_error
from webtest_agent.safety.redact import SecretRedactor
from webtest_agent.selection import (
    ContextSelection,
    match_skills,
    select_for_story,
)
from webtest_agent.skill_set import SkillSet, get_skill_set

CaseCategory = Literal["positive", "negative", "boundary"]

DEFAULT_MAX_CASES: Final = 10
DEFAULT_TARGET_CASES: Final = 6
DEFAULT_MAX_ATTEMPTS: Final = 2
DEFAULT_TEMPERATURE: Final = 0.2

_SLUG = re.compile(r"[^a-z0-9]+")
_MAX_SLUG_CHARS: Final = 40


class GenerationError(RuntimeError):
    """Raised when test cases cannot be generated or fail validation.

    ``provider_error`` is true when the failure came from the Gemini API call
    itself rather than from the model's output. The CLI uses it to suggest a
    fix (API key, model name, quota) instead of blaming the prompt.
    """

    def __init__(self, message: str, *, provider_error: bool = False) -> None:
        super().__init__(message)
        self.provider_error = provider_error


class GeneratedDataEntry(BaseModel):
    """One key/value pair of test data proposed for a case."""

    key: str = Field(description="Test-data key, e.g. username or search_term.")
    value: str = Field(
        description=(
            "Value to type. Use any {{NAME}} placeholder from TEST DATA exactly "
            "as shown; never invent a real credential."
        )
    )


class GeneratedCase(BaseModel):
    """The model-facing shape of one test case.

    Every field is required and list-typed fields may be empty. Gemini handles
    that shape far more reliably than optional fields with defaults.
    """

    title: str = Field(description="Short, specific test-case title.")
    goal: str = Field(description="What this case proves, in one or two sentences.")
    category: CaseCategory = Field(
        description=(
            "positive for a happy path, negative for an expected rejection, "
            "boundary for empty/min/max/edge input."
        )
    )
    covers: list[str] = Field(
        description="Acceptance-criterion ids this case covers, copied exactly."
    )
    preconditions: list[str] = Field(
        description="State required before the test; use an empty list for none."
    )
    expected: list[str] = Field(
        description=(
            "Observable outcomes the test must verify. Each one must be checkable "
            "by a browser assertion, not by opinion."
        )
    )
    data: list[GeneratedDataEntry] = Field(
        description="Key/value test data for this case; use an empty list for none."
    )
    tags: list[str] = Field(description="Short tags; use an empty list for none.")


class GeneratedCases(BaseModel):
    """The top-level structured-output schema."""

    cases: list[GeneratedCase] = Field(
        description="The complete set of test cases for the story."
    )


class GeneratedContextCase(BaseModel):
    """The model-facing shape of one context-mode test case.

    Same required, no-defaults shape as :class:`GeneratedCase`: ``rule_ids``
    cites rules from ``features.md`` and may be empty only when the
    expectations come straight from the user story.
    """

    title: str = Field(description="Short, specific test-case title.")
    goal: str = Field(description="What this case proves, in one or two sentences.")
    category: CaseCategory = Field(
        description=(
            "positive for a happy path, negative for an expected rejection, "
            "boundary for empty/min/max/edge input."
        )
    )
    rule_ids: list[str] = Field(
        description=(
            "Rule ids from features.md (for example VENDOR-ADD-4) that justify "
            "this case's expected outcomes; use an empty list only when the "
            "expectations come directly from the user story."
        )
    )
    preconditions: list[str] = Field(
        description="State required before the test; use an empty list for none."
    )
    expected: list[str] = Field(
        description=(
            "Observable outcomes the test must verify. Each one must be checkable "
            "by a browser assertion, not by opinion."
        )
    )
    data: list[GeneratedDataEntry] = Field(
        description="Key/value test data for this case; use an empty list for none."
    )
    tags: list[str] = Field(description="Short tags; use an empty list for none.")


class GeneratedContextCases(BaseModel):
    """The top-level structured-output schema for context-mode generation."""

    cases: list[GeneratedContextCase] = Field(
        description="The complete set of test cases for the story."
    )


class StructuredCaseModel(Protocol):
    """The slice of a structured-output runnable the generator needs."""

    def invoke(self, input: Any, **kwargs: Any) -> Any: ...


GENERATION_SYSTEM_PROMPT: Final = """\
You are a senior QA engineer writing executable browser test cases for a web \
application. You turn a user story and its acceptance criteria into a small, \
high-value set of tests that another agent will run in a real browser.

RULES
- Cover every acceptance criterion at least once. Copy each criterion id \
exactly into the `covers` list of every case that tests it.
- Include at least one positive (happy-path) case, at least one negative case \
(an expected rejection or error path) and at least one boundary case (empty, \
missing, minimum, maximum or otherwise edge input).
- One case should prove one coherent user-visible behaviour. Do not combine \
unrelated checks into a single case.
- `expected` outcomes must be observable in the page: a URL, visible text, an \
element's presence/absence, a count or an error message. Do not write \
outcomes such as "the app works" or "the user is happy".
- When an acceptance criterion carries an `expect` annotation, at least one \
case covering that criterion must include an `expected` outcome that matches \
its `url_path` and/or `text_visible`.
- Do not prescribe CSS selectors or implementation details; the browser agent \
discovers the page itself.
- `data` may only use keys from TEST DATA, or literal values explicitly \
described in the story. For credentials and other secrets, use the \
placeholders exactly as shown ({{NAME}}, for example {{TEST_USERNAME}}, \
{{TEST_PASSWORD}}, {{ADMIN_PASSWORD}}); never invent a credential, email \
address or personal detail.
- `preconditions` should be short and actionable, or an empty list.
- Keep the total number of cases within the requested maximum.
"""


CONTEXT_GENERATION_SYSTEM_PROMPT: Final = """\
You are a senior QA engineer proposing browser test cases from a plain-English \
user story plus application documents (APP CONTEXT, FEATURES, KNOWN BUGS and \
TEST DATA).

AUTHORITY
- Follow the hard constraints in APP CONTEXT first (for example, never trigger \
a real payment). Next comes the USER STORY, then FEATURES, then KNOWN BUGS, \
then built-in SKILLS, then memory.
- Only the relevant FEATURES sections selected for this story are included; \
rule IDs in `rule_ids` must come from the rules shown in those FEATURES \
sections, never from an unshown section or invention.
- Built-in SKILLS are general testing guidance only and rank below the story \
and the application documents.
- Expectations come from the story or the documents, never from assuming what \
the app currently does.
- Never propose tests for anything KNOWN BUGS / DO NOT TEST says not to test or \
not to touch; do not duplicate a known bug as a new expectation.

RULES
- Each case lists in `rule_ids` the exact rule IDs from the shown FEATURES \
sections it relies on; never invent a rule ID. Copy each rule ID exactly as \
shown. An empty list is allowed only for expectations taken directly from the \
user story.
- Include at least one positive (happy-path) case, at least one negative case \
(an expected rejection or error path) and at least one boundary case (empty, \
missing, minimum, maximum or otherwise edge input), including negative and \
boundary cases the documents imply.
- One case should prove one coherent user-visible behaviour. Do not combine \
unrelated checks into a single case.
- `expected` outcomes must be observable in the page: a URL, visible text, an \
element's presence/absence, a count, an error message or focus. Do not write \
outcomes such as "the app works" or "the user is happy".
- Respect the hard constraints in APP CONTEXT (for example, never trigger a \
real payment); do not invent credentials or personal data.
- Use `{{NAME}}` placeholders from TEST DATA exactly as shown; never type or \
invent a secret.
- Do not prescribe CSS selectors or implementation details; the browser agent \
discovers the page itself.
- `preconditions` should be short and actionable, or an empty list.
- Keep the total number of cases within the requested maximum.
"""


@dataclass(frozen=True, slots=True)
class GeneratorConfig:
    """Limits and quality gates for one generation call."""

    max_cases: int = DEFAULT_MAX_CASES
    target_cases: int = DEFAULT_TARGET_CASES
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    temperature: float = DEFAULT_TEMPERATURE
    max_output_tokens: int | None = None
    require_negative: bool = True
    require_boundary: bool = True

    def __post_init__(self) -> None:
        if self.max_cases < 1:
            raise ValueError("max_cases must be at least 1")
        if self.target_cases < 1:
            raise ValueError("target_cases must be at least 1")
        if self.target_cases > self.max_cases:
            raise ValueError("target_cases must not exceed max_cases")
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if not 0.0 <= self.temperature <= 2.0:
            raise ValueError("temperature must be between 0 and 2")
        if self.max_output_tokens is not None and self.max_output_tokens < 1:
            raise ValueError("max_output_tokens must be positive when set")


def build_generation_model(
    settings: Settings, *, config: GeneratorConfig | None = None
) -> StructuredCaseModel:
    """Build a Gemini runnable that returns :class:`GeneratedCases`.

    ``json_schema`` mode uses Gemini's native structured-output API. The
    LangChain integration inlines nested models and resolves ``$ref`` before
    the request, so the nested data-entry schema is safe to use.
    """
    cfg = config or GeneratorConfig()
    chat = build_chat_model(
        settings,
        temperature=cfg.temperature,
        max_output_tokens=cfg.max_output_tokens,
    )
    return chat.with_structured_output(GeneratedCases, method="json_schema")


def _format_expectation(expect: Expectation | None) -> str:
    """Render an ``expect`` annotation for the generation brief."""
    if expect is None:
        return ""
    details: list[str] = []
    if expect.url_path:
        details.append(f"url_path={expect.url_path}")
    if expect.text_visible:
        details.append(f"text_visible={expect.text_visible!r}")
    for key, value in (expect.model_extra or {}).items():
        details.append(f"{key}={value!r}")
    return f" (expect: {', '.join(details)})" if details else ""


def build_generation_prompt(
    story: Story,
    *,
    config: GeneratorConfig | None = None,
    redactor: SecretRedactor | None = None,
    skill_set: SkillSet | None = None,
) -> str:
    """Render the story brief sent to Gemini.

    The prompt contains placeholders, never real credentials. The test-data
    section is redacted as a second line of defence in case a spec contains a
    literal secret instead of a placeholder.
    """
    cfg = config or GeneratorConfig()
    active_skill_set = skill_set or get_skill_set()
    skill_query = "\n".join(
        [
            story.title,
            story.user_story,
            *story.preconditions,
            *(criterion.criterion for criterion in story.acceptance_criteria),
            *story.tags,
        ]
    )
    matched_skills = match_skills(active_skill_set, skill_query)
    criteria = "\n".join(
        f"- {criterion.id}: {criterion.criterion}{_format_expectation(criterion.expect)}"
        for criterion in story.acceptance_criteria
    )
    tags = ", ".join(story.tags) or "(none)"
    lines = [
        f"STORY {story.id}: {story.title}",
        "",
        f"BASE URL: {story.base_url}",
    ]
    if story.start_path:
        lines.append(f"START PAGE: {story.start_path}")
    lines.extend(["", "USER STORY:", story.user_story, ""])
    if story.preconditions:
        lines.append("PRECONDITIONS (assume these are true):")
        lines.extend(f"- {item}" for item in story.preconditions)
        lines.append("")
    lines.extend(
        [
            "ACCEPTANCE CRITERIA (every id must be covered):",
            criteria,
            "",
            "TEST DATA AVAILABLE (placeholders are substituted by the browser tools):",
            format_test_data(story.test_data, redactor=redactor),
            "",
            f"TAGS: {tags}",
        ]
    )
    if story.hints.known_routes or story.hints.out_of_scope:
        lines.extend(["", "HINTS:"])
        if story.hints.known_routes:
            routes = ", ".join(
                f"{name} -> {path}" for name, path in story.hints.known_routes.items()
            )
            lines.append(f"- Known routes: {routes}")
        if story.hints.out_of_scope:
            lines.append(f"- Out of scope: {'; '.join(story.hints.out_of_scope)}")
    if matched_skills:
        skill_sections = "\n\n".join(
            f"## {skill.name}\n{skill.body}" for skill in matched_skills
        )
        lines.extend(
            [
                "",
                "BUILT-IN TESTING SKILLS (general guidance; lower authority "
                "than the story and acceptance criteria):",
                skill_sections,
            ]
        )
    lines.extend(
        [
            "",
            "REQUEST",
            f"Generate between 1 and {cfg.max_cases} test cases. Aim for about "
            f"{cfg.target_cases} cases; fewer is fine for a small story.",
        ]
    )
    requirements: list[str] = [
        "Every acceptance criterion id must appear in at least one case's `covers` list.",
    ]
    if cfg.require_negative:
        requirements.append("Include at least one case with category `negative`.")
    if cfg.require_boundary:
        requirements.append(
            "Include at least one case with category `boundary` (empty, missing, "
            "minimum, maximum or otherwise edge input)."
        )
    lines.extend(f"- {requirement}" for requirement in requirements)
    text = "\n".join(lines)
    return redactor.redact(text) if redactor is not None else text


def build_context_generation_prompt(
    context: AppContext,
    story: ContextStory,
    *,
    config: GeneratorConfig | None = None,
    redactor: SecretRedactor | None = None,
    answers: Sequence[Answer] = (),
    selection: ContextSelection | None = None,
    skill_set: SkillSet | None = None,
) -> str:
    """Render the context-mode brief sent to Gemini.

    Only the app context, the selected relevant ``features.md`` sections,
    matched built-in skills and optional related memory notes are sent; the
    story always comes before features, skills and memory in authority order.
    Secrets stay placeholders and the finished text is redacted as a second
    line of defence.
    """
    cfg = config or GeneratorConfig()
    selected = selection or select_for_story(
        context, story.text, skill_set=skill_set
    )
    feature_blocks = [
        f"## {feature.title}\n{feature.body}" for feature in selected.features
    ]
    features_text = (
        "\n\n".join(feature_blocks)
        if feature_blocks
        else "(no features.md section matched this story)"
    )

    blocks: list[str] = [
        "APP CONTEXT (app.md):\n" + context.app_md.strip(),
        f"USER STORY ({story.id}):\n{story.text}",
    ]
    if answers:
        blocks.append(
            "TESTER ANSWERS (clarifications):\n" + format_answers(answers)
        )
    blocks.append("FEATURES (features.md):\n" + features_text)

    known_bugs = (context.known_bugs or "").strip()
    if known_bugs:
        blocks.append("KNOWN BUGS (known-bugs.md):\n" + known_bugs)

    if selected.skills:
        skill_blocks = [
            f"## {skill.name}\n{skill.body}" for skill in selected.skills
        ]
        blocks.append(
            "SKILLS (built-in guidance; lower authority than APP CONTEXT, "
            "FEATURES, KNOWN BUGS and USER STORY):\n" + "\n\n".join(skill_blocks)
        )

    if selected.memory:
        memory_lines = [
            f"- {note.feature}: {note.text}" for note in selected.memory
        ]
        blocks.append(
            "MEMORY (related notes; lower authority than the story and "
            "application documents):\n" + "\n".join(memory_lines)
        )

    blocks.append(
        "TEST DATA AVAILABLE (placeholders are substituted by the browser tools):\n"
        + format_test_data(context.test_data, redactor=redactor)
    )

    request_lines = [
        "REQUEST",
        f"Generate between 1 and {cfg.max_cases} test cases. Aim for about "
        f"{cfg.target_cases} cases; fewer is fine for a small story.",
    ]
    requirements: list[str] = []
    if cfg.require_negative:
        requirements.append("Include at least one case with category `negative`.")
    if cfg.require_boundary:
        requirements.append(
            "Include at least one case with category `boundary` (empty, missing, "
            "minimum, maximum or otherwise edge input)."
        )
    request_lines.extend(f"- {requirement}" for requirement in requirements)
    blocks.append("\n".join(request_lines))

    text = "\n\n".join(blocks)
    return redactor.redact(text) if redactor is not None else text


def slugify(value: str, *, limit: int = _MAX_SLUG_CHARS) -> str:
    """Turn a title into a short, id-safe slug."""
    slug = _SLUG.sub("-", value.strip().lower()).strip("-")
    return slug[:limit].strip("-")


def make_case_id(index: int, title: str) -> str:
    """Build a deterministic, unique, path-safe case id.

    ``index`` is 1-based and guarantees uniqueness even when two cases share a
    title; the slug only makes the id readable in run folders.
    """
    slug = slugify(title)
    return f"tc-{index:02d}-{slug}" if slug else f"tc-{index:02d}"


class TestCaseGenerator:
    """Generate validated test cases from a :class:`Story`.

    Pass ``model`` to inject a fake structured-output runnable in tests, or
    ``settings`` to build a Gemini client. The generator retries once by
    default when the *output* is unusable (missing coverage, no negative case,
    malformed schema); provider/API errors are surfaced immediately with a
    readable hint instead of being retried blindly.
    """

    def __init__(
        self,
        *,
        model: StructuredCaseModel | None = None,
        settings: Settings | None = None,
        config: GeneratorConfig | None = None,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self.config = config or GeneratorConfig()
        self.settings = settings
        self.redactor = redactor or (
            SecretRedactor.from_settings(settings) if settings is not None else SecretRedactor()
        )
        if model is None:
            if settings is None:
                raise GenerationError(
                    "TestCaseGenerator needs a model or settings with GEMINI_MODEL "
                    "and GOOGLE_API_KEY."
                )
            try:
                model = build_generation_model(settings, config=self.config)
            except ConfigError as error:
                raise GenerationError(str(error), provider_error=True) from error
        self.model = model

    def generate(self, story: Story) -> list[TestCase]:
        """Return a validated, ordered list of test cases for ``story``.

        The result is ready for the review step (``review.py``); nothing is
        written to disk here.
        """
        prompt = build_generation_prompt(story, config=self.config, redactor=self.redactor)
        feedback = ""
        last_error: GenerationError | None = None

        for _ in range(1, self.config.max_attempts + 1):
            message = prompt
            if feedback:
                message = (
                    f"{prompt}\n\n"
                    "REPAIR REQUIRED\n"
                    f"The previous response was rejected:\n{feedback}\n"
                    "Return the complete corrected set of cases."
                )
            try:
                raw = self.model.invoke(
                    [
                        SystemMessage(content=GENERATION_SYSTEM_PROMPT),
                        HumanMessage(content=message),
                    ]
                )
            except Exception as error:  # provider outage / auth / quota
                detail = self.redactor.redact(_provider_error_message(error))
                raise GenerationError(detail, provider_error=True) from error

            try:
                generated = _coerce_generated(raw)
                return self._to_cases(story, generated)
            except GenerationError as error:
                last_error = error
                feedback = str(error)

        attempts = self.config.max_attempts
        raise GenerationError(
            f"Gemini did not produce valid test cases after {attempts} attempt(s): "
            f"{last_error}"
        )

    def generate_from_context(
        self,
        story: ContextStory,
        *,
        answers: Sequence[Answer] = (),
        selection: ContextSelection | None = None,
        skill_set: SkillSet | None = None,
    ) -> list[TestCase]:
        """Return validated test cases for a plain-English story + app context.

        Uses the same attempt/repair loop as :meth:`generate`; unknown rule
        IDs and quality-gate failures trigger a repair retry.
        """
        selected = selection or select_for_story(
            story.context, story.text, skill_set=skill_set
        )
        prompt = build_context_generation_prompt(
            story.context,
            story,
            config=self.config,
            redactor=self.redactor,
            answers=answers,
            selection=selected,
            skill_set=skill_set,
        )
        feedback = ""
        last_error: GenerationError | None = None

        for _ in range(1, self.config.max_attempts + 1):
            message = prompt
            if feedback:
                message = (
                    f"{prompt}\n\n"
                    "REPAIR REQUIRED\n"
                    f"The previous response was rejected:\n{feedback}\n"
                    "Return the complete corrected set of cases."
                )
            try:
                raw = self.model.invoke(
                    [
                        SystemMessage(content=CONTEXT_GENERATION_SYSTEM_PROMPT),
                        HumanMessage(content=message),
                    ]
                )
            except Exception as error:  # provider outage / auth / quota
                detail = self.redactor.redact(_provider_error_message(error))
                raise GenerationError(detail, provider_error=True) from error

            try:
                generated = _coerce_context_generated(raw)
                return self._to_context_cases(story, generated)
            except GenerationError as error:
                last_error = error
                feedback = str(error)

        attempts = self.config.max_attempts
        raise GenerationError(
            f"Gemini did not produce valid test cases after {attempts} attempt(s): "
            f"{last_error}"
        )

    def _to_cases(self, story: Story, generated: GeneratedCases) -> list[TestCase]:
        """Validate the model output and map it onto :class:`TestCase`."""
        items = list(generated.cases)[: self.config.max_cases]
        if not items:
            raise GenerationError(
                "the model returned no cases (it may have been blocked by a safety "
                "filter or hit the output token limit)."
            )

        known_criteria = {criterion.id for criterion in story.acceptance_criteria}
        covered: set[str] = set()
        categories: Counter[str] = Counter()
        cases: list[TestCase] = []

        for index, item in enumerate(items, start=1):
            covers = _clean_covers(item.covers)
            safe_title = self.redactor.redact(item.title)
            if not covers:
                raise GenerationError(
                    f"case {index} ({safe_title!r}) does not list any acceptance "
                    "criterion id in `covers`."
                )
            unknown = sorted(set(covers) - known_criteria)
            if unknown:
                raise GenerationError(
                    f"case {index} ({safe_title!r}) covers unknown acceptance "
                    f"criterion id(s): {', '.join(unknown)}. Use only: "
                    f"{', '.join(sorted(known_criteria))}."
                )

            try:
                case = TestCase(
                    id=make_case_id(index, safe_title),
                    title=safe_title,
                    goal=self.redactor.redact(item.goal),
                    preconditions=[self.redactor.redact(text) for text in item.preconditions],
                    expected=[self.redactor.redact(text) for text in item.expected],
                    data=self._merge_data(story, item.data),
                    tags=[
                        self.redactor.redact(tag)
                        for tag in [*story.tags, item.category, *item.tags]
                    ],
                )
            except ValidationError as error:
                raise GenerationError(
                    f"case {index} ({safe_title!r}) is invalid:\n"
                    f"{format_validation_error(error)}"
                ) from error

            cases.append(case)
            covered.update(covers)
            categories[item.category] += 1

        missing = sorted(known_criteria - covered)
        if missing:
            raise GenerationError(
                "the generated cases do not cover acceptance criterion id(s): "
                f"{', '.join(missing)}. Add at least one case for each."
            )
        if self.config.require_negative and categories["negative"] == 0:
            raise GenerationError(
                "the generated cases contain no negative case. Add a case that "
                "tests an expected rejection or error path."
            )
        if self.config.require_boundary and categories["boundary"] == 0:
            raise GenerationError(
                "the generated cases contain no boundary case. Add a case that "
                "tests empty, missing, minimum, maximum or otherwise edge input."
            )
        return cases

    def _to_context_cases(
        self, story: ContextStory, generated: GeneratedContextCases
    ) -> list[TestCase]:
        """Validate context-mode model output and map it onto :class:`TestCase`."""
        items = list(generated.cases)[: self.config.max_cases]
        if not items:
            raise GenerationError(
                "the model returned no cases (it may have been blocked by a safety "
                "filter or hit the output token limit)."
            )

        valid_rule_ids = set(story.context.rules)
        categories: Counter[str] = Counter()
        cases: list[TestCase] = []

        for index, item in enumerate(items, start=1):
            safe_title = self.redactor.redact(item.title)
            rule_ids = _clean_rule_ids(item.rule_ids)
            unknown = [rule_id for rule_id in rule_ids if rule_id not in valid_rule_ids]
            if unknown:
                raise GenerationError(
                    f"case {index} ({safe_title!r}) cites unknown rule id(s): "
                    f"{', '.join(unknown)}. Use only: "
                    f"{', '.join(sorted(valid_rule_ids))}."
                )
            try:
                case = TestCase(
                    id=make_case_id(index, safe_title),
                    title=safe_title,
                    goal=self.redactor.redact(item.goal),
                    preconditions=[
                        self.redactor.redact(text) for text in item.preconditions
                    ],
                    expected=[self.redactor.redact(text) for text in item.expected],
                    data=self._merge_test_data(story.context.test_data, item.data),
                    tags=[
                        self.redactor.redact(tag)
                        for tag in [item.category, *item.tags]
                    ],
                    rule_ids=rule_ids,
                )
            except ValidationError as error:
                raise GenerationError(
                    f"case {index} ({safe_title!r}) is invalid:\n"
                    f"{format_validation_error(error)}"
                ) from error

            cases.append(case)
            categories[item.category] += 1

        if self.config.require_negative and categories["negative"] == 0:
            raise GenerationError(
                "the generated cases contain no negative case. Add a case that "
                "tests an expected rejection or error path."
            )
        if self.config.require_boundary and categories["boundary"] == 0:
            raise GenerationError(
                "the generated cases contain no boundary case. Add a case that "
                "tests empty, missing, minimum, maximum or otherwise edge input."
            )
        return cases

    def _merge_data(
        self, story: Story, entries: Sequence[GeneratedDataEntry]
    ) -> dict[str, Any]:
        """Merge the story's test data with the model's case-specific values."""
        return self._merge_test_data(story.test_data, entries)

    def _merge_test_data(
        self,
        base: Mapping[str, Any],
        entries: Sequence[GeneratedDataEntry],
    ) -> dict[str, Any]:
        """Merge base test data with the model's case-specific values.

        A placeholder in the base data wins over a model value that contains
        no placeholder: the model is not allowed to replace
        ``{{TEST_PASSWORD}}`` with an invented credential. Non-secret base
        values remain defaults that a case may override.
        """
        data: dict[str, Any] = dict(base)
        for entry in entries:
            key = entry.key.strip()
            if not key:
                continue
            value = entry.value
            base_value = base.get(key)
            if (
                isinstance(base_value, str)
                and "{{" in base_value
                and isinstance(value, str)
                and "{{" not in value
            ):
                continue
            data[key] = self.redactor.redact(value) if isinstance(value, str) else value
        return self.redactor.redact_data(data)


def _clean_covers(values: Sequence[str]) -> list[str]:
    """Strip, drop blanks and de-duplicate criterion ids while preserving order."""
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        candidate = str(value).strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            result.append(candidate)
    return result


def _clean_rule_ids(values: Sequence[str]) -> list[str]:
    """Strip, drop blanks and de-duplicate rule ids while preserving order."""
    return _clean_covers(values)


def _coerce_generated(raw: Any) -> GeneratedCases:
    """Accept the common shapes a structured-output runnable may return."""
    if raw is None:
        raise GenerationError(
            "the model returned no structured output (it may have been blocked by "
            "a safety filter or hit the output token limit)."
        )
    if isinstance(raw, GeneratedCases):
        return raw
    if isinstance(raw, Mapping):
        try:
            return GeneratedCases.model_validate(raw)
        except (ValidationError, TypeError) as error:
            detail = (
                format_validation_error(error)
                if isinstance(error, ValidationError)
                else str(error)
            )
            raise GenerationError(
                "the model's structured output did not match the expected schema:\n"
                f"{detail}"
            ) from error
    try:
        return GeneratedCases.model_validate(raw)
    except (ValidationError, TypeError) as error:
        raise GenerationError(
            "the model returned an unexpected object instead of the case schema "
            f"({type(raw).__name__})."
        ) from error


def _coerce_context_generated(raw: Any) -> GeneratedContextCases:
    """Accept the common shapes a structured-output runnable may return."""
    if raw is None:
        raise GenerationError(
            "the model returned no structured output (it may have been blocked by "
            "a safety filter or hit the output token limit)."
        )
    if isinstance(raw, GeneratedContextCases):
        return raw
    if isinstance(raw, Mapping):
        try:
            return GeneratedContextCases.model_validate(raw)
        except (ValidationError, TypeError) as error:
            detail = (
                format_validation_error(error)
                if isinstance(error, ValidationError)
                else str(error)
            )
            raise GenerationError(
                "the model's structured output did not match the expected schema:\n"
                f"{detail}"
            ) from error
    try:
        return GeneratedContextCases.model_validate(raw)
    except (ValidationError, TypeError) as error:
        raise GenerationError(
            "the model returned an unexpected object instead of the case schema "
            f"({type(raw).__name__})."
        ) from error


def _provider_error_message(error: BaseException) -> str:
    """Turn a provider exception into an actionable, secret-free sentence."""
    detail = " ".join(str(error).split())
    if len(detail) > 500:
        detail = detail[:497] + "..."
    lowered = detail.lower()
    hint = ""
    if any(marker in lowered for marker in ("api key", "unauthenticated", "401", "403")):
        hint = (
            " Check GOOGLE_API_KEY and that the key has access to the Gemini API."
        )
    elif any(marker in lowered for marker in ("not found", "404")):
        hint = " Check GEMINI_MODEL; the model must exist and support structured output."
    elif any(
        marker in lowered for marker in ("quota", "rate limit", "429", "resource_exhausted")
    ):
        hint = " Gemini quota or rate limit reached; wait and retry or check project quota."
    elif any(marker in lowered for marker in ("safety", "blocked", "recitation")):
        hint = " The prompt or response was blocked by Gemini safety filters."
    elif any(marker in lowered for marker in ("timeout", "deadline", "unavailable", "503")):
        hint = " Gemini was unavailable or timed out; retry the command."
    return f"Gemini API call failed: {detail or type(error).__name__}.{hint}"


def generate_test_cases(
    story: Story,
    *,
    settings: Settings | None = None,
    model: StructuredCaseModel | None = None,
    config: GeneratorConfig | None = None,
    redactor: SecretRedactor | None = None,
) -> list[TestCase]:
    """Convenience wrapper around :class:`TestCaseGenerator`."""
    return TestCaseGenerator(
        model=model,
        settings=settings,
        config=config,
        redactor=redactor,
    ).generate(story)
