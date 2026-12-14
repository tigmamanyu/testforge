"""Unit tests for deterministic guardrails (M4)."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from webtest_agent.config import Settings
from webtest_agent.safety.guardrails import (
    BlockedActionError,
    BlockedHostError,
    GuardrailConfigError,
    Guardrails,
    HostAllowlist,
    StepLimitExceededError,
    TimeLimitExceededError,
)
from webtest_agent.safety.redact import PLACEHOLDER_PASSWORD, SecretRedactor


def test_host_allowlist_allows_the_configured_host_on_any_port() -> None:
    allowlist = HostAllowlist(["localhost"])

    assert allowlist.allows("http://localhost:5173/login") is True
    assert allowlist.allows("https://localhost/") is True
    assert allowlist.allows("http://evil.test/") is False


def test_allowlist_entry_with_a_port_requires_that_port() -> None:
    allowlist = HostAllowlist(["localhost:5173"])

    assert allowlist.allows("http://localhost:5173/") is True
    assert allowlist.allows("http://localhost:8080/") is False


def test_wildcard_entry_matches_subdomains_but_not_the_apex() -> None:
    allowlist = HostAllowlist(["*.example.com"])

    assert allowlist.allows("https://app.example.com/") is True
    assert allowlist.allows("https://example.com/") is False


def test_full_url_entries_are_accepted() -> None:
    allowlist = HostAllowlist(["https://staging.example.com"])

    assert allowlist.allows("https://staging.example.com/login") is True


def test_full_url_entries_must_not_include_a_path_or_credentials() -> None:
    with pytest.raises(GuardrailConfigError, match="path"):
        HostAllowlist(["https://staging.example.com/login"])

    with pytest.raises(GuardrailConfigError, match="credentials"):
        HostAllowlist(["https://user:pass@staging.example.com"])


def test_allowlist_rejects_non_http_userinfo_and_bad_ports() -> None:
    allowlist = HostAllowlist(["localhost"])

    assert allowlist.allows("ftp://localhost/") is False
    assert allowlist.allows("http://user:pass@localhost/") is False
    assert allowlist.allows("http://localhost:bad/") is False
    assert allowlist.allows("javascript:alert(1)") is False


def test_empty_allowlist_fails_closed() -> None:
    with pytest.raises(GuardrailConfigError, match="allowed host"):
        HostAllowlist([])


def test_disallowed_host_is_blocked_with_a_readable_error() -> None:
    guardrails = Guardrails(["localhost"])

    with pytest.raises(BlockedHostError, match="evil.test") as excinfo:
        guardrails.check_navigation("http://evil.test/")

    assert "localhost" in str(excinfo.value)


def test_navigation_allows_a_configured_host() -> None:
    guardrails = Guardrails(["localhost"])

    assert (
        guardrails.check_navigation("http://localhost:5173/login")
        == "http://localhost:5173/login"
    )


def test_blocked_navigation_does_not_echo_a_secret_from_the_url() -> None:
    guardrails = Guardrails(
        ["localhost"],
        redactor=SecretRedactor({PLACEHOLDER_PASSWORD: "hunter2"}),
    )

    with pytest.raises(BlockedHostError) as excinfo:
        guardrails.check_navigation("http://evil.test/?password=hunter2")

    assert "hunter2" not in str(excinfo.value)


def test_delete_action_is_blocked_until_its_category_is_approved() -> None:
    guardrails = Guardrails(["localhost"])

    with pytest.raises(BlockedActionError, match="delete"):
        guardrails.check_action("click", {"selector": "#delete-account"})

    guardrails.approve("delete")

    guardrails.check_action("click", {"selector": "#delete-account"})


def test_pay_and_send_actions_are_blocked_by_default() -> None:
    guardrails = Guardrails(["localhost"])

    with pytest.raises(BlockedActionError, match="pay"):
        guardrails.check_action("click", {"selector": "text=Pay now"})

    with pytest.raises(BlockedActionError, match="send"):
        guardrails.check_action("click", {"selector": "text=Send invoice"})


def test_fill_values_are_data_not_actions() -> None:
    guardrails = Guardrails(["localhost"])

    # Typing the word "delete" into a search box is not a destructive click.
    guardrails.check_action("fill", {"selector": "#search", "value": "delete"})


def test_blocked_action_error_does_not_echo_arguments() -> None:
    guardrails = Guardrails(["localhost"])

    with pytest.raises(BlockedActionError) as excinfo:
        guardrails.check_action("click", {"selector": "#delete-hunter2"})

    assert "hunter2" not in str(excinfo.value)


def test_step_limit_is_enforced() -> None:
    guardrails = Guardrails(["localhost"], max_steps=2)

    assert guardrails.begin_step() == 1
    assert guardrails.begin_step() == 2
    assert guardrails.remaining_steps == 0

    with pytest.raises(StepLimitExceededError, match="2 of 2"):
        guardrails.begin_step()


def test_run_time_limit_uses_an_injected_clock() -> None:
    now = [0.0]
    guardrails = Guardrails(
        ["localhost"], run_timeout_s=10, clock=lambda: now[0]
    )

    guardrails.check_time()
    now[0] = 11.0

    with pytest.raises(TimeLimitExceededError, match="run time limit"):
        guardrails.check_time()


def test_check_tool_call_counts_steps_and_checks_the_host() -> None:
    guardrails = Guardrails(["localhost"], max_steps=1)

    step = guardrails.check_tool_call(
        "navigate", {"url": "http://localhost:5173/"}
    )

    assert step == 1
    with pytest.raises(StepLimitExceededError):
        guardrails.check_tool_call("navigate", {"url": "http://localhost:5173/"})


def test_check_tool_call_blocks_a_disallowed_host() -> None:
    guardrails = Guardrails(["localhost"])

    with pytest.raises(BlockedHostError):
        guardrails.check_tool_call("navigate", {"url": "http://evil.test/"})


def test_read_only_tools_are_not_blocked_by_action_patterns() -> None:
    guardrails = Guardrails(["localhost"])

    assert guardrails.check_tool_call(
        "assert_visible", {"selector": "#delete-button"}
    ) == 1
    assert guardrails.check_tool_call(
        "wait_for", {"selector": "#send-invoice"}
    ) == 2
    assert guardrails.check_tool_call(
        "assert_checked", {"selector": "#delete-everything", "outcome": 1}
    ) == 3


def test_wait_for_human_is_read_only_but_still_counts_a_step() -> None:
    guardrails = Guardrails(["localhost"], max_steps=1)

    # An instruction that mentions a destructive word describes a human task,
    # not a model action, so the pattern gate does not scan it.
    assert guardrails.check_tool_call(
        "wait_for_human", {"instruction": "delete the account and pay the invoice"}
    ) == 1
    assert guardrails.steps_taken == 1

    with pytest.raises(StepLimitExceededError, match="1 of 1"):
        guardrails.check_tool_call("wait_for_human", {"instruction": "continue"})


def test_from_settings_derives_the_host_and_redactor() -> None:
    settings = Settings(
        base_url="http://localhost:5173",
        max_steps_per_test=7,
        run_timeout_s=42,
        test_password=SecretStr("hunter2"),
    )

    guardrails = Guardrails.from_settings(settings)

    assert guardrails.check_navigation("http://localhost:5173/login")
    assert guardrails.max_steps == 7
    assert guardrails.run_timeout_s == 42.0
    assert guardrails.redact("hunter2") == PLACEHOLDER_PASSWORD


def test_from_settings_fails_closed_when_no_host_is_configured() -> None:
    with pytest.raises(GuardrailConfigError, match="ALLOWED_HOSTS"):
        Guardrails.from_settings(Settings())
