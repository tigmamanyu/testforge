"""Load the application-context directory into :class:`AppContext` objects.

The application context is a small directory of Markdown documents and a
``config.yaml``::

    app.md              # what the app is, roles, accounts, hard constraints
    features.md         # one ``## `` section per feature, with stable rule IDs
    known-bugs.md       # optional (``known-issues.md`` is accepted as a fallback)
    config.yaml         # base_url, optional start_path/allowed_hosts/test_accounts

Secrets never live in these documents. Test account values must be
``{{NAME}}`` placeholders; ``${NAME}`` references in ``config.yaml`` are
expanded from the environment (or ``.env``), while ``${SECRET_*}`` is refused
for the same reason it is refused in specs.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self
from urllib.parse import urlsplit

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from webtest_agent.config import SECRET_ENV_PREFIX, load_environment
from webtest_agent.models import validate_http_url

DEFAULT_CONTEXT_DIR = Path("docs/app-context")
APP_MD = "app.md"
FEATURES_MD = "features.md"
KNOWN_BUGS_MD = "known-bugs.md"
KNOWN_BUGS_FALLBACK = "known-issues.md"
CONFIG_FILE = "config.yaml"

MAX_APP_MD_CHARS = 8000
MAX_FEATURES_MD_CHARS = 60000
MAX_FEATURE_SECTION_CHARS = 8000
MAX_KNOWN_BUGS_CHARS = 4000

RULE_ID_PATTERN = r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+$"

_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_PLACEHOLDER = re.compile(r"\{\{([^{}]+)\}\}")
_HEADING = re.compile(r"^##\s+(.*)$")
_TAGS_LINE = re.compile(r"^\s*Tags:\s*(.+)$", re.IGNORECASE)
_RULE_LINE = re.compile(
    r"^\s*[-*]\s+(?:\*\*)?"
    r"([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+)"
    r"(?:\*\*)?\s*[:—]\s*(.+?)\s*$"
)
_ID_SHAPED_ITEM = re.compile(r"^\s*[-*]\s+(?:\*\*)?([A-Za-z][A-Za-z0-9_-]*-\d+)\b")
_ACCOUNT_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_PLACEHOLDER_VALUE = re.compile(r"^\{\{[A-Z][A-Z0-9_]*\}\}$")


class ContextError(ValueError):
    """Raised when the application-context directory is missing or invalid."""


@dataclass(frozen=True, slots=True)
class RuleRef:
    """A single stable rule parsed from ``features.md``."""

    id: str
    text: str
    feature: str
    tags: tuple[str, ...]
    line: int


@dataclass(frozen=True, slots=True)
class FeatureSection:
    """One ``## `` feature section in ``features.md``."""

    title: str
    body: str
    rules: tuple[RuleRef, ...]
    tags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TestAccount:
    """A named test account whose credentials are placeholders only."""

    name: str
    username: str
    password: str


@dataclass(frozen=True, slots=True)
class AppContext:
    """The validated contents of an application-context directory."""

    root: Path
    app_md: str
    features: tuple[FeatureSection, ...]
    known_bugs: str | None
    base_url: str
    start_path: str | None
    allowed_hosts: tuple[str, ...]
    accounts: tuple[TestAccount, ...]

    @property
    def rules(self) -> dict[str, RuleRef]:
        """Return every rule keyed by ID, in ``features.md`` order."""
        return {
            rule.id: rule
            for feature in self.features
            for rule in feature.rules
        }

    def rule(self, rule_id: str) -> RuleRef:
        """Return the rule with ``rule_id`` or raise :class:`ContextError`."""
        try:
            return self.rules[rule_id]
        except KeyError:
            raise ContextError(f"Unknown rule id {rule_id!r}") from None

    def feature_for(self, rule_id: str) -> FeatureSection | None:
        """Return the feature section that owns ``rule_id``, if any."""
        for feature in self.features:
            if any(rule.id == rule_id for rule in feature.rules):
                return feature
        return None

    @property
    def test_data(self) -> dict[str, str]:
        """Return flat ``<account>_username`` / ``<account>_password`` keys."""
        data: dict[str, str] = {}
        for account in self.accounts:
            data[f"{account.name}_username"] = account.username
            data[f"{account.name}_password"] = account.password
        return data


def parse_features(
    text: str, *, source: str = FEATURES_MD
) -> tuple[FeatureSection, ...]:
    """Parse ``features.md`` into sections and validated rule references.

    Only ``## `` headings start features. List items that look like a rule ID
    but do not match the ``- RULE-1: text`` form are errors so typos fail loudly
    instead of silently becoming prose.
    """
    sections: list[FeatureSection] = []
    seen_rules: dict[str, int] = {}

    title: str | None = None
    body_lines: list[str] = []
    tags: list[str] = []
    pending_rules: list[tuple[str, str, int]] = []

    def finish_section() -> None:
        if title is None:
            return
        while body_lines and not body_lines[-1].strip():
            body_lines.pop()
        body = "\n".join(body_lines)
        if len(body) > MAX_FEATURE_SECTION_CHARS:
            raise ContextError(
                f"{source}: feature section {title!r} body is {len(body)} "
                f"characters, exceeding the {MAX_FEATURE_SECTION_CHARS}-character limit"
            )
        section_tags = tuple(tags)
        rules = tuple(
            RuleRef(
                id=rule_id,
                text=rule_text,
                feature=title,
                tags=section_tags,
                line=line_no,
            )
            for rule_id, rule_text, line_no in pending_rules
        )
        sections.append(
            FeatureSection(
                title=title,
                body=body,
                rules=rules,
                tags=section_tags,
            )
        )

    for line_no, line in enumerate(text.splitlines(), start=1):
        heading = _HEADING.match(line)
        if heading:
            finish_section()
            title = heading.group(1).strip()
            body_lines = []
            tags = []
            pending_rules = []
            continue

        rule_match = _RULE_LINE.match(line)
        if rule_match:
            rule_id, rule_text = rule_match.group(1), rule_match.group(2)
            if title is None:
                raise ContextError(
                    f"{source}: line {line_no}: rule {rule_id} appears outside "
                    "any '## ' feature section"
                )
            if rule_id in seen_rules:
                raise ContextError(
                    f"{source}: duplicate rule id {rule_id} "
                    f"(lines {seen_rules[rule_id]} and {line_no})"
                )
            seen_rules[rule_id] = line_no
            pending_rules.append((rule_id, rule_text, line_no))
            body_lines.append(line)
            continue

        id_shaped = _ID_SHAPED_ITEM.match(line)
        if id_shaped:
            raise ContextError(
                f"{source}: line {line_no}: malformed rule "
                f"{id_shaped.group(1)!r}; expected '- RULE-1: text'"
            )

        if title is not None:
            tags_match = _TAGS_LINE.match(line)
            if tags_match:
                for raw_tag in tags_match.group(1).split(","):
                    tag = raw_tag.strip().lower()
                    if tag and tag not in tags:
                        tags.append(tag)
            body_lines.append(line)

    finish_section()
    return tuple(sections)


class _MissingEnvVar(Exception):
    """Internal marker for an unset ``${NAME}`` reference."""


class _ForbiddenSecretReference(Exception):
    """Internal marker for a ``${SECRET_*}`` reference in config."""


class _AccountConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    username: str
    password: str

    @field_validator("username", "password")
    @classmethod
    def _must_be_placeholder(cls, value: str) -> str:
        if not _PLACEHOLDER_VALUE.fullmatch(value):
            raise ValueError(
                "must be a {{NAME}} placeholder; put the real value in .env "
                "as SECRET_<NAME>"
            )
        return value


class _ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    base_url: str
    start_path: str | None = None
    allowed_hosts: list[str] = Field(default_factory=list)
    test_accounts: dict[str, _AccountConfig] = Field(default_factory=dict)

    @field_validator("base_url")
    @classmethod
    def _valid_base_url(cls, value: str) -> str:
        return validate_http_url(value)

    @field_validator("start_path")
    @classmethod
    def _valid_start_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        candidate = value.strip()
        if not candidate:
            return None
        if candidate.startswith("//"):
            raise ValueError(
                "must be a site-relative path such as /login or an absolute http(s) URL"
            )
        if candidate.startswith("/"):
            return candidate
        return validate_http_url(candidate)

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def _blank_hosts(cls, value: object) -> object:
        if value is None:
            return []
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

    @field_validator("test_accounts", mode="before")
    @classmethod
    def _valid_account_names(cls, value: object) -> object:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("must be a mapping of account name to username/password")
        for name in value:
            if not isinstance(name, str) or not _ACCOUNT_NAME.fullmatch(name):
                raise ValueError(
                    f"invalid account name {name!r}; must match ^[a-z][a-z0-9_]*$"
                )
        return value

    @model_validator(mode="after")
    def _default_allowed_hosts(self) -> Self:
        if not self.allowed_hosts:
            self.allowed_hosts = [urlsplit(self.base_url).netloc.lower()]
        return self


def load_app_context(
    path: Path | str = DEFAULT_CONTEXT_DIR,
    *,
    env: Mapping[str, str] | None = None,
    known_placeholders: Collection[str] | None = None,
) -> AppContext:
    """Read and validate an application-context directory.

    ``env`` replaces the process environment and ``.env`` (tests pass a small
    mapping); ``None`` means :func:`webtest_agent.config.load_environment`.
    ``known_placeholders=None`` skips ``{{NAME}}`` validation; the CLI passes
    the redactor's placeholder names.
    """
    root = Path(path)
    app_path = root / APP_MD
    features_path = root / FEATURES_MD
    config_path = root / CONFIG_FILE

    app_md = _read_required(app_path)
    _check_cap(app_md, app_path, MAX_APP_MD_CHARS)
    features_text = _read_required(features_path)
    _check_cap(features_text, features_path, MAX_FEATURES_MD_CHARS)
    features = parse_features(features_text, source=str(features_path))

    known_bugs_text, known_bugs_path = _read_known_bugs(root)
    if known_bugs_text is not None and known_bugs_path is not None:
        _check_cap(known_bugs_text, known_bugs_path, MAX_KNOWN_BUGS_CHARS)

    environment = load_environment() if env is None else env
    config_raw = _load_config_raw(config_path, root, environment)

    if known_placeholders is not None:
        _validate_context_placeholders(
            root=root,
            app_md=app_md,
            app_source=str(app_path),
            features_text=features_text,
            features_source=str(features_path),
            known_bugs_text=known_bugs_text,
            known_bugs_source=str(known_bugs_path) if known_bugs_path else None,
            config_raw=config_raw,
            config_source=str(config_path),
            known=set(known_placeholders),
        )

    config = _validate_config(config_raw, root)
    accounts = tuple(
        TestAccount(name=name, username=account.username, password=account.password)
        for name, account in config.test_accounts.items()
    )
    return AppContext(
        root=root,
        app_md=app_md,
        features=features,
        known_bugs=known_bugs_text,
        base_url=config.base_url,
        start_path=config.start_path,
        allowed_hosts=tuple(config.allowed_hosts),
        accounts=accounts,
    )


def _read_required(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise ContextError(f"App context file not found: {path}") from error
    except OSError as error:
        raise ContextError(f"Could not read app context file {path}: {error}") from error


def _read_known_bugs(root: Path) -> tuple[str | None, Path | None]:
    primary = root / KNOWN_BUGS_MD
    fallback = root / KNOWN_BUGS_FALLBACK
    if primary.is_file():
        chosen = primary
    elif fallback.is_file():
        chosen = fallback
    else:
        return None, None
    try:
        return chosen.read_text(encoding="utf-8"), chosen
    except OSError as error:
        raise ContextError(f"Could not read app context file {chosen}: {error}") from error


def _check_cap(text: str, path: Path, cap: int) -> None:
    size = len(text)
    if size > cap:
        raise ContextError(
            f"App context file {path} is {size} characters, exceeding the "
            f"{cap}-character limit"
        )


def _expand_env(value: Any, env: Mapping[str, str], *, path: str) -> Any:
    """Recursively substitute ``${NAME}`` references in string values."""
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name.startswith(SECRET_ENV_PREFIX):
                location = path or "<root>"
                placeholder = "{{" + name[len(SECRET_ENV_PREFIX) :] + "}}"
                raise _ForbiddenSecretReference(
                    f"{location}: ${{{name}}} would inline a secret into the app "
                    f"context config; use {placeholder} instead"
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


def _load_config_raw(
    path: Path, root: Path, env: Mapping[str, str]
) -> dict[str, Any]:
    text = _read_required(path)
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ContextError(
            f"Invalid app context {root}: {path.name}: invalid YAML:\n{error}"
        ) from error
    if raw is None:
        raise ContextError(
            f"Invalid app context {root}: {path.name} is empty; "
            "expected a YAML mapping"
        )
    if not isinstance(raw, dict):
        raise ContextError(
            f"Invalid app context {root}: {path.name} must be a YAML mapping, "
            f"got {type(raw).__name__}"
        )
    try:
        return _expand_env(raw, env, path="")
    except _MissingEnvVar as error:
        raise ContextError(
            f"Invalid app context {root}: {path.name}: {error}"
        ) from error
    except _ForbiddenSecretReference as error:
        raise ContextError(
            f"Invalid app context {root}: {path.name}: {error}"
        ) from error


def _validate_context_placeholders(
    *,
    root: Path,
    app_md: str,
    app_source: str,
    features_text: str,
    features_source: str,
    known_bugs_text: str | None,
    known_bugs_source: str | None,
    config_raw: Any,
    config_source: str,
    known: set[str],
) -> None:
    unknown: list[tuple[str, str]] = []
    for source, text in ((app_source, app_md), (features_source, features_text)):
        _collect_text_placeholders(text, known=known, source=source, unknown=unknown)
    if known_bugs_text is not None and known_bugs_source is not None:
        _collect_text_placeholders(
            known_bugs_text,
            known=known,
            source=known_bugs_source,
            unknown=unknown,
        )
    _collect_value_placeholders(
        config_raw, known=known, source=config_source, unknown=unknown
    )
    if not unknown:
        return

    lines = [f"Invalid app context {root}:"]
    for source, placeholder in unknown:
        name = placeholder[2:-2]
        lines.append(
            f"  - {source}: unknown placeholder {placeholder}; "
            f"add SECRET_{name} to .env or use a literal value"
        )
    raise ContextError("\n".join(lines))


def _collect_text_placeholders(
    text: str,
    *,
    known: set[str],
    source: str,
    unknown: list[tuple[str, str]],
) -> None:
    for match in _PLACEHOLDER.finditer(text):
        if match.group(1) not in known:
            unknown.append((source, match.group(0)))


def _collect_value_placeholders(
    value: Any,
    *,
    known: set[str],
    source: str,
    unknown: list[tuple[str, str]],
) -> None:
    if isinstance(value, str):
        _collect_text_placeholders(value, known=known, source=source, unknown=unknown)
        return
    if isinstance(value, dict):
        for item in value.values():
            _collect_value_placeholders(item, known=known, source=source, unknown=unknown)
        return
    if isinstance(value, list):
        for item in value:
            _collect_value_placeholders(item, known=known, source=source, unknown=unknown)


def _validate_config(raw: dict[str, Any], root: Path) -> _ConfigModel:
    try:
        return _ConfigModel.model_validate(raw)
    except ValidationError as error:
        lines: list[str] = []
        for item in error.errors():
            location = ".".join(str(part) for part in item["loc"]) or "<root>"
            message = item["msg"].removeprefix("Value error, ")
            separator = " " if message[:1].islower() else ": "
            lines.append(
                f"Invalid app context {root}: {CONFIG_FILE}: "
                f"{location}{separator}{message}"
            )
        raise ContextError("\n".join(lines)) from error
