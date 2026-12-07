"""Unit tests for selector parsing and ARIA snapshot fallback (M2/M3)."""

from __future__ import annotations

import pytest

from webtest_agent.browser.selectors import ARIA_ROLES, parse_selector


def test_css_selector_is_passed_through_unchanged() -> None:
    plan = parse_selector('input[placeholder="Enter your email"]')

    assert plan.rewritten is False
    assert plan.selector == 'input[placeholder="Enter your email"]'
    assert plan.role is None and plan.text is None


def test_playwright_role_selector_is_passed_through_unchanged() -> None:
    plan = parse_selector('role=button[name="Log in"]')

    assert plan.rewritten is False
    assert plan.selector == 'role=button[name="Log in"]'


def test_playwright_text_selector_is_passed_through_unchanged() -> None:
    plan = parse_selector("text=Log in")

    assert plan.rewritten is False
    assert plan.selector == "text=Log in"


def test_aria_snapshot_line_becomes_a_role_locator() -> None:
    plan = parse_selector('textbox "Email"')

    assert plan.rewritten is True
    assert plan.role == "textbox"
    assert plan.name == "Email"
    assert plan.options == {}


def test_aria_snapshot_line_keeps_the_role_level() -> None:
    plan = parse_selector('heading "Welcome back" [level=1]')

    assert (plan.role, plan.name, dict(plan.options)) == ("heading", "Welcome back", {"level": 1})


def test_aria_snapshot_line_keeps_boolean_states_and_drops_unknown_ones() -> None:
    plan = parse_selector('checkbox "Remember me" [checked][focusable]')

    assert plan.role == "checkbox"
    assert dict(plan.options) == {"checked": True}


def test_aria_snapshot_line_accepts_a_leading_list_bullet() -> None:
    plan = parse_selector('- button "Log in"')

    assert (plan.role, plan.name) == ("button", "Log in")


def test_aria_snapshot_name_with_an_escaped_quote_is_unescaped() -> None:
    plan = parse_selector('button "Say \\"hi\\""')

    assert plan.name == 'Say "hi"'


def test_empty_aria_snapshot_name_is_not_passed_to_the_role_locator() -> None:
    plan = parse_selector('textbox ""')

    assert plan.role == "textbox"
    assert plan.name is None


def test_unknown_leading_word_stays_a_css_selector() -> None:
    plan = parse_selector('label "Email"')

    assert plan.rewritten is False
    assert plan.selector == 'label "Email"'


def test_css_tag_with_an_attribute_selector_is_not_rewritten() -> None:
    plan = parse_selector('button[name="Log in"]')

    assert plan.rewritten is False


def test_snapshot_text_line_becomes_a_text_locator() -> None:
    plan = parse_selector("text: Welcome back, alice")

    assert plan.rewritten is True
    assert plan.text == "Welcome back, alice"


def test_selector_is_trimmed_before_parsing() -> None:
    plan = parse_selector('  textbox "Email"  ')

    assert (plan.role, plan.name) == ("textbox", "Email")


@pytest.mark.parametrize("role", ["textbox", "button", "heading", "checkbox", "combobox"])
def test_common_snapshot_roles_are_recognised(role: str) -> None:
    assert role in ARIA_ROLES
