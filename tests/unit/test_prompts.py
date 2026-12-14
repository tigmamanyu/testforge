"""Unit tests for the agent-loop prompts (M5)."""

from __future__ import annotations

import pytest

from webtest_agent import models
from webtest_agent.agent.prompts import (
    ASSERTION_TOOL_NAMES,
    BROWSER_TOOL_NAMES,
    FINISH_TOOL_NAME,
    SYSTEM_PROMPT,
    PromptConfig,
    PromptConfigError,
    StepNote,
    build_case_prompt,
    build_step_prompt,
    build_system_prompt,
    format_expected_outcomes,
    format_history,
    format_test_data,
)
from webtest_agent.config import Settings
from webtest_agent.safety.redact import SecretRedactor


def make_case(**overrides: object) -> models.TestCase:
    values: dict[str, object] = {
        "id": "login-1",
        "title": "Valid user can log in",
        "goal": "Log in with the test account and reach the dashboard.",
        "preconditions": ["The app is running."],
        "expected": [
            "The URL contains /dashboard.",
            "The dashboard shows the signed-in email.",
        ],
        "data": {"username": "{{TEST_USERNAME}}", "password": "{{TEST_PASSWORD}}"},
    }
    values.update(overrides)
    return models.TestCase.model_validate(values)


def test_system_prompt_documents_every_tool() -> None:
    for name in (*BROWSER_TOOL_NAMES, *ASSERTION_TOOL_NAMES):
        assert name in SYSTEM_PROMPT


def test_system_prompt_names_the_finish_tool_and_placeholders() -> None:
    assert FINISH_TOOL_NAME in SYSTEM_PROMPT
    assert "{{NAME}}" in SYSTEM_PROMPT
    assert "{{TEST_USERNAME}}" in SYSTEM_PROMPT
    assert "{{TEST_PASSWORD}}" in SYSTEM_PROMPT
    assert "Pass the placeholder text exactly as shown" in SYSTEM_PROMPT


def test_system_prompt_requires_assertions_to_be_tagged_to_an_outcome() -> None:
    assert "outcome=<number>" in SYSTEM_PROMPT
    assert "without an outcome cannot count toward a pass" in SYSTEM_PROMPT


def test_system_prompt_explains_how_to_write_selectors() -> None:
    assert 'role=textbox[name="Email"]' in SYSTEM_PROMPT
    assert "is a description, not a selector" in SYSTEM_PROMPT


def test_system_prompt_warns_validation_message_is_not_proof() -> None:
    assert "does not prove submission was blocked" in SYSTEM_PROMPT


def test_system_prompt_covers_wait_for_human_without_asking_questions() -> None:
    assert "wait_for_human" in SYSTEM_PROMPT
    assert "No human is available" not in SYSTEM_PROMPT
    assert "HUMAN-ONLY ACTIONS" in SYSTEM_PROMPT
    assert "The answer itself is not evidence." in SYSTEM_PROMPT
    assert "the case ends as an error" in SYSTEM_PROMPT
    assert "wait_for_human" in BROWSER_TOOL_NAMES


def test_system_prompt_keeps_the_no_request_window_across_waits() -> None:
    assert "do not reset the window" in SYSTEM_PROMPT


def test_system_prompt_can_be_redacted() -> None:
    redactor = SecretRedactor({"{{TEST_PASSWORD}}": "hunter2"})

    prompt = build_system_prompt(redactor=redactor)

    assert prompt == SYSTEM_PROMPT
    assert "hunter2" not in prompt


def test_case_prompt_numbers_expected_outcomes() -> None:
    prompt = build_case_prompt(make_case())

    assert "GOAL: Log in with the test account" in prompt
    assert "1. The URL contains /dashboard." in prompt
    assert "2. The dashboard shows the signed-in email." in prompt
    assert "1. The app is running." in prompt


def test_case_prompt_reports_missing_preconditions() -> None:
    prompt = build_case_prompt(make_case(preconditions=[]))

    assert "PRECONDITIONS:\nNone." in prompt


def test_case_prompt_lists_test_data_with_placeholders() -> None:
    prompt = build_case_prompt(make_case())

    assert "- username: {{TEST_USERNAME}}" in prompt
    assert "- password: {{TEST_PASSWORD}}" in prompt


def test_case_prompt_renders_non_string_test_data() -> None:
    prompt = build_case_prompt(make_case(data={"attempts": 3, "roles": ["admin"]}))

    assert "- attempts: 3" in prompt
    assert '- roles: ["admin"]' in prompt


def test_case_prompt_preserves_test_data_whitespace() -> None:
    prompt = build_case_prompt(make_case(data={"password": "two  spaces"}))

    assert "- password: two  spaces" in prompt


def test_case_prompt_merges_story_preconditions_start_page_and_hints() -> None:
    prompt = build_case_prompt(
        make_case(preconditions=["The app is running."]),
        start_url="http://localhost:5173/login",
        preconditions=["Test user exists.", "The app is running."],
        known_routes={"login": "/login", "dashboard": "/dashboard"},
        out_of_scope=["sign-up", "forgot-password"],
    )

    assert "1. Test user exists." in prompt
    assert "2. The app is running." in prompt
    assert prompt.count("The app is running.") == 1
    assert "START PAGE: http://localhost:5173/login" in prompt
    assert "HINTS:" in prompt
    assert "- Known routes: login -> /login, dashboard -> /dashboard" in prompt
    assert "- Out of scope: sign-up; forgot-password" in prompt


def test_case_prompt_includes_base_url_and_allowed_hosts() -> None:
    prompt = build_case_prompt(
        make_case(),
        base_url="http://localhost:5173",
        allowed_hosts=["localhost", "staging.example.com"],
    )

    assert "BASE URL: http://localhost:5173" in prompt
    assert "ALLOWED HOSTS: localhost, staging.example.com" in prompt


def test_case_prompt_redacts_a_secret_in_test_data() -> None:
    redactor = SecretRedactor({"{{TEST_PASSWORD}}": "hunter2"})

    prompt = build_case_prompt(make_case(data={"password": "hunter2"}), redactor=redactor)

    assert "hunter2" not in prompt
    assert "{{TEST_PASSWORD}}" in prompt


def test_step_prompt_includes_budget_and_observation() -> None:
    prompt = build_step_prompt(
        "URL: http://localhost:5173/login\nTITLE: Login",
        step=2,
        config=PromptConfig(max_steps=10),
    )

    assert "STEP 2 of 10 (9 step(s) left)" in prompt
    assert "CURRENT OBSERVATION:" in prompt
    assert "TITLE: Login" in prompt
    assert "Choose exactly one tool call" in prompt
    assert "STEP BUDGET" not in prompt


def test_step_prompt_warns_when_near_the_limit() -> None:
    prompt = build_step_prompt(
        "URL: http://localhost:5173/",
        step=8,
        config=PromptConfig(max_steps=10),
    )

    assert "STEP 8 of 10 (3 step(s) left)" in prompt
    assert "STEP BUDGET" in prompt


def test_step_prompt_handles_an_empty_observation() -> None:
    prompt = build_step_prompt("   ", step=1, config=PromptConfig(max_steps=5))

    assert "(empty page)" in prompt


@pytest.mark.parametrize("step", [0, -1, 6])
def test_step_prompt_rejects_out_of_range_steps(step: int) -> None:
    with pytest.raises(PromptConfigError):
        build_step_prompt("URL: /", step=step, config=PromptConfig(max_steps=5))


def test_history_is_empty_before_the_first_action() -> None:
    assert format_history([]) == "None yet."


def test_history_renders_calls_results_and_evidence() -> None:
    notes = [
        StepNote(tool="navigate", arguments={"url": "/login"}),
        StepNote(
            tool="assert_text",
            arguments={"selector": ".error", "expected": "Invalid"},
            ok=False,
            summary="no element matches '.error'",
        ),
    ]

    rendered = format_history(notes)

    assert '1. navigate({"url": "/login"}) -> OK' in rendered
    assert "2. assert_text(" in rendered
    assert "-> ERROR: no element matches" in rendered


def test_history_keeps_only_the_most_recent_entries() -> None:
    notes = [StepNote(tool=f"tool-{index}") for index in range(5)]

    rendered = format_history(notes, config=PromptConfig(max_history_entries=2))

    assert "3 earlier step(s) omitted" in rendered
    assert "tool-0" not in rendered
    assert "4. tool-3() -> OK" in rendered
    assert "5. tool-4() -> OK" in rendered


def test_history_clips_long_arguments_and_summaries() -> None:
    note = StepNote(
        tool="fill",
        arguments={"selector": "#bio", "value": "x" * 500},
        summary="y" * 500,
    )

    rendered = format_history(
        [note], config=PromptConfig(max_argument_chars=40, max_summary_chars=20)
    )

    assert "..." in rendered
    line = rendered.splitlines()[0]
    assert len(line) < 120


def test_history_redacts_secrets_in_arguments_and_summaries() -> None:
    redactor = SecretRedactor({"{{TEST_PASSWORD}}": "hunter2"})
    note = StepNote(
        tool="fill",
        arguments={"selector": "#password", "value": "hunter2"},
        summary="typed hunter2",
    )

    rendered = format_history([note], redactor=redactor)

    assert "hunter2" not in rendered
    assert "{{TEST_PASSWORD}}" in rendered


def test_prompt_config_uses_the_runtime_step_budget() -> None:
    settings = Settings.model_validate({"max_steps_per_test": 40})

    config = PromptConfig.from_settings(settings)

    assert config.max_steps == 40


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_steps": 0},
        {"max_history_entries": 0},
        {"max_argument_chars": 0},
        {"max_summary_chars": 0},
    ],
)
def test_prompt_config_rejects_invalid_limits(kwargs: dict[str, int]) -> None:
    with pytest.raises(PromptConfigError):
        PromptConfig(**kwargs)


def test_format_expected_outcomes_numbers_entries() -> None:
    assert format_expected_outcomes(["one", "two"]) == "1. one\n2. two"


def test_format_test_data_handles_empty_mapping() -> None:
    assert format_test_data({}) == "(none)"


def test_case_prompt_renders_forbidden_requests_in_order() -> None:
    prompt = build_case_prompt(
        make_case(),
        network_watch=[
            models.NetworkWatch(method="POST", url_pattern="/vendor/products", description="no create"),
            models.NetworkWatch(method="PUT", url_pattern="/vendor/products", mode="equals"),
        ],
    )

    assert "FORBIDDEN REQUESTS (use these exact values with assert_no_request):" in prompt
    first = prompt.index("- method=POST url_pattern=/vendor/products mode=contains")
    second = prompt.index("- method=PUT url_pattern=/vendor/products mode=equals")
    assert "no create" in prompt
    assert "must not be sent" in prompt
    assert first < second


def test_case_prompt_omits_forbidden_requests_when_empty() -> None:
    prompt = build_case_prompt(make_case())

    assert "FORBIDDEN REQUESTS" not in prompt


def test_case_prompt_renders_expected_requests_with_status() -> None:
    prompt = build_case_prompt(
        make_case(),
        network_watch=[
            models.NetworkWatch(
                method="POST",
                url_pattern="/vendor/products",
                expect="present",
                status=201,
                description="the product is created",
            )
        ],
    )

    assert "EXPECTED REQUESTS (use these exact values with assert_request):" in prompt
    assert (
        "- method=POST url_pattern=/vendor/products mode=contains status=201"
        in prompt
    )
    assert "the product is created" in prompt
    assert "FORBIDDEN REQUESTS" not in prompt


def test_case_prompt_omits_expected_requests_when_empty() -> None:
    prompt = build_case_prompt(make_case())

    assert "EXPECTED REQUESTS" not in prompt


def test_case_prompt_renders_human_actions_and_omits_when_empty() -> None:
    prompt = build_case_prompt(
        make_case(),
        human_actions=["Attach a product image from disk."],
    )

    assert "HUMAN-ONLY ACTIONS (only wait_for_human may perform these):" in prompt
    assert "- Attach a product image from disk." in prompt
    assert "HUMAN-ONLY ACTIONS" not in build_case_prompt(make_case())
