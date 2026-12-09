"""Secret placeholders, substitution and redaction (M4).

The agent never receives a real credential. Prompts and page observations only
contain placeholders such as ``{{TEST_PASSWORD}}`` or ``{{ADMIN_PASSWORD}}``;
browser tools substitute the real value immediately before typing it, and every
value that leaves the safety layer passes through
:meth:`SecretRedactor.redact` first.

Redaction is deliberately deterministic:

* known secrets are replaced with their placeholder, longest value first, so a
  secret that contains another secret cannot leave a fragment behind;
* URL-encoded forms are masked too, because credentials often end up in query
  strings;
* placeholders already present in the text are protected, so a secret value
  that happens to look like a placeholder name is not mangled;
* a small set of well-known credential shapes (Google API keys, ``sk-`` keys,
  bearer tokens and ``password=`` style query parameters) is masked even when
  the value was not configured, as defence in depth.

Nothing in this module talks to the LLM or the browser; it is pure text handling
so it can be tested without either.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import quote, quote_plus

if TYPE_CHECKING:
    from webtest_agent.config import Settings

PLACEHOLDER_USERNAME: Final = "{{TEST_USERNAME}}"
PLACEHOLDER_PASSWORD: Final = "{{TEST_PASSWORD}}"
PLACEHOLDER_API_KEY: Final = "{{GOOGLE_API_KEY}}"

# A redaction pattern is a compiled regex plus its replacement template. The
# replacement may use backreferences (e.g. keep the "Bearer " prefix).
RedactionPattern = tuple[re.Pattern[str], str]

# Well-known credential shapes. These are intentionally narrow: masking every
# "password:" in page prose would destroy useful observations.
DEFAULT_REDACTION_PATTERNS: Final[tuple[RedactionPattern, ...]] = (
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), PLACEHOLDER_API_KEY),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "{{API_KEY}}"),
    (
        re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{12,}"),
        r"\1***",
    ),
    (
        re.compile(
            r"(?i)([?&](?:password|passwd|pwd|token|api[_-]?key)=)(?!\{\{)[^&#\s]+"
        ),
        r"\1***",
    ),
)

_PROTECTION_TOKEN = "\x00secret-placeholder-{index}\x00"


class SecretLeakError(RuntimeError):
    """Raised when text still contains a known secret after redaction."""


def _secret_value(value: object) -> str:
    """Unwrap a plain string or a Pydantic ``SecretStr``."""
    if isinstance(value, str):
        return value
    getter = getattr(value, "get_secret_value", None)
    if callable(getter):
        return str(getter())
    return str(value)


def _secret_variants(value: str) -> tuple[str, ...]:
    """Return the raw and URL-encoded forms of ``value``, de-duplicated."""
    variants = (value, quote(value, safe=""), quote_plus(value, safe=""))
    return tuple(dict.fromkeys(item for item in variants if item))


class SecretRedactor:
    """Substitute placeholders into tool arguments and mask secrets everywhere else.

    ``secrets`` maps placeholders to their real values. An empty mapping is
    still useful because the default credential-shape patterns are active.
    """

    def __init__(
        self,
        secrets: Mapping[str, object] | None = None,
        *,
        patterns: Sequence[RedactionPattern] | None = None,
    ) -> None:
        self._secrets: dict[str, str] = {}
        for placeholder, value in (secrets or {}).items():
            secret = _secret_value(value)
            if secret:
                self._secrets[placeholder] = secret

        # A flat (variant, placeholder) list sorted longest-first prevents a
        # short secret from being masked inside a longer one.
        variants: dict[str, str] = {}
        for placeholder, value in self._secrets.items():
            for variant in _secret_variants(value):
                variants.setdefault(variant, placeholder)
        self._variants: tuple[tuple[str, str], ...] = tuple(
            sorted(variants.items(), key=lambda item: len(item[0]), reverse=True)
        )
        self._patterns: tuple[RedactionPattern, ...] = tuple(
            DEFAULT_REDACTION_PATTERNS if patterns is None else patterns
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> SecretRedactor:
        """Build a redactor from the credentials held by :class:`Settings`."""
        secrets: dict[str, str] = {}
        if settings.test_username is not None:
            secrets[PLACEHOLDER_USERNAME] = settings.test_username.get_secret_value()
        if settings.test_password is not None:
            secrets[PLACEHOLDER_PASSWORD] = settings.test_password.get_secret_value()
        if settings.google_api_key is not None:
            secrets[PLACEHOLDER_API_KEY] = settings.google_api_key.get_secret_value()
        for name, value in settings.extra_secrets.items():
            secrets["{{" + name + "}}"] = value.get_secret_value()
        return cls(secrets)

    @property
    def placeholders(self) -> tuple[str, ...]:
        """The configured placeholders, sorted for stable display."""
        return tuple(sorted(self._secrets))

    @property
    def placeholder_names(self) -> tuple[str, ...]:
        """The bare names of the configured ``{{NAME}}`` placeholders."""
        return tuple(sorted(name[2:-2] for name in self._secrets))

    def substitute(self, text: str) -> str:
        """Replace known placeholders in ``text`` with their real values.

        This is the only operation that exposes a secret. Call it as late as
        possible, ideally immediately before a browser tool uses the value.
        """
        result = text
        for placeholder, value in self._secrets.items():
            result = result.replace(placeholder, value)
        return result

    def redact(self, text: str) -> str:
        """Mask every known or recognisable secret in ``text``."""
        result, protected = self._protect_placeholders(text)
        for value, placeholder in self._variants:
            result = result.replace(value, placeholder)
        for pattern, replacement in self._patterns:
            result = pattern.sub(replacement, result)
        return self._restore_placeholders(result, protected)

    def contains_secret(self, text: str) -> bool:
        """Return whether ``text`` still contains a known or recognisable secret."""
        result, _ = self._protect_placeholders(text)
        if any(value in result for value, _ in self._variants):
            return True
        return any(pattern.search(result) is not None for pattern, _ in self._patterns)

    def assert_redacted(self, text: str, *, context: str = "text") -> str:
        """Return ``text`` or raise :class:`SecretLeakError`.

        Use this at logging/tracing boundaries in tests and in the harness.
        """
        if self.contains_secret(text):
            raise SecretLeakError(
                f"refusing to emit {context}: it still contains a secret after redaction"
            )
        return text

    def redact_data(self, value: Any) -> Any:
        """Recursively redact strings inside JSON-like data."""
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, Mapping):
            return {
                self.redact(key) if isinstance(key, str) else key: self.redact_data(item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple, set, frozenset)):
            return [self.redact_data(item) for item in value]
        return value

    def substitute_data(self, value: Any) -> Any:
        """Recursively substitute placeholders inside JSON-like data values."""
        if isinstance(value, str):
            return self.substitute(value)
        if isinstance(value, Mapping):
            return {key: self.substitute_data(item) for key, item in value.items()}
        if isinstance(value, (list, tuple, set, frozenset)):
            return [self.substitute_data(item) for item in value]
        return value

    def _protect_placeholders(self, text: str) -> tuple[str, dict[str, str]]:
        """Temporarily swap placeholders for tokens that no secret can match."""
        result = text
        protected: dict[str, str] = {}
        for index, placeholder in enumerate(self._secrets):
            if placeholder not in result:
                continue
            token = _PROTECTION_TOKEN.format(index=index)
            result = result.replace(placeholder, token)
            protected[token] = placeholder
        return result, protected

    @staticmethod
    def _restore_placeholders(text: str, protected: Mapping[str, str]) -> str:
        result = text
        for token, placeholder in protected.items():
            result = result.replace(token, placeholder)
        return result


def redact_text(text: str, secrets: Mapping[str, object] | None = None) -> str:
    """Convenience helper for one-off redaction of a string."""
    return SecretRedactor(secrets).redact(text)
