"""Load and validate story specs (YAML) into :class:`Story` models.

A spec may reference environment variables with ``${NAME}``; those are
resolved before validation. Secret placeholders use a different syntax
(``{{NAME}}``) and are deliberately left untouched so secrets never reach the
LLM or the logs. ``SECRET_*`` environment variables are referenced only as
``{{NAME}}``; a ``${SECRET_NAME}`` reference is refused because it would inline
the real value into the parsed story.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from webtest_agent.config import SECRET_ENV_PREFIX, load_environment
from webtest_agent.models import Story, format_validation_error

_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_PLACEHOLDER = re.compile(r"\{\{([^{}]+)\}\}")


class SpecError(ValueError):
    """Raised when a spec file is missing, malformed or invalid."""


class _MissingEnvVar(Exception):
    """Internal marker for an unset ``${NAME}`` reference."""


class _ForbiddenSecretReference(Exception):
    """Internal marker for a ``${SECRET_*}`` reference in a spec."""


def load_spec(
    path: Path,
    *,
    env: Mapping[str, str] | None = None,
    known_placeholders: Collection[str] | None = None,
) -> Story:
    """Read, substitute and validate a spec file.

    ``env`` overrides the process environment and the local ``.env`` file; it
    exists mainly so tests never depend on the developer's machine.

    ``known_placeholders`` enables validation of ``{{NAME}}`` references. When
    it is ``None`` validation is skipped, which keeps library callers and
    existing tests backward compatible. The CLI passes the redactor's names so
    a typo fails with a clear message instead of being typed literally.
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise SpecError(f"Spec file not found: {path}") from error
    except OSError as error:
        raise SpecError(f"Could not read spec file {path}: {error}") from error
    return load_spec_text(
        text,
        source=str(path),
        env=env,
        known_placeholders=known_placeholders,
    )


def load_spec_text(
    text: str,
    *,
    source: str = "<string>",
    env: Mapping[str, str] | None = None,
    known_placeholders: Collection[str] | None = None,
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
    except _ForbiddenSecretReference as error:
        raise SpecError(f"Invalid spec {source}: {error}") from error

    if known_placeholders is not None:
        _validate_placeholders(
            resolved,
            known=set(known_placeholders),
            source=source,
            path="",
        )

    try:
        return Story.model_validate(resolved)
    except ValidationError as error:
        raise SpecError(format_validation_error(error, source=f"spec {source}")) from error


def _expand_env(value: Any, env: Mapping[str, str], *, path: str) -> Any:
    """Recursively substitute ``${NAME}`` references in string values."""
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name.startswith(SECRET_ENV_PREFIX):
                location = path or "<root>"
                placeholder = "{{" + name[len(SECRET_ENV_PREFIX) :] + "}}"
                raise _ForbiddenSecretReference(
                    f"{location}: ${{{name}}} would inline a secret into the spec; "
                    f"use {placeholder} instead"
                )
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


def _validate_placeholders(
    value: Any,
    *,
    known: set[str],
    source: str,
    path: str,
) -> None:
    """Fail when a string value references an unconfigured ``{{NAME}}``."""
    unknown: list[tuple[str, str]] = []
    _collect_unknown_placeholders(value, known=known, path=path, unknown=unknown)
    if not unknown:
        return

    lines = [f"Invalid spec {source}:"]
    for location, placeholder in unknown:
        name = placeholder[2:-2]
        lines.append(
            f"  - {location}: unknown placeholder {placeholder}; "
            f"add SECRET_{name} to .env or use a literal value"
        )
    raise SpecError("\n".join(lines))


def _collect_unknown_placeholders(
    value: Any,
    *,
    known: set[str],
    path: str,
    unknown: list[tuple[str, str]],
) -> None:
    if isinstance(value, str):
        for match in _PLACEHOLDER.finditer(value):
            if match.group(1) not in known:
                unknown.append((path or "<root>", match.group(0)))
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _collect_unknown_placeholders(
                item,
                known=known,
                path=f"{path}.{key}" if path else str(key),
                unknown=unknown,
            )
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _collect_unknown_placeholders(
                item,
                known=known,
                path=f"{path}[{index}]",
                unknown=unknown,
            )
