"""Unit tests for story -> test case generation (M7)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from webtest_agent.generator import (
    GeneratedCase,
    GeneratedCases,
    GeneratedDataEntry,
    GenerationError,
    GeneratorConfig,
    build_generation_prompt,
    make_case_id,
    slugify,
)
from webtest_agent.generator import (
    TestCaseGenerator as Generator,
)
from webtest_agent.models import Story
from webtest_agent.safety.redact import SecretRedactor


def make_story(**overrides: object) -> Story:
    values: dict[str, object] = {
        "id": "login-smoke",
        "title": "Registered user can log in",
        "base_url": "http://localhost:5173",
        "user_story": "As a registered user I want to log in so I can reach my dashboard.",
        "acceptance_criteria": [
            {"id": "ac-1", "criterion": "Valid credentials navigate to the dashboard."},
            {"id": "ac-2", "criterion": "The dashboard shows the signed-in email."},
            {
                "id": "ac-3",
                "criterion": "An invalid password shows an error and stays on the login page.",
            },
        ],
        "test_data": {
            "username": "{{TEST_USERNAME}}",
            "password": "{{TEST_PASSWORD}}",
            "invalid_password": "{{TEST_PASSWORD}}_wrong",
        },
        "tags": ["smoke", "auth"],
    }
    values.update(overrides)
    return Story.model_validate(values)


def generated_case(**overrides: Any) -> GeneratedCase:
    values: dict[str, Any] = {
        "title": "Valid login",
        "goal": "Log in with valid credentials.",
        "category": "positive",
        "covers": ["ac-1"],
        "preconditions": [],
        "expected": ["The dashboard is shown."],
        "data": [],
        "tags": ["login"],
    }
    values.update(overrides)
    return GeneratedCase(**values)


def valid_cases() -> GeneratedCases:
    return GeneratedCases(
        cases=[
            generated_case(
                title="Valid login",
                covers=["ac-1", "ac-2"],
                data=[GeneratedDataEntry(key="username", value="{{TEST_USERNAME}}")],
            ),
            generated_case(
                title="Invalid password",
                goal="Reject an invalid password.",
                category="negative",
                covers=["ac-3"],
                expected=["An error message is shown.", "The login page stays open."],
                data=[
                    GeneratedDataEntry(key="password", value="{{TEST_PASSWORD}}_wrong")
                ],
            ),
            generated_case(
                title="Empty password",
                goal="Reject an empty password.",
                category="boundary",
                covers=["ac-1"],
                expected=["The password field is empty and the dashboard is not shown."],
            ),
        ]
    )


class FakeStructuredModel:
    """Scripted stand-in for a structured-output runnable."""

    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[Any] = []

    def invoke(self, input: Any, **kwargs: Any) -> Any:
        self.calls.append(input)
        if not self.responses:
            raise AssertionError("the generator called the model more often than expected")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_generator(
    model: FakeStructuredModel,
    *,
    config: GeneratorConfig | None = None,
    redactor: SecretRedactor | None = None,
) -> Generator:
    return Generator(model=model, config=config, redactor=redactor)


def test_generates_valid_cases_with_ids_tags_and_merged_data() -> None:
    story = make_story()
    model = FakeStructuredModel(valid_cases())

    cases = make_generator(model).generate(story)

    assert [case.id for case in cases] == [
        "tc-01-valid-login",
        "tc-02-invalid-password",
        "tc-03-empty-password",
    ]
    assert cases[0].tags == ["smoke", "auth", "positive", "login"]
    assert cases[1].tags == ["smoke", "auth", "negative", "login"]
    assert cases[2].tags == ["smoke", "auth", "boundary", "login"]
    assert cases[0].data["username"] == "{{TEST_USERNAME}}"
    assert cases[0].data["password"] == "{{TEST_PASSWORD}}"
    assert cases[1].data["password"] == "{{TEST_PASSWORD}}_wrong"
    assert cases[0].preconditions == []


def test_placeholder_in_story_data_wins_over_an_invented_value() -> None:
    story = make_story()
    generated = valid_cases()
    generated.cases[0].data = [
        GeneratedDataEntry(key="password", value="hunter2"),
        GeneratedDataEntry(key="username", value="{{TEST_USERNAME}}"),
    ]
    model = FakeStructuredModel(generated)

    cases = make_generator(model).generate(story)

    assert cases[0].data["password"] == "{{TEST_PASSWORD}}"
    assert cases[0].data["username"] == "{{TEST_USERNAME}}"


def test_real_secret_in_generated_data_is_redacted() -> None:
    story = make_story()
    generated = valid_cases()
    generated.cases[0].data = [
        GeneratedDataEntry(key="notes", value="s3cret-value"),
    ]
    redactor = SecretRedactor({"{{TEST_PASSWORD}}": "s3cret-value"})
    model = FakeStructuredModel(generated)

    cases = make_generator(model, redactor=redactor).generate(story)

    assert cases[0].data["notes"] == "{{TEST_PASSWORD}}"
    assert "s3cret-value" not in json.dumps([case.model_dump() for case in cases])


def test_real_secret_in_generated_text_is_redacted() -> None:
    story = make_story()
    api_key = "AIza" + "b" * 35
    generated = valid_cases()
    generated.cases[0].title = f"Show key {api_key}"
    generated.cases[0].goal = f"Verify {api_key} is not displayed."
    generated.cases[0].expected = [f"The page does not show {api_key}."]
    generated.cases[0].tags = [api_key]
    model = FakeStructuredModel(generated)

    cases = make_generator(model).generate(story)

    dumped = cases[0].model_dump_json()
    assert api_key not in dumped
    assert "{{GOOGLE_API_KEY}}" in cases[0].title
    assert "{{GOOGLE_API_KEY}}" in cases[0].expected[0]
    assert "{{GOOGLE_API_KEY}}" in cases[0].tags


def test_prompt_contains_criteria_placeholders_and_quality_rules() -> None:
    story = make_story()
    prompt = build_generation_prompt(
        story, config=GeneratorConfig(max_cases=4, target_cases=3)
    )

    assert "ac-1" in prompt
    assert "ac-3" in prompt
    assert "{{TEST_USERNAME}}" in prompt
    assert "{{TEST_PASSWORD}}" in prompt
    assert "between 1 and 4" in prompt
    assert "negative" in prompt
    assert "boundary" in prompt
    assert "http://localhost:5173" in prompt


def test_prompt_contains_new_spec_fields() -> None:
    story = make_story(
        start_path="/login",
        preconditions=["Test user exists."],
        acceptance_criteria=[
            {
                "id": "ac-1",
                "criterion": "Valid credentials navigate to the dashboard.",
                "expect": {"url_path": "/dashboard", "text_visible": "Welcome"},
            }
        ],
        hints={"known_routes": {"login": "/login"}, "out_of_scope": ["sign-up"]},
        limits={"max_steps": 12},
    )

    prompt = build_generation_prompt(story)

    assert "START PAGE: /login" in prompt
    assert "PRECONDITIONS (assume these are true):" in prompt
    assert "- Test user exists." in prompt
    assert "expect: url_path=/dashboard, text_visible='Welcome'" in prompt
    assert "- Known routes: login -> /login" in prompt
    assert "- Out of scope: sign-up" in prompt


def test_prompt_redacts_a_literal_secret_in_the_spec() -> None:
    story = make_story(test_data={"password": "literal-secret"})
    redactor = SecretRedactor({"{{TEST_PASSWORD}}": "literal-secret"})

    prompt = build_generation_prompt(story, redactor=redactor)

    assert "literal-secret" not in prompt


def test_yaml_prompt_includes_matched_builtin_skills() -> None:
    prompt = build_generation_prompt(make_story())

    assert (
        "BUILT-IN TESTING SKILLS (general guidance; lower authority than the "
        "story and acceptance criteria):"
    ) in prompt
    assert "## authentication-and-state" in prompt
    assert "Never ask the model to invent credentials." in prompt
    assert "description: Load when a test involves sign-in" not in prompt
    assert "ACCEPTANCE CRITERIA (every id must be covered):" in prompt
    assert "ac-1" in prompt
    assert "ac-3" in prompt
    assert "{{TEST_USERNAME}}" in prompt
    assert "{{TEST_PASSWORD}}" in prompt


def test_unknown_criterion_id_is_rejected() -> None:
    story = make_story()
    generated = valid_cases()
    generated.cases[0].covers = ["ac-1", "ac-99"]
    model = FakeStructuredModel(generated)

    with pytest.raises(GenerationError, match="unknown acceptance criterion"):
        make_generator(model, config=GeneratorConfig(max_attempts=1)).generate(story)


def test_missing_coverage_triggers_a_repair_retry() -> None:
    story = make_story()
    incomplete = GeneratedCases(
        cases=[
            generated_case(covers=["ac-1"]),
            generated_case(
                title="Empty password",
                category="boundary",
                covers=["ac-1"],
                expected=["The dashboard is not shown."],
            ),
            generated_case(
                title="Invalid password",
                category="negative",
                covers=["ac-1"],
                expected=["An error is shown."],
            ),
        ]
    )
    model = FakeStructuredModel(incomplete, valid_cases())

    cases = make_generator(model).generate(story)

    assert len(cases) == 3
    assert len(model.calls) == 2
    repair_prompt = model.calls[1][1].content
    assert "REPAIR REQUIRED" in repair_prompt
    assert "ac-2" in repair_prompt
    assert "ac-3" in repair_prompt


def test_unusable_output_after_all_attempts_is_reported() -> None:
    story = make_story()
    model = FakeStructuredModel(None, None)

    with pytest.raises(GenerationError, match=r"after 2 attempt\(s\)"):
        make_generator(model, config=GeneratorConfig(max_attempts=2)).generate(story)


def test_missing_negative_case_is_rejected() -> None:
    story = make_story()
    generated = GeneratedCases(
        cases=[
            generated_case(covers=["ac-1", "ac-2", "ac-3"]),
            generated_case(
                title="Empty password",
                category="boundary",
                covers=["ac-1"],
                expected=["The dashboard is not shown."],
            ),
        ]
    )
    model = FakeStructuredModel(generated, valid_cases())

    cases = make_generator(model).generate(story)

    assert len(cases) == 3
    assert "no negative case" in model.calls[1][1].content


def test_missing_boundary_case_is_rejected() -> None:
    story = make_story()
    generated = GeneratedCases(
        cases=[
            generated_case(covers=["ac-1", "ac-2"]),
            generated_case(
                title="Invalid password",
                category="negative",
                covers=["ac-3"],
                expected=["An error is shown."],
            ),
        ]
    )
    model = FakeStructuredModel(generated, valid_cases())

    cases = make_generator(model).generate(story)

    assert len(cases) == 3
    assert "no boundary case" in model.calls[1][1].content


def test_negative_and_boundary_requirements_can_be_disabled() -> None:
    story = make_story()
    generated = GeneratedCases(
        cases=[generated_case(covers=["ac-1", "ac-2", "ac-3"])]
    )
    model = FakeStructuredModel(generated)
    config = GeneratorConfig(require_negative=False, require_boundary=False)

    cases = make_generator(model, config=config).generate(story)

    assert len(cases) == 1


def test_cases_are_capped_at_max_cases() -> None:
    story = make_story()
    generated = valid_cases()
    generated.cases.append(generated_case(title="Extra case", covers=["ac-1"]))
    model = FakeStructuredModel(generated)
    config = GeneratorConfig(
        max_cases=2,
        target_cases=2,
        require_negative=False,
        require_boundary=False,
    )

    cases = make_generator(model, config=config).generate(story)

    assert len(cases) == 2


def test_empty_generated_list_is_rejected() -> None:
    story = make_story()
    model = FakeStructuredModel(GeneratedCases(cases=[]))

    with pytest.raises(GenerationError, match="no cases"):
        make_generator(model, config=GeneratorConfig(max_attempts=1)).generate(story)


def test_invalid_case_shape_is_reported_with_the_case_number() -> None:
    story = make_story()
    generated = GeneratedCases(
        cases=[generated_case(title="Broken", expected=[])]
    )
    model = FakeStructuredModel(generated)

    with pytest.raises(GenerationError, match=r"case 1 .* is invalid"):
        make_generator(model, config=GeneratorConfig(max_attempts=1)).generate(story)


def test_mapping_output_is_accepted() -> None:
    story = make_story()
    model = FakeStructuredModel(valid_cases().model_dump())

    cases = make_generator(model).generate(story)

    assert len(cases) == 3


def test_provider_error_is_wrapped_with_an_actionable_hint() -> None:
    story = make_story()
    model = FakeStructuredModel(RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded"))

    with pytest.raises(GenerationError) as excinfo:
        make_generator(model).generate(story)

    assert excinfo.value.provider_error is True
    assert "Gemini API call failed" in str(excinfo.value)
    assert "quota" in str(excinfo.value)


def test_provider_error_never_echoes_an_api_key() -> None:
    story = make_story()
    api_key = "AIza" + "a" * 35
    model = FakeStructuredModel(RuntimeError(f"401 invalid key {api_key}"))
    redactor = SecretRedactor()

    with pytest.raises(GenerationError) as excinfo:
        make_generator(model, redactor=redactor).generate(story)

    assert api_key not in str(excinfo.value)
    assert "{{GOOGLE_API_KEY}}" in str(excinfo.value)


def test_generator_requires_a_model_or_settings() -> None:
    with pytest.raises(GenerationError, match="needs a model or settings"):
        Generator()


def test_generator_config_rejects_target_above_max() -> None:
    with pytest.raises(ValueError, match="target_cases"):
        GeneratorConfig(max_cases=2, target_cases=3)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Valid login", "valid-login"),
        ("  Login with an invalid password!  ", "login-with-an-invalid-password"),
        ("!!!", ""),
    ],
)
def test_slugify(title: str, expected: str) -> None:
    assert slugify(title) == expected


def test_make_case_id_is_unique_and_readable() -> None:
    assert make_case_id(1, "Valid login") == "tc-01-valid-login"
    assert make_case_id(2, "Valid login") == "tc-02-valid-login"
    assert make_case_id(3, "!!!") == "tc-03"
