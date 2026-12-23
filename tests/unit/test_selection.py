"""Tests for deterministic selective matching and context selection."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from webtest_agent import selection
from webtest_agent.context import ContextError, load_app_context, parse_features
from webtest_agent.models import TestCase as Case
from webtest_agent.selection import (
    MemoryNote,
    match_features,
    match_skills,
    rules_for_case,
    select_for_story,
    skills_for_case,
    tokenize,
)
from webtest_agent.skill_set import Skill, SkillSet, get_skill_set

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_CONTEXT = REPO_ROOT / "tests" / "fixtures" / "app-context"

VENDOR_STORY = (
    "A vendor should not be able to create a product without "
    "filling required fields."
)


def fixture_context():
    return load_app_context(FIXTURE_CONTEXT, env={})


def make_case(
    *,
    case_id: str = "case-1",
    title: str = "Case",
    goal: str = "Confirm behaviour",
    preconditions: list[str] | None = None,
    expected: list[str] | None = None,
    tags: list[str] | None = None,
    rule_ids: list[str] | None = None,
) -> Case:
    return Case(
        id=case_id,
        title=title,
        goal=goal,
        preconditions=preconditions if preconditions is not None else [],
        expected=expected if expected is not None else ["The outcome is shown"],
        tags=tags if tags is not None else [],
        rule_ids=rule_ids if rule_ids is not None else [],
    )


# 1. Tokenisation
def test_tokenize_lowercases_and_drops_short_tokens_and_stopwords() -> None:
    assert tokenize("The QUICK and BROWN fox is at a to of") == frozenset(
        {"quick", "brown", "fox"}
    )
    assert tokenize("x AI 42") == frozenset()
    assert tokenize("") == frozenset()


def test_tokenize_normalises_light_suffixes() -> None:
    assert tokenize(
        "products vendors fields filling roles cases rules features"
    ) == frozenset({
        "product",
        "vendor",
        "field",
        "fill",
        "role",
        "case",
        "rule",
        "feature",
    })


def test_tokenize_normalises_ies_and_es_endings() -> None:
    assert tokenize("categories boxes searches classes") == frozenset(
        {"category", "box", "search", "class"}
    )


def test_tokenize_normalises_login_aliases() -> None:
    assert tokenize("login logins sign-in sign in") == frozenset({"signin"})


def test_tokenize_splits_hyphenated_rule_ids_into_words() -> None:
    assert tokenize("VENDOR-ADD-7 AUTH-LOGIN-1") == frozenset(
        {"vendor", "add", "auth", "signin"}
    )


# 2. Feature matching
def test_match_features_selects_fixture_section_and_skips_unrelated() -> None:
    context = fixture_context()
    synthetic = parse_features(
        "## Checkout summary\n"
        "Tags: checkout, payments\n"
        "\n"
        "Checkout and payments prose.\n"
        "\n"
        "- CHECKOUT-1: Payment summary shows the total.\n"
    )
    focused = replace(context, features=(*synthetic, *context.features))

    selected = match_features(focused, VENDOR_STORY)

    assert [feature.title for feature in selected] == [
        "Vendor adds a product",
        "Admin reviews vendors",
    ]
    assert selected == (focused.features[1], focused.features[2])
    assert selected == tuple(
        feature for feature in focused.features if feature in selected
    )


def test_match_features_ignores_feature_body_prose() -> None:
    features = parse_features(
        "## Checkout summary\n"
        "Tags: checkout, payments\n"
        "\n"
        "This prose mentions zebra but the keywords do not.\n"
        "\n"
        "- CHECKOUT-1: Payment summary shows the total.\n"
    )
    context = replace(fixture_context(), features=features)

    assert match_features(context, "zebra") == ()


# 3. Rule text matching
def test_match_features_matches_a_word_only_present_in_rule_text() -> None:
    features = parse_features(
        "## Login and accounts\n"
        "Tags: auth\n"
        "\n"
        "Accounts can sign in.\n"
        "\n"
        "- AUTH-LOGIN-2: An invalid password shows an error message.\n"
        "\n"
        "## Checkout summary\n"
        "Tags: payments\n"
        "\n"
        "- CHECKOUT-1: Payment summary shows the total.\n"
    )
    context = replace(fixture_context(), features=features)

    selected = match_features(
        context,
        "Invalid password entered.",
    )

    assert selected == (features[0],)


# 4. No query keywords
def test_select_for_story_with_no_matches_returns_empty_features_and_memory() -> None:
    context = fixture_context()
    notes = (
        MemoryNote(feature="Vendor adds a product", text="Selected feature note."),
        MemoryNote(feature="VENDOR-ADD-1", text="Selected rule note."),
    )

    result = select_for_story(context, "zzzz quasar nebula", memory=notes)

    assert result.features == ()
    assert result.memory == ()
    assert result.skills == ()
    assert result.skill_set_version == get_skill_set().version


# 5. Skill matching
def test_match_skills_selects_browser_interactions_for_form_query() -> None:
    matched = match_skills(
        get_skill_set(),
        "form required field validation message",
    )

    assert [skill.name for skill in matched] == ["browser-interactions"]


def test_match_skills_selects_authentication_for_login_query() -> None:
    matched = match_skills(
        get_skill_set(),
        "login role session permission",
    )

    assert [skill.name for skill in matched] == ["authentication-and-state"]


def test_match_skills_unrelated_query_selects_nothing() -> None:
    matched = match_skills(get_skill_set(), "zebra quasar nebula")

    assert matched == ()
    assert "debugging-and-flaky-tests" not in [skill.name for skill in matched]
    assert "locators" not in [skill.name for skill in matched]


def test_match_skills_preserves_skill_set_order() -> None:
    default = get_skill_set()

    matched = match_skills(
        default,
        "form required field validation message "
        "login role session permission",
    )

    assert [skill.name for skill in matched] == [
        "authentication-and-state",
        "browser-interactions",
    ]
    assert matched == tuple(skill for skill in default.skills if skill in matched)


def test_match_skills_uses_headings_but_not_plain_body_prose() -> None:
    skill = Skill(
        name="alpha-skill",
        description="Load for alpha matters.",
        body="# Quasar Guide\n\nOnly prose mentions nebula here.",
    )
    skill_set = SkillSet(skills=(skill,), version="test+1")

    assert match_skills(skill_set, "guide") == (skill,)
    assert match_skills(skill_set, "nebula") == ()


# 6. Story selection and memory filtering
def test_select_for_story_returns_version_skills_and_filters_memory() -> None:
    context = fixture_context()
    default = get_skill_set()
    notes = (
        MemoryNote(feature="Vendor adds a product", text="Confirmed feature note."),
        MemoryNote(feature="Checkout summary", text="Unselected feature note."),
        MemoryNote(
            feature="  vendor   adds a product ",
            text="Normalised feature note.",
        ),
        MemoryNote(feature="vendor-add-7", text="Case-insensitive rule note."),
        MemoryNote(feature="CHECKOUT-1", text="Unrelated rule note."),
    )

    result = select_for_story(context, VENDOR_STORY, memory=notes)

    assert result.skill_set_version == default.version
    assert [feature.title for feature in result.features] == [
        "Vendor adds a product",
        "Admin reviews vendors",
    ]
    assert result.skills
    assert "browser-interactions" in [skill.name for skill in result.skills]
    assert result.skills == tuple(
        skill for skill in default.skills if skill in result.skills
    )
    assert result.memory == (notes[0], notes[2], notes[3])


# 7. Cited rules
def test_rules_for_case_returns_only_cited_rules_in_cited_order() -> None:
    context = fixture_context()
    case = make_case(rule_ids=["VENDOR-ADD-7", "VENDOR-ADD-1"])

    rules = rules_for_case(context, case)

    assert [rule.id for rule in rules] == ["VENDOR-ADD-7", "VENDOR-ADD-1"]
    assert all(rule.feature == "Vendor adds a product" for rule in rules)
    assert "VENDOR-ADD-4" not in [rule.id for rule in rules]
    owning_feature = context.feature_for("VENDOR-ADD-7")
    assert owning_feature is not None
    assert len(owning_feature.rules) > len(rules)


def test_rules_for_case_unknown_rule_id_raises_context_error() -> None:
    context = fixture_context()
    case = make_case(rule_ids=["NO-SUCH-9"])

    with pytest.raises(ContextError, match="NO-SUCH-9"):
        rules_for_case(context, case)


# 8. Skills for a case
def test_skills_for_case_selects_browser_interactions_from_cited_rule() -> None:
    context = fixture_context()
    case = make_case(
        title="Required field validation",
        goal="Submit form with empty required field",
        preconditions=["Signed-in vendor is on the new product form"],
        expected=["A validation message is shown"],
        rule_ids=["VENDOR-ADD-7"],
    )

    matched = skills_for_case(case, context)
    names = [skill.name for skill in matched]

    assert "browser-interactions" in names
    assert names == ["browser-interactions"]
    assert "debugging-and-flaky-tests" not in names
    assert "locators" not in names


def test_skills_for_case_uses_injected_story_text_for_login_skill() -> None:
    context = fixture_context()
    case = make_case(
        title="Account access",
        goal="Confirm role restrictions",
        expected=["Access is denied"],
    )

    matched = skills_for_case(
        case,
        context,
        story_text="Sign in with the vendor account and verify login role permissions.",
    )

    assert [skill.name for skill in matched] == ["authentication-and-state"]


def test_skills_for_case_without_context_uses_only_story_and_case_text() -> None:
    context = fixture_context()
    case = make_case(
        case_id="case-yaml",
        title="Login session check",
        goal="Verify sign in keeps session",
        expected=["Dashboard is shown"],
        rule_ids=["VENDOR-ADD-7"],
    )

    with_context = skills_for_case(case, context)
    without_context = skills_for_case(case, None)

    assert "browser-interactions" in [skill.name for skill in with_context]
    assert "authentication-and-state" in [skill.name for skill in with_context]
    assert [skill.name for skill in without_context] == [
        "accessibility-testing",
        "authentication-and-state",
        "test-strategy",
    ]
    assert "browser-interactions" not in [skill.name for skill in without_context]


# 9. Injected skill set
def test_injected_custom_skill_set_is_honoured_without_loading_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom = SkillSet(
        skills=(
            Skill(
                name="zebra-skill",
                description="Load for zebra matters.",
                body="# Zebra Notes\n\nDetails.",
            ),
            Skill(
                name="quasar-skill",
                description="Load for quasar matters.",
                body="# Quasar Guide\n\nDetails.",
            ),
        ),
        version="9.9.9+injected",
    )

    def fail_if_default_loaded() -> SkillSet:
        raise AssertionError("get_skill_set must not be called for an injected skill set")

    monkeypatch.setattr(selection, "get_skill_set", fail_if_default_loaded)
    context = fixture_context()

    story_result = select_for_story(context, "zebra", skill_set=custom)
    assert story_result.skill_set_version == "9.9.9+injected"
    assert [skill.name for skill in story_result.skills] == ["zebra-skill"]

    case = make_case()
    case_skills = skills_for_case(case, context, story_text="quasar", skill_set=custom)
    assert [skill.name for skill in case_skills] == ["quasar-skill"]
