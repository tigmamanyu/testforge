"""Unit tests for secret placeholders, substitution and redaction (M4)."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from webtest_agent.config import Settings
from webtest_agent.safety.redact import (
    PLACEHOLDER_API_KEY,
    PLACEHOLDER_PASSWORD,
    PLACEHOLDER_USERNAME,
    SecretLeakError,
    SecretRedactor,
    redact_text,
)

SECRETS = {
    PLACEHOLDER_USERNAME: "alice@example.com",
    PLACEHOLDER_PASSWORD: "hunter2",
}


def test_substitute_replaces_only_known_placeholders() -> None:
    redactor = SecretRedactor(SECRETS)

    assert (
        redactor.substitute("{{TEST_USERNAME}} / {{TEST_PASSWORD}}")
        == "alice@example.com / hunter2"
    )
    assert redactor.substitute("{{UNKNOWN}}") == "{{UNKNOWN}}"


def test_redact_masks_a_known_secret_with_its_placeholder() -> None:
    redactor = SecretRedactor(SECRETS)

    assert redactor.redact("password=hunter2") == "password={{TEST_PASSWORD}}"


def test_redact_text_helper_masks_a_one_off_value() -> None:
    assert redact_text("hunter2", SECRETS) == PLACEHOLDER_PASSWORD


def test_redact_masks_url_encoded_secrets_too() -> None:
    redactor = SecretRedactor({"{{TOKEN}}": "p@ss word"})

    encoded = redactor.redact("https://example.test/?token=p%40ss%20word")
    plus_encoded = redactor.redact("https://example.test/?token=p%40ss+word")

    assert "p%40ss%20word" not in encoded
    assert "p%40ss+word" not in plus_encoded
    assert "{{TOKEN}}" in encoded
    assert "{{TOKEN}}" in plus_encoded


def test_redact_masks_longer_secrets_before_shorter_ones() -> None:
    redactor = SecretRedactor({"{{SHORT}}": "secret", "{{LONG}}": "secret-value"})

    assert redactor.redact("secret-value") == "{{LONG}}"


def test_redact_protects_placeholders_that_resemble_a_secret() -> None:
    redactor = SecretRedactor({"{{TEST_PASSWORD}}": "TEST_PASSWORD"})

    assert redactor.redact("{{TEST_PASSWORD}}") == "{{TEST_PASSWORD}}"


def test_redact_data_recurses_through_mappings_and_lists() -> None:
    redactor = SecretRedactor(SECRETS)
    data = {
        "user": "alice@example.com",
        "items": ["hunter2", 3, None],
        "nested": {"password": "hunter2"},
    }

    assert redactor.redact_data(data) == {
        "user": "{{TEST_USERNAME}}",
        "items": ["{{TEST_PASSWORD}}", 3, None],
        "nested": {"password": "{{TEST_PASSWORD}}"},
    }


def test_redact_data_leaves_non_strings_untouched() -> None:
    redactor = SecretRedactor(SECRETS)

    assert redactor.redact_data({"count": 2, "ok": True, "ratio": 0.5}) == {
        "count": 2,
        "ok": True,
        "ratio": 0.5,
    }


def test_redact_masks_well_known_api_key_shapes() -> None:
    key = "AIza" + "a" * 35
    redactor = SecretRedactor()

    redacted = redactor.redact(f"key={key}")

    assert key not in redacted
    assert PLACEHOLDER_API_KEY in redacted


def test_redact_masks_bearer_tokens_and_query_parameters() -> None:
    redactor = SecretRedactor()

    redacted = redactor.redact(
        "Authorization: Bearer abcdefghijklmnop and ?password=hunter2"
    )

    assert "abcdefghijklmnop" not in redacted
    assert "hunter2" not in redacted


def test_contains_secret_and_assert_redacted() -> None:
    redactor = SecretRedactor(SECRETS)

    assert redactor.contains_secret("oops hunter2") is True
    assert redactor.contains_secret("clean text") is False
    with pytest.raises(SecretLeakError, match="step log"):
        redactor.assert_redacted("oops hunter2", context="a step log")


def test_from_settings_uses_credentials_and_the_api_key() -> None:
    settings = Settings(
        google_api_key=SecretStr("api-key-value"),
        test_username=SecretStr("alice@example.com"),
        test_password=SecretStr("hunter2"),
    )
    redactor = SecretRedactor.from_settings(settings)

    redacted = redactor.redact("api-key-value alice@example.com hunter2")

    assert "api-key-value" not in redacted
    assert "alice@example.com" not in redacted
    assert "hunter2" not in redacted
    assert PLACEHOLDER_API_KEY in redacted
    assert PLACEHOLDER_USERNAME in redacted
    assert PLACEHOLDER_PASSWORD in redacted


def test_from_settings_registers_extra_secrets() -> None:
    settings = Settings(extra_secrets={"ADMIN_PASSWORD": SecretStr("s3cret-value")})
    redactor = SecretRedactor.from_settings(settings)

    assert redactor.substitute("{{ADMIN_PASSWORD}}") == "s3cret-value"
    assert redactor.redact("password=s3cret-value") == "password={{ADMIN_PASSWORD}}"
    assert "ADMIN_PASSWORD" in redactor.placeholder_names


def test_placeholder_names_returns_bare_sorted_names() -> None:
    redactor = SecretRedactor({"{{TEST_PASSWORD}}": "one", "{{ADMIN_PIN}}": "two"})

    assert redactor.placeholder_names == ("ADMIN_PIN", "TEST_PASSWORD")
