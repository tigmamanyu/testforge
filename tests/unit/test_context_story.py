"""Unit tests for context stories and their bridge to ``models.Story``."""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

import pytest

from webtest_agent import context_story
from webtest_agent.context import AppContext, ContextError, load_app_context
from webtest_agent.context_story import (
    FALLBACK_CRITERION_ID,
    MAX_TITLE_CHARS,
    STORY_ID_MAX_CHARS,
    ContextStory,
    make_context_story,
    make_story_id,
    to_story,
)
from webtest_agent.models import Story, TestCase

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_CONTEXT = REPO_ROOT / "tests" / "fixtures" / "app-context"

STORY_TEXT = (
    "A vendor should not be able to create a product without filling "
    "required fields."
)
IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")


@pytest.fixture()
def app_context() -> AppContext:
    return load_app_context(FIXTURE_CONTEXT, env={})


def make_story(context: AppContext) -> ContextStory:
    return make_context_story(context, STORY_TEXT)


def make_case(case_id: str, *rule_ids: str) -> TestCase:
    return TestCase(
        id=case_id,
        title=f"Case {case_id}",
        goal="Exercise the vendor dashboard.",
        expected=["The vendor sees the expected page."],
        rule_ids=list(rule_ids),
    )


# 1. make_story_id
def test_make_story_id_is_deterministic_and_identifier_safe() -> None:
    assert make_story_id("A vendor adds a product") == "story-a-vendor-adds-a-product"
    assert make_story_id("A vendor adds a product") == make_story_id(
        "  a   VENDOR adds a product!  "
    )
    assert make_story_id("A vendor can't add a product") == (
        "story-a-vendor-can-t-add-a-product"
    )
    assert make_story_id("Vendor / product: add") == "story-vendor-product-add"
    assert IDENTIFIER.match(make_story_id("Vendor / product: add"))


def test_make_story_id_falls_back_when_text_has_no_words() -> None:
    assert make_story_id("") == "story-1"
    assert make_story_id("   !!! --- ???  ") == "story-1"


def test_make_story_id_caps_the_length() -> None:
    story_id = make_story_id("word " * 60)
    assert len(story_id) <= STORY_ID_MAX_CHARS
    assert story_id.startswith("story-")
    assert not story_id.endswith("-")
    assert IDENTIFIER.match(story_id)

    tiny = make_story_id("A vendor adds a product", limit=12)
    assert tiny == "story-a-vend"
    assert IDENTIFIER.match(tiny)


# 2. make_context_story
def test_make_context_story_strips_and_derives_title_and_id(
    app_context: AppContext,
) -> None:
    story = make_context_story(app_context, f"  {STORY_TEXT}\n\n")

    assert story.text == STORY_TEXT
    assert story.title == STORY_TEXT
    assert story.id == make_story_id(STORY_TEXT)
    assert story.id.startswith("story-a-vendor")
    assert story.context is app_context


def test_make_context_story_uses_the_first_non_empty_line_as_title(
    app_context: AppContext,
) -> None:
    story = make_context_story(
        app_context,
        "\n\n  A vendor   should not create\n   a product.  \nMore detail here.\n",
    )

    assert story.title == "A vendor should not create"
    assert story.text.startswith("A vendor   should not create")


def test_make_context_story_clips_a_long_title(app_context: AppContext) -> None:
    story = make_context_story(app_context, "A vendor " * 30)

    assert len(story.title) == MAX_TITLE_CHARS
    assert story.title.endswith("...")


@pytest.mark.parametrize("text", ["", "   ", "\n\n\t"])
def test_make_context_story_rejects_empty_text(
    app_context: AppContext, text: str
) -> None:
    with pytest.raises(ContextError, match="story text is empty"):
        make_context_story(app_context, text)


def test_make_context_story_rejects_an_invalid_explicit_id(
    app_context: AppContext,
) -> None:
    with pytest.raises(ContextError) as excinfo:
        make_context_story(app_context, STORY_TEXT, story_id="bad id")

    assert "bad id" in str(excinfo.value)


def test_make_context_story_honours_explicit_id_and_title(
    app_context: AppContext,
) -> None:
    story = make_context_story(
        app_context,
        STORY_TEXT,
        story_id="  vendor-required-fields  ",
        title="  Vendor   required fields  ",
    )

    assert story.id == "vendor-required-fields"
    assert story.title == "Vendor required fields"


# 3. features.md order wins over case order
def test_to_story_orders_criteria_by_features_md(app_context: AppContext) -> None:
    story = make_story(app_context)
    cases = [
        make_case("case-add-button", "VENDOR-ADD-4"),
        make_case("case-login", "VENDOR-ADD-1"),
    ]

    result = to_story(story, cases)

    assert [criterion.id for criterion in result.acceptance_criteria] == [
        "VENDOR-ADD-1",
        "VENDOR-ADD-4",
    ]
    assert result.acceptance_criteria[0].criterion == app_context.rule(
        "VENDOR-ADD-1"
    ).text
    assert result.acceptance_criteria[1].criterion == app_context.rule(
        "VENDOR-ADD-4"
    ).text
    assert result.acceptance_criteria[0].criterion.startswith(
        "After a successful login"
    )


# 4. duplicate citations
def test_duplicate_citations_appear_once(app_context: AppContext) -> None:
    story = make_story(app_context)
    cases = [
        make_case("case-one", "VENDOR-ADD-1", "VENDOR-ADD-1"),
        make_case("case-two", "VENDOR-ADD-1"),
    ]

    result = to_story(story, cases)

    assert [criterion.id for criterion in result.acceptance_criteria] == [
        "VENDOR-ADD-1"
    ]


# 5. fallback criterion
def test_no_citations_fall_back_to_the_story_text(app_context: AppContext) -> None:
    story = make_story(app_context)

    for cases in ([], [make_case("case-plain")]):
        result = to_story(story, cases)

        assert len(result.acceptance_criteria) == 1
        criterion = result.acceptance_criteria[0]
        assert criterion.id == FALLBACK_CRITERION_ID == "STORY-1"
        assert criterion.criterion == STORY_TEXT


# 6. unknown rule IDs
def test_unknown_rule_id_names_the_case_and_the_id(app_context: AppContext) -> None:
    story = make_story(app_context)
    cases = [
        make_case("case-mystery", "VENDOR-ADD-999"),
        make_case("case-also-mystery", "ADMIN-VENDOR-404"),
    ]

    with pytest.raises(ContextError) as excinfo:
        to_story(story, cases)

    message = str(excinfo.value)
    assert "case-mystery" in message
    assert "VENDOR-ADD-999" in message
    assert "case-also-mystery" in message
    assert "ADMIN-VENDOR-404" in message
    assert "features.md" in message


# 7. context settings carried over
def test_to_story_carries_context_settings(app_context: AppContext) -> None:
    result = to_story(make_story(app_context))

    assert result.base_url == app_context.base_url == "http://localhost:5173"
    assert result.start_path == app_context.start_path == "/login"
    assert result.test_data == app_context.test_data
    assert result.test_data["vendor_username"] == "{{VENDOR_USERNAME}}"
    assert result.test_data["admin_password"] == "{{ADMIN_PASSWORD}}"
    assert all(
        value.startswith("{{") and value.endswith("}}")
        for value in result.test_data.values()
    )


# 8. a valid models.Story
def test_to_story_returns_a_valid_story(app_context: AppContext) -> None:
    story = make_story(app_context)

    result = to_story(story, [make_case("case-login", "VENDOR-ADD-1")])

    assert isinstance(result, Story)
    assert result.id == story.id
    assert result.title == story.title
    assert result.user_story == STORY_TEXT
    assert result.preconditions == []
    assert result.acceptance_criteria
    assert result.start_url() == "http://localhost:5173/login"


# Rule 4: the module stays cheap to import.
def test_module_stays_free_of_heavy_imports() -> None:
    tree = ast.parse(inspect.getsource(context_story))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)

    heavy_roots = {"rich", "typer"}
    assert not {name for name in imported if name.split(".")[0] in heavy_roots}
    assert not imported & {"webtest_agent.generator", "webtest_agent.cli"}
