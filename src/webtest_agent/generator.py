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
from webtest_agent.config import ConfigError, Settings
from webtest_agent.models import Expectation, Story, TestCase, format_validation_error
from webtest_agent.safety.redact import SecretRedactor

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
) -> str:
    """Render the story brief sent to Gemini.

    The prompt contains placeholders, never real credentials. The test-data
    section is redacted as a second line of defence in case a spec contains a
    literal secret instead of a placeholder.
    """
    cfg = config or GeneratorConfig()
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

    def _merge_data(
        self, story: Story, entries: Sequence[GeneratedDataEntry]
    ) -> dict[str, Any]:
        """Merge the story's test data with the model's case-specific values.

        A placeholder in the story data wins over a model value that contains
        no placeholder: the model is not allowed to replace
        ``{{TEST_PASSWORD}}`` with an invented credential. Non-secret story
        values remain defaults that a case may override.
        """
        data: dict[str, Any] = dict(story.test_data)
        for entry in entries:
            key = entry.key.strip()
            if not key:
                continue
            value = entry.value
            story_value = story.test_data.get(key)
            if (
                isinstance(story_value, str)
                and "{{" in story_value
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
