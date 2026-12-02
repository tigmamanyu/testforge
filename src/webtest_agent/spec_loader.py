"""Load and validate story specs (YAML) into :class:`Story` models.

A spec may reference environment variables with ``${NAME}``; those are
resolved before validation. Test-data placeholders use a different syntax
(``{{TEST_USERNAME}}``) and are deliberately left untouched so secrets never
reach the LLM or the logs.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from webtest_agent.config import load_environment
from webtest_agent.models import Story, format_validation_error

_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class SpecError(ValueError):
    """Raised when a spec file is missing, malformed or invalid."""


class _MissingEnvVar(Exception):
    """Internal marker for an unset ``${NAME}`` reference."""


def load_spec(path: Path, *, env: Mapping[str, str] | None = None) -> Story:
    """Read, substitute and validate a spec file.

    ``env`` overrides the process environment and the local ``.env`` file; it
    exists mainly so tests never depend on the developer's machine.
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise SpecError(f"Spec file not found: {path}") from error
    except OSError as error:
        raise SpecError(f"Could not read spec file {path}: {error}") from error
    return load_spec_text(text, source=str(path), env=env)


def load_spec_text(
    text: str,
    *,
    source: str = "<string>",
    env: Mapping[str, str] | None = None,
) -> Story:
    """Validate a spec from an in-memory YAML document."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise SpecError(f"Invalid YAML in {source}:\n{error}") from error

    if raw is None:
        raise SpecError(f"Spec {source} is empty; expected a YAML mapping")
    if not isinstance(raw, dict):
        raise SpecError(
            f"Spec {source} must be a YAML mapping, got {type(raw).__name__}"
        )

    environment = load_environment() if env is None else env
    try:
        resolved = _expand_env(raw, environment, path="")
    except _MissingEnvVar as error:
        raise SpecError(f"Invalid spec {source}: {error}") from error

    try:
        return Story.model_validate(resolved)
    except ValidationError as error:
        raise SpecError(format_validation_error(error, source=f"spec {source}")) from error


def _expand_env(value: Any, env: Mapping[str, str], *, path: str) -> Any:
    """Recursively substitute ``${NAME}`` references in string values."""
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if not env.get(name):
                location = path or "<root>"
                raise _MissingEnvVar(
                    f"{location}: environment variable '{name}' is not set "
                    f"(referenced as ${{{name}}})"
                )
            return env[name]

        return _ENV_REFERENCE.sub(replace, value)

    if isinstance(value, dict):
        return {
            key: _expand_env(
                item,
                env,
                path=f"{path}.{key}" if path else str(key),
            )
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [
            _expand_env(item, env, path=f"{path}[{index}]")
            for index, item in enumerate(value)
        ]

    return value
