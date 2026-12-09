"""Unit tests for environment/dotenv settings loading."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from webtest_agent.config import (
    SECRET_ENV_PREFIX,
    ConfigError,
    Settings,
    read_env_file,
)

ENV_KEYS = (
    "GOOGLE_API_KEY",
    "GEMINI_MODEL",
    "BASE_URL",
    "TEST_USERNAME",
    "TEST_PASSWORD",
    "ALLOWED_HOSTS",
    "MAX_STEPS_PER_TEST",
    "STEP_TIMEOUT_S",
    "RUN_TIMEOUT_S",
    "HEADLESS",
)


@pytest.fixture
def isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run in an empty directory with no webtest-agent env vars set."""
    monkeypatch.chdir(tmp_path)
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key in [name for name in os.environ if name.startswith(SECRET_ENV_PREFIX)]:
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def write_env(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    return path


def test_defaults_are_applied_when_nothing_is_set(isolated_cwd: Path) -> None:
    settings = Settings.from_env(env={})

    assert settings.google_api_key is None
    assert settings.gemini_model is None
    assert settings.base_url is None
    assert settings.extra_secrets == {}
    assert settings.allowed_hosts == []
    assert settings.max_steps_per_test == 25
    assert settings.step_timeout_s == 15.0
    assert settings.run_timeout_s == 300.0
    assert settings.headless is False


def test_dotenv_file_is_loaded_and_parsed(isolated_cwd: Path) -> None:
    write_env(
        isolated_cwd / ".env",
        "\n".join(
            [
                "# local config",
                "export GOOGLE_API_KEY=key-from-file",
                "GEMINI_MODEL=gemini-test",
                "BASE_URL=http://localhost:5173",
                "TEST_USERNAME=user@example.com",
                'TEST_PASSWORD="p@ss=word#1"',
                "ALLOWED_HOSTS=LocalHost, staging.example.com, localhost",
                "MAX_STEPS_PER_TEST=40",
                "STEP_TIMEOUT_S=2.5",
                "RUN_TIMEOUT_S=90",
                "HEADLESS=yes",
                "",
            ]
        ),
    )

    settings = Settings.from_env(env={})

    assert settings.require_google_api_key() == "key-from-file"
    assert settings.require_gemini_model() == "gemini-test"
    assert settings.require_base_url() == "http://localhost:5173"
    assert settings.require_test_credentials() == ("user@example.com", "p@ss=word#1")
    assert settings.allowed_hosts == ["localhost", "staging.example.com"]
    assert settings.max_steps_per_test == 40
    assert settings.step_timeout_s == 2.5
    assert settings.run_timeout_s == 90.0
    assert settings.headless is True


def test_process_environment_overrides_dotenv(
    isolated_cwd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_env(isolated_cwd / ".env", "BASE_URL=http://localhost:5173\n")
    monkeypatch.setenv("BASE_URL", "http://staging.example.com")

    settings = Settings.from_env(env={})

    assert settings.require_base_url() == "http://staging.example.com"


def test_explicit_env_overrides_process_and_dotenv(
    isolated_cwd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_env(isolated_cwd / ".env", "GEMINI_MODEL=from-file\n")
    monkeypatch.setenv("GEMINI_MODEL", "from-process")

    settings = Settings.from_env(env={"GEMINI_MODEL": "from-test"})

    assert settings.require_gemini_model() == "from-test"


def test_blank_values_become_none(isolated_cwd: Path) -> None:
    settings = Settings.from_env(
        env={
            "GOOGLE_API_KEY": "   ",
            "GEMINI_MODEL": "",
            "BASE_URL": "",
            "TEST_USERNAME": "",
            "TEST_PASSWORD": "",
            "ALLOWED_HOSTS": "",
        }
    )

    assert settings.google_api_key is None
    assert settings.gemini_model is None
    assert settings.base_url is None
    assert settings.test_username is None
    assert settings.test_password is None
    assert settings.allowed_hosts == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("true", True),
        ("1", True),
        ("yes", True),
        ("on", True),
        ("false", False),
        ("0", False),
        ("no", False),
        ("off", False),
    ],
)
def test_boolean_parsing(isolated_cwd: Path, value: str, expected: bool) -> None:
    settings = Settings.from_env(env={"HEADLESS": value})

    assert settings.headless is expected


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("MAX_STEPS_PER_TEST", "0"),
        ("MAX_STEPS_PER_TEST", "500"),
        ("STEP_TIMEOUT_S", "0"),
        ("RUN_TIMEOUT_S", "nope"),
    ],
)
def test_invalid_limits_raise_a_readable_config_error(
    isolated_cwd: Path, key: str, value: str
) -> None:
    with pytest.raises(ConfigError) as excinfo:
        Settings.from_env(env={key: value})

    assert key in str(excinfo.value)


def test_invalid_base_url_raises_a_readable_config_error(isolated_cwd: Path) -> None:
    with pytest.raises(ConfigError) as excinfo:
        Settings.from_env(env={"BASE_URL": "localhost:5173"})

    assert "BASE_URL" in str(excinfo.value)
    assert "http(s)" in str(excinfo.value)


def test_inline_comments_are_not_part_of_the_value(isolated_cwd: Path) -> None:
    path = write_env(
        isolated_cwd / ".env",
        "ALLOWED_HOSTS=   # comma-separated hosts\n"
        "BASE_URL=http://localhost:5173  # local app\n"
        "TEST_PASSWORD=abc#123\n"
        'TEST_USERNAME="user #1"\n',
    )

    values = read_env_file(path)

    assert values["ALLOWED_HOSTS"] == ""
    assert values["BASE_URL"] == "http://localhost:5173"
    assert values["TEST_PASSWORD"] == "abc#123"
    assert values["TEST_USERNAME"] == "user #1"


def test_malformed_dotenv_line_reports_the_line_number(isolated_cwd: Path) -> None:
    path = write_env(isolated_cwd / ".env", "GOOD=value\nnot-a-pair\n")

    with pytest.raises(ConfigError) as excinfo:
        read_env_file(path)

    assert ":2:" in str(excinfo.value)
    assert "KEY=VALUE" in str(excinfo.value)


def test_missing_explicit_dotenv_file_is_an_error(isolated_cwd: Path) -> None:
    with pytest.raises(ConfigError, match="Env file not found"):
        Settings.from_env(env={}, env_file=isolated_cwd / "missing.env")


def test_secrets_are_masked_in_repr_and_json(isolated_cwd: Path) -> None:
    settings = Settings.from_env(
        env={
            "GOOGLE_API_KEY": "super-secret-key",
            "TEST_USERNAME": "user@example.com",
            "TEST_PASSWORD": "hunter2",
        }
    )

    assert "super-secret-key" not in repr(settings)
    assert "hunter2" not in repr(settings)
    assert "super-secret-key" not in settings.model_dump_json()
    assert "hunter2" not in settings.model_dump_json()


def test_secret_keys_populate_extra_secrets(isolated_cwd: Path) -> None:
    settings = Settings.from_env(
        env={"SECRET_ADMIN_PASSWORD": "s3cret-value", "SECRET_REGISTRATION_PIN": "4821"}
    )

    assert set(settings.extra_secrets) == {"ADMIN_PASSWORD", "REGISTRATION_PIN"}
    assert (
        settings.extra_secrets["ADMIN_PASSWORD"].get_secret_value() == "s3cret-value"
    )


def test_secret_keys_are_read_from_the_dotenv_file(isolated_cwd: Path) -> None:
    write_env(isolated_cwd / ".env", "SECRET_REGISTRATION_PIN=4821\n")

    settings = Settings.from_env(env={})

    assert (
        settings.extra_secrets["REGISTRATION_PIN"].get_secret_value() == "4821"
    )


def test_secret_names_are_normalised_to_uppercase(isolated_cwd: Path) -> None:
    settings = Settings.from_env(env={"SECRET_admin_password": "s3cret-value"})

    assert (
        settings.extra_secrets["ADMIN_PASSWORD"].get_secret_value() == "s3cret-value"
    )


def test_empty_secret_values_are_skipped(isolated_cwd: Path) -> None:
    settings = Settings.from_env(env={"SECRET_ADMIN_PASSWORD": "   "})

    assert settings.extra_secrets == {}


@pytest.mark.parametrize(
    "env",
    [
        {"SECRET_1BAD": "value"},
        {"SECRET_": "value"},
        {"SECRET_TEST_PASSWORD": "value"},
        {"SECRET_GOOGLE_API_KEY": "value"},
        {"SECRET_FOO": "one", "SECRET_Foo": "two"},
    ],
)
def test_invalid_secret_keys_raise_a_readable_config_error(
    isolated_cwd: Path, env: dict[str, str]
) -> None:
    with pytest.raises(ConfigError) as excinfo:
        Settings.from_env(env=env)

    message = str(excinfo.value)
    assert any(key in message for key in env)
    assert "value" not in message


def test_extra_secret_values_are_masked_in_repr_and_json(isolated_cwd: Path) -> None:
    settings = Settings.from_env(env={"SECRET_ADMIN_PASSWORD": "super-secret-value"})

    assert "super-secret-value" not in repr(settings)
    assert "super-secret-value" not in settings.model_dump_json()


def test_require_helpers_explain_missing_values(isolated_cwd: Path) -> None:
    settings = Settings.from_env(env={})

    with pytest.raises(ConfigError, match="GOOGLE_API_KEY"):
        settings.require_google_api_key()
    with pytest.raises(ConfigError, match="GEMINI_MODEL"):
        settings.require_gemini_model()
    with pytest.raises(ConfigError, match="BASE_URL"):
        settings.require_base_url()
    with pytest.raises(ConfigError, match="TEST_USERNAME"):
        settings.require_test_credentials()
