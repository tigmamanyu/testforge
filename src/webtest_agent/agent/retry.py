"""Classification of transient model-provider errors for the agent loop (M5).

Gemini occasionally answers with a temporary failure - most commonly
``503 UNAVAILABLE`` ("this model is currently experiencing high demand") or
``429 RESOURCE_EXHAUSTED``. Those are infrastructure blips, not a broken test
case, so the loop retries the same step with a short backoff instead of
abandoning the attempt and letting the harness restart the whole case.

Permanent failures (bad API key, unknown model, malformed request) must fail
immediately: retrying them only wastes the run budget. Classification works
without importing a provider SDK, so this module stays dependency-light and is
pure enough to unit-test. Google's ``api_core`` exceptions expose ``code`` and
``status``; LangChain usually wraps them, so the cause chain is inspected too.
"""

from __future__ import annotations

import re
from typing import Any, Final

# HTTP status codes worth another attempt. 408/425 are request timeouts,
# 429 is rate limiting, and 5xx are provider-side outages.
TRANSIENT_STATUS_CODES: Final[frozenset[int]] = frozenset({408, 425, 429, 500, 502, 503, 504})

# google.api_core / gRPC status names that are transient by definition.
TRANSIENT_STATUS_NAMES: Final[frozenset[str]] = frozenset(
    {
        "UNAVAILABLE",
        "RESOURCE_EXHAUSTED",
        "INTERNAL",
        "DEADLINE_EXCEEDED",
        "ABORTED",
        "OVERLOADED",
    }
)

# Exception class names that always describe a transport-level blip. Matching
# by name keeps httpx/requests/google out of the import graph.
TRANSIENT_EXCEPTION_NAMES: Final[frozenset[str]] = frozenset(
    {
        "TimeoutError",
        "TimeoutException",
        "ReadTimeout",
        "WriteTimeout",
        "ConnectTimeout",
        "PoolTimeout",
        "TransportError",
        "RemoteProtocolError",
        "ConnectionError",
        "ConnectionResetError",
        "APIConnectionError",
        "ServiceUnavailable",
        "TooManyRequests",
        "ResourceExhausted",
        "DeadlineExceeded",
        "InternalServerError",
    }
)

_TRANSIENT_TEXT: Final = re.compile(
    r"\b(408|425|429|500|502|503|504)\b"
    r"|UNAVAILABLE"
    r"|RESOURCE_EXHAUSTED"
    r"|DEADLINE_EXCEEDED"
    r"|overloaded"
    r"|rate limit"
    r"|too many requests"
    r"|temporar"
    r"|timed out"
    r"|timeout"
    r"|connection (?:reset|aborted|refused|closed)",
    re.IGNORECASE,
)

_MAX_CAUSE_DEPTH: Final = 3


def is_transient_model_error(error: BaseException) -> bool:
    """Return whether ``error`` is worth retrying, inspecting its cause chain.

    A transient failure is one where the same request may succeed moments
    later. Anything else - a bad key, an unknown model, an invalid request - is
    permanent and must not be retried.
    """
    seen: set[int] = set()
    current: BaseException | None = error
    for _ in range(_MAX_CAUSE_DEPTH):
        if current is None or id(current) in seen:
            return False
        seen.add(id(current))
        if _error_is_transient(current):
            return True
        current = current.__cause__ or current.__context__
    return False


def _error_is_transient(error: BaseException) -> bool:
    if _status_is_transient(getattr(error, "code", None)):
        return True
    if _status_is_transient(getattr(error, "status", None)):
        return True

    response = getattr(error, "response", None)
    if response is not None and _status_is_transient(getattr(response, "status_code", None)):
        return True

    if any(cls.__name__ in TRANSIENT_EXCEPTION_NAMES for cls in type(error).__mro__):
        return True
    return _TRANSIENT_TEXT.search(str(error)) is not None


def _status_is_transient(value: Any) -> bool:
    """Accept an HTTP code, an ``http.HTTPStatus`` or a gRPC status name."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value in TRANSIENT_STATUS_CODES
    if isinstance(value, str):
        candidate = value.strip().upper()
        if candidate.isdigit():
            return int(candidate) in TRANSIENT_STATUS_CODES
        return candidate in TRANSIENT_STATUS_NAMES
    return False
