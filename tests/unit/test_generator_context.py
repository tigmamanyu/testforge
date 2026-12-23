"""Unit tests for context-mode test case generation (phase 2, module 1)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from webtest_agent import clarify as clarify_module
from webtest_agent import generator as generator_module
from webtest_agent.clarify import Answer
from webtest_agent.context import AppContext, load_app_context, parse_features
from webtest_agent.context_story import ContextStory, make_context_story
from webtest_agent.generator import (
    CONTEXT_GENERATION_SYSTEM_PROMPT,
    GeneratedContextCase,
    GeneratedContextCases,
    GeneratedDataEntry,
    GenerationError,
    GeneratorConfig,
    build_context_generation_prompt,
)
from webtest_agent.generator import (
    TestCaseGenerator as Generator,
)
from webtest_agent.safety.redact import SecretRedactor
from webtest_agent.selection import ContextSelection, MemoryNote
from webtest_agent.skill_set import Skill, SkillSet

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_CONTEXT = REPO_ROOT / "tests" / "fixtures" / "app-context"

STORY_TEXT = (
    "A vendor should not be able to create a product without filling "
    "required fields."
)
CONFIG = GeneratorConfig(max_cases=5, target_cases=3, max_attempts=2)


@pytest.fixture()
def app_context() -> AppContext:
    return load_app_context(
        FIXTURE_CONTEXT, env={"BASE_URL": "http://localhost:5173"}
    )


@pytest.fixture()
def story(app_context: AppContext) -> ContextStory:
    return make_context_story(app_context, STORY_TEXT)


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


def generated_case(**overrides: Any) -> GeneratedContextCase:
    values: dict[str, Any] = {
        "title": "Vendor adds a product",
        "goal": "Add a product as a signed-in vendor.",
        "category": "positive",
        "rule_ids": ["VENDOR-ADD-1", "VENDOR-ADD-4"],
        "preconditions": ["The vendor is signed in."],
        "expected": ["The vendor lands on /vendor/dashboard."],
        "data": [],
        "tags": ["products"],
    }
    values.update(overrides)
    return GeneratedContextCase(**values)


def valid_cases() -> GeneratedContextCases:
    return GeneratedContextCases(
        cases=[
            generated_case(
                title="Vendor adds a product",
                rule_ids=["VENDOR-ADD-1", "VENDOR-ADD-4"],
                data=[
                    GeneratedDataEntry(key="vendor_username", value="{{VENDOR_USERNAME}}"),
                    GeneratedDataEntry(key="product_name", value="Test product alpha"),
                ],
            ),
            generated_case(
                title="Vendor cannot open the admin dashboard",
                goal="Reject a vendor trying to open the admin dashboard.",
                category="negative",
                rule_ids=["ADMIN-VENDOR-3"],
                expected=["The vendor is denied and stays out of /admin/dashboard."],
            ),
            generated_case(
                title="Empty product name",
                goal="Reject a product with an empty required field.",
                category="boundary",
                rule_ids=["VENDOR-ADD-7"],
                expected=["A browser validation message is shown."],
            ),
        ]
    )


def make_generator(
    model: FakeStructuredModel,
    *,
    config: GeneratorConfig | None = None,
    redactor: SecretRedactor | None = None,
) -> Generator:
    return Generator(model=model, config=config or CONFIG, redactor=redactor)


# 1. Prompt contents
def test_prompt_contains_documents_story_data_and_answers(
    app_context: AppContext, story: ContextStory
) -> None:
    answers = (
        Answer(question="Which account adds the product?", answer="the vendor account"),
    )

    prompt = build_context_generation_prompt(
        app_context, story, config=CONFIG, answers=answers
    )

    assert "APP CONTEXT (app.md):" in prompt
    assert "Acme Store" in prompt
    assert "FEATURES (features.md):" in prompt
    for feature in app_context.features:
        assert f"## {feature.title}" in prompt
        for rule in feature.rules:
            assert rule.id in prompt
    assert "KNOWN BUGS (known-bugs.md):" in prompt
    assert "Do not test the real checkout payment step" in prompt
    assert f"USER STORY ({story.id}):" in prompt
    assert STORY_TEXT in prompt
    assert "TESTER ANSWERS (clarifications):" in prompt
    assert "Which account adds the product?" in prompt
    assert "A: the vendor account" in prompt
    assert "TEST DATA AVAILABLE" in prompt
    assert "{{VENDOR_USERNAME}}" in prompt
    assert "{{ADMIN_PASSWORD}}" in prompt
    assert "Generate between 1 and 5" in prompt
    assert "Aim for about 3" in prompt
    assert "ACCEPTANCE CRITERIA (every id must be covered)" not in prompt


def test_prompt_selects_matching_features_skills_and_keeps_story_data(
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
    answers = (
        Answer(question="Which account adds the product?", answer="the vendor account"),
    )

    prompt = build_context_generation_prompt(
        focused, story, config=CONFIG, answers=answers
    )

    assert "APP CONTEXT (app.md):" in prompt
    assert "KNOWN BUGS (known-bugs.md):" in prompt
    assert "FEATURES (features.md):" in prompt
    assert "## Vendor adds a product" in prompt
    assert "## Admin reviews vendors" in prompt
    assert "VENDOR-ADD-1" in prompt
    assert "ADMIN-VENDOR-3" in prompt
    assert "Checkout summary" not in prompt
    assert "CHECKOUT-1" not in prompt
    assert (
        "SKILLS (built-in guidance; lower authority than APP CONTEXT, "
        "FEATURES, KNOWN BUGS and USER STORY):"
    ) in prompt
    assert "## browser-interactions" in prompt
    assert "Forms and validation" in prompt
    assert f"USER STORY ({story.id}):" in prompt
    assert STORY_TEXT in prompt
    assert "TESTER ANSWERS (clarifications):" in prompt
    assert "A: the vendor account" in prompt
    assert "TEST DATA AVAILABLE" in prompt
    assert "{{VENDOR_USERNAME}}" in prompt
    assert "Generate between 1 and 5" in prompt


def test_explicit_selection_is_honored_and_forwarded(
    monkeypatch: pytest.MonkeyPatch, app_context: AppContext, story: ContextStory
) -> None:
    note = MemoryNote(
        feature="VENDOR-ADD-7",
        text="Confirmed boundary: empty product name blocks submission.",
    )
    selection = ContextSelection(
        features=(app_context.features[0],),
        skills=(),
        memory=(note,),
        skill_set_version="test+explicit",
    )

    def fail_if_reselected(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a supplied selection must not be re-resolved")

    monkeypatch.setattr(generator_module, "select_for_story", fail_if_reselected)

    prompt = build_context_generation_prompt(
        app_context, story, selection=selection
    )
    assert "## Vendor adds a product" in prompt
    assert "## Admin reviews vendors" not in prompt
    assert "- VENDOR-ADD-7: Confirmed boundary:" in prompt

    model = FakeStructuredModel(valid_cases())
    cases = make_generator(model).generate_from_context(story, selection=selection)

    assert len(cases) == 3
    assert len(model.calls) == 1
    sent_prompt = model.calls[0][1].content
    assert "## Admin reviews vendors" not in sent_prompt
    assert (
        "Confirmed boundary: empty product name blocks submission." in sent_prompt
    )


def test_generate_from_context_forwards_an_injected_skill_set(
    monkeypatch: pytest.MonkeyPatch, app_context: AppContext, story: ContextStory
) -> None:
    custom = SkillSet(
        skills=(
            Skill(
                name="vendor-workflow-skill",
                description="Load for vendor workflows.",
                body="# Vendor Workflow Guidance\n\nCheck vendor forms carefully.",
            ),
        ),
        version="test+skills",
    )

    def fail_if_default_loaded() -> SkillSet:
        raise AssertionError("the injected skill set must be used")

    monkeypatch.setattr(generator_module, "get_skill_set", fail_if_default_loaded)
    model = FakeStructuredModel(valid_cases())

    cases = make_generator(model).generate_from_context(story, skill_set=custom)

    assert len(cases) == 3
    assert len(model.calls) == 1
    prompt = model.calls[0][1].content
    assert "## vendor-workflow-skill" in prompt
    assert "Check vendor forms carefully." in prompt


def test_prompt_notes_when_no_feature_matches(app_context: AppContext) -> None:
    story = make_context_story(app_context, "Zebra quasar nebula.")

    prompt = build_context_generation_prompt(app_context, story)

    assert "FEATURES (features.md):" in prompt
    assert "(no features.md section matched this story)" in prompt
    assert "## Vendor adds a product" not in prompt
    assert "VENDOR-ADD-1" not in prompt
    assert "ADMIN-VENDOR-3" not in prompt
    assert "SKILLS (" not in prompt
    assert "MEMORY (" not in prompt


# 2. Redaction
def test_literal_secret_is_redacted_from_the_prompt(app_context: AppContext) -> None:
    redactor = SecretRedactor({"{{VENDOR_PASSWORD}}": "literal-secret"})
    context_with_secret = replace(
        app_context,
        app_md=app_context.app_md + "\nThe vendor password is literal-secret.\n",
    )
    story = make_context_story(
        context_with_secret, "A vendor signs in with literal-secret."
    )

    prompt = build_context_generation_prompt(
        context_with_secret, story, redactor=redactor
    )

    assert "literal-secret" not in prompt
    assert "{{VENDOR_PASSWORD}}" in prompt


# 3. Only the injected model is used
def test_generation_uses_only_the_injected_model(
    monkeypatch: pytest.MonkeyPatch, story: ContextStory
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the generator must not build a model in this test")

    monkeypatch.setattr(generator_module, "build_generation_model", fail)
    monkeypatch.setattr(clarify_module, "build_question_model", fail)
    model = FakeStructuredModel(valid_cases())

    cases = make_generator(model).generate_from_context(story, answers=())

    assert len(cases) == 3
    assert len(model.calls) == 1


# 4. Cases, rule_ids, ids, data and redaction
def test_generate_from_context_preserves_rule_ids_ids_data_and_redaction(
    story: ContextStory,
) -> None:
    api_key = "AIza" + "c" * 35
    generated = valid_cases()
    generated.cases[0].goal = f"Add a product without showing {api_key}."
    generated.cases[0].expected = [f"The page does not show {api_key}."]
    generated.cases[0].tags = ["products", api_key]
    generated.cases[0].data = [
        GeneratedDataEntry(key="vendor_password", value="hunter2"),
        GeneratedDataEntry(key="product_name", value="Test product alpha"),
    ]
    model = FakeStructuredModel(generated)

    cases = make_generator(model).generate_from_context(story)

    assert [case.id for case in cases] == [
        "tc-01-vendor-adds-a-product",
        "tc-02-vendor-cannot-open-the-admin-dashboard",
        "tc-03-empty-product-name",
    ]
    assert cases[0].rule_ids == ["VENDOR-ADD-1", "VENDOR-ADD-4"]
    assert cases[1].rule_ids == ["ADMIN-VENDOR-3"]
    assert cases[2].rule_ids == ["VENDOR-ADD-7"]
    assert cases[0].data["vendor_username"] == "{{VENDOR_USERNAME}}"
    assert cases[0].data["vendor_password"] == "{{VENDOR_PASSWORD}}"
    assert cases[0].data["product_name"] == "Test product alpha"
    assert cases[0].data["admin_username"] == "{{ADMIN_USERNAME}}"
    assert cases[0].tags == ["positive", "products", "{{GOOGLE_API_KEY}}"]
    assert api_key not in json.dumps([case.model_dump() for case in cases])
    assert "{{GOOGLE_API_KEY}}" in cases[0].goal
    assert "{{GOOGLE_API_KEY}}" in cases[0].expected[0]


# 5. Unknown rule IDs and repair retry
def test_unknown_rule_id_is_rejected_with_the_valid_ids(story: ContextStory) -> None:
    generated = valid_cases()
    generated.cases[0].rule_ids = ["VENDOR-ADD-1", "VENDOR-ADD-99"]
    model = FakeStructuredModel(generated)

    with pytest.raises(GenerationError) as excinfo:
        make_generator(
            model, config=GeneratorConfig(max_attempts=1)
        ).generate_from_context(story)

    message = str(excinfo.value)
    assert "case 1" in message
    assert "VENDOR-ADD-99" in message
    assert "VENDOR-ADD-1" in message
    assert "ADMIN-VENDOR-3" in message


def test_unknown_rule_id_triggers_a_repair_retry(story: ContextStory) -> None:
    bad = valid_cases()
    bad.cases[0].rule_ids = ["VENDOR-ADD-99"]
    model = FakeStructuredModel(bad, valid_cases())

    cases = make_generator(model).generate_from_context(story)

    assert len(cases) == 3
    assert len(model.calls) == 2
    assert model.calls[0][0].content == CONTEXT_GENERATION_SYSTEM_PROMPT
    repair_prompt = model.calls[1][1].content
    assert "REPAIR REQUIRED" in repair_prompt
    assert "VENDOR-ADD-99" in repair_prompt


# 6. Empty rule_ids
def test_story_derived_case_with_no_rule_ids_is_accepted(
    story: ContextStory,
) -> None:
    generated = valid_cases()
    generated.cases[0].rule_ids = []
    model = FakeStructuredModel(generated)

    cases = make_generator(model).generate_from_context(story)

    assert cases[0].rule_ids == []
    assert cases[1].rule_ids == ["ADMIN-VENDOR-3"]


# 7. Negative and boundary gates
def test_missing_negative_case_is_rejected(story: ContextStory) -> None:
    generated = GeneratedContextCases(
        cases=[
            generated_case(rule_ids=["VENDOR-ADD-1"]),
            generated_case(
                title="Empty product name",
                category="boundary",
                rule_ids=["VENDOR-ADD-7"],
                expected=["A validation message is shown."],
            ),
        ]
    )
    model = FakeStructuredModel(generated)

    with pytest.raises(GenerationError, match="no negative case"):
        make_generator(
            model, config=GeneratorConfig(max_attempts=1)
        ).generate_from_context(story)


def test_missing_boundary_case_is_rejected(story: ContextStory) -> None:
    generated = GeneratedContextCases(
        cases=[
            generated_case(rule_ids=["VENDOR-ADD-1"]),
            generated_case(
                title="Vendor cannot open the admin dashboard",
                category="negative",
                rule_ids=["ADMIN-VENDOR-3"],
                expected=["The vendor is denied."],
            ),
        ]
    )
    model = FakeStructuredModel(generated)

    with pytest.raises(GenerationError, match="no boundary case"):
        make_generator(
            model, config=GeneratorConfig(max_attempts=1)
        ).generate_from_context(story)


def test_negative_and_boundary_requirements_can_be_disabled(
    story: ContextStory,
) -> None:
    generated = GeneratedContextCases(cases=[generated_case()])
    model = FakeStructuredModel(generated)
    config = GeneratorConfig(require_negative=False, require_boundary=False)

    cases = make_generator(model, config=config).generate_from_context(story)

    assert len(cases) == 1


# 8. Caps and empty output
def test_cases_are_capped_at_max_cases(story: ContextStory) -> None:
    generated = valid_cases()
    generated.cases.append(generated_case(title="Extra case"))
    model = FakeStructuredModel(generated)
    config = GeneratorConfig(
        max_cases=2,
        target_cases=2,
        require_negative=False,
        require_boundary=False,
    )

    cases = make_generator(model, config=config).generate_from_context(story)

    assert len(cases) == 2


def test_empty_generated_list_is_rejected(story: ContextStory) -> None:
    model = FakeStructuredModel(GeneratedContextCases(cases=[]))

    with pytest.raises(GenerationError, match="no cases"):
        make_generator(
            model, config=GeneratorConfig(max_attempts=1)
        ).generate_from_context(story)


# 9. Mapping and invalid shapes
def test_mapping_output_is_accepted(story: ContextStory) -> None:
    model = FakeStructuredModel(valid_cases().model_dump())

    cases = make_generator(model).generate_from_context(story)

    assert len(cases) == 3


def test_invalid_output_shape_is_rejected(story: ContextStory) -> None:
    model = FakeStructuredModel({"cases": [{"title": "Broken"}]})

    with pytest.raises(GenerationError, match="did not match the expected schema"):
        make_generator(
            model, config=GeneratorConfig(max_attempts=1)
        ).generate_from_context(story)


def test_unexpected_object_output_is_rejected(story: ContextStory) -> None:
    model = FakeStructuredModel(object())

    with pytest.raises(GenerationError, match="unexpected object"):
        make_generator(
            model, config=GeneratorConfig(max_attempts=1)
        ).generate_from_context(story)


# 10. Provider errors
def test_provider_error_is_wrapped_and_never_echoes_a_key(
    story: ContextStory,
) -> None:
    api_key = "AIza" + "d" * 35
    model = FakeStructuredModel(RuntimeError(f"401 invalid key {api_key}"))

    with pytest.raises(GenerationError) as excinfo:
        make_generator(model, redactor=SecretRedactor()).generate_from_context(story)

    assert excinfo.value.provider_error is True
    assert api_key not in str(excinfo.value)
    assert "{{GOOGLE_API_KEY}}" in str(excinfo.value)
    assert "Gemini API call failed" in str(excinfo.value)


def test_provider_error_reports_a_quota_hint(story: ContextStory) -> None:
    model = FakeStructuredModel(RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded"))

    with pytest.raises(GenerationError) as excinfo:
        make_generator(model).generate_from_context(story)

    assert excinfo.value.provider_error is True
    assert "quota" in str(excinfo.value)
