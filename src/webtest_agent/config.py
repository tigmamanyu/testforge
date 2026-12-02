"""Runtime settings for webtest-agent.

Values come from the process environment, with a local ``.env`` file as the
lowest-precedence fallback. Only the keys documented in ``.env.example`` are
read; everything else in the environment is ignored.

Secrets (API key and test credentials) are held in :class:`~pydantic.SecretStr`
so they do not appear in logs or ``repr`` output.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from webtest_agent.models import validate_http_url

# Environment variable -> Settings field. Keeping this explicit means typos in
# unrelated environment variables never leak into the settings object.
_ENV_TO_FIELD: dict[str, str] = {
    "GOOGLE_API_KEY": "google_api_key",
    "GEMINI_MODEL": "gemini_model",
    "BASE_URL": "base_url",
    "TEST_USERNAME": "test_username",
    "TEST_PASSWORD": "test_password",
    "ALLOWED_HOSTS": "allowed_hosts",
    "MAX_STEPS_PER_TEST": "max_steps_per_test",
    "STEP_TIMEOUT_S": "step_timeout_s",
    "RUN_TIMEOUT_S": "run_timeout_s",
    "HEADLESS": "headless",
}
_FIELD_TO_ENV = {field: key for key, field in _ENV_TO_FIELD.items()}


class ConfigError(RuntimeError):
    """Raised when settings cannot be loaded or a required value is missing."""


def read_env_file(path: Path) -> dict[str, str]:
    """Parse a simple ``KEY=VALUE`` dotenv file.

    Supports full-line comments, blank lines, an optional ``export`` prefix,
    single- or double-quoted values and inline ``#`` comments (a ``#`` at the
    start of the value or preceded by whitespace). A literal ``#`` inside a
    password is kept when the value is quoted or not preceded by whitespace.
    """
    if not path.is_file():
        raise ConfigError(f"Env file not found: {path}")

    values: dict[str, str] = {}
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not key:
            raise ConfigError(f"{path}:{line_no}: expected KEY=VALUE, got {raw!r}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        elif value.startswith("#"):
            value = ""
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
        values[key] = value
    return values


def load_environment(env_file: Path | None = None) -> dict[str, str]:
    """Merge the dotenv file (lowest precedence) with the process environment."""
    if env_file is None:
        candidate = Path.cwd() / ".env"
        file_values = read_env_file(candidate) if candidate.is_file() else {}
    else:
        file_values = read_env_file(env_file)

    merged = dict(file_values)
    merged.update(os.environ)
    return merged


def _format_config_error(error: ValidationError) -> str:
    lines = ["Invalid configuration:"]
    for item in error.errors():
        field = str(item["loc"][0]) if item["loc"] else "<root>"
        name = _FIELD_TO_ENV.get(field, field)
        lines.append(f"  - {name}: {item['msg']}")
    return "\n".join(lines)


class Settings(BaseModel):
    """Typed view of the environment plus the documented defaults."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    google_api_key: SecretStr | None = None
    gemini_model: str | None = None
    base_url: str | None = None
    test_username: SecretStr | None = None
    test_password: SecretStr | None = None

    allowed_hosts: list[str] = Field(default_factory=list)

    max_steps_per_test: int = Field(default=25, ge=1, le=200)
    step_timeout_s: float = Field(default=15.0, gt=0, le=600)
    run_timeout_s: float = Field(default=300.0, gt=0, le=3600)
    headless: bool = False

    @field_validator(
        "google_api_key",
        "gemini_model",
        "base_url",
        "test_username",
        "test_password",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("base_url")
    @classmethod
    def _valid_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_http_url(value)

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def _split_hosts(cls, value: object) -> object:
        if value is None:
            return []
        if isinstance(value, str):
            return value.split(",")
        return value

    @field_validator("allowed_hosts")
    @classmethod
    def _normalise_hosts(cls, hosts: list[str]) -> list[str]:
        normalised: list[str] = []
        for host in hosts:
            candidate = host.strip().lower()
            if candidate and candidate not in normalised:
                normalised.append(candidate)
        return normalised

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        env_file: Path | None = None,
    ) -> Settings:
        """Build settings from the environment and an optional ``.env`` file.

        ``env`` takes the highest precedence, which keeps tests deterministic.
        """
        merged = load_environment(env_file)
        if env is not None:
            merged.update(env)

        data = {
            field: merged[key]
            for key, field in _ENV_TO_FIELD.items()
            if key in merged
        }
        try:
            return cls.model_validate(data)
        except ValidationError as error:
            raise ConfigError(_format_config_error(error)) from error

    def require_google_api_key(self) -> str:
        if self.google_api_key is None:
            raise ConfigError(
                "GOOGLE_API_KEY is not set. Copy .env.example to .env and add your "
                "Google AI Studio API key."
            )
        return self.google_api_key.get_secret_value()

    def require_gemini_model(self) -> str:
        if self.gemini_model is None:
            raise ConfigError(
                "GEMINI_MODEL is not set. Set it in .env (for example a Flash-tier model)."
            )
        return self.gemini_model

    def require_base_url(self) -> str:
        if self.base_url is None:
            raise ConfigError(
                "BASE_URL is not set. Set the application under test in .env, "
                "e.g. http://localhost:5173."
            )
        return self.base_url

    def require_test_credentials(self) -> tuple[str, str]:
        if self.test_username is None or self.test_password is None:
            raise ConfigError(
                "TEST_USERNAME and TEST_PASSWORD are not both set. Add the test account "
                "to .env; the LLM only ever sees the {{TEST_USERNAME}}/{{TEST_PASSWORD}} "
                "placeholders."
            )
        return (
            self.test_username.get_secret_value(),
            self.test_password.get_secret_value(),
        )


def get_settings(
    env: Mapping[str, str] | None = None,
    *,
    env_file: Path | None = None,
) -> Settings:
    """Load settings for the current process."""
    return Settings.from_env(env, env_file=env_file)
