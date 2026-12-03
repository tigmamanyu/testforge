"""Gemini client factory for the agent loop (M5).

The model name and API key come from :class:`~webtest_agent.config.Settings`;
neither is ever hardcoded (PLAN.md §3). The factory returns a synchronous
:class:`ChatGoogleGenerativeAI` because the rest of the project uses sync
Playwright and the loop runs one test case at a time.

Defaults are tuned for an interactive browser agent rather than a chat app:
temperature ``0`` for reproducible tool choices, a small retry budget and a
per-request timeout so one stalled call cannot consume the whole
``RUN_TIMEOUT_S`` budget. The library default of six retries is far too
patient for that.
"""

from __future__ import annotations

from typing import Any

from langchain_google_genai import ChatGoogleGenerativeAI

from webtest_agent.config import ConfigError, Settings

DEFAULT_MAX_RETRIES = 2
DEFAULT_REQUEST_TIMEOUT_S = 30.0


class LLMConfigError(ConfigError):
    """Raised when the Gemini client cannot be configured."""


def build_chat_model(
    settings: Settings,
    *,
    temperature: float = 0.0,
    max_output_tokens: int | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    timeout: float = DEFAULT_REQUEST_TIMEOUT_S,
    thinking_budget: int | None = None,
) -> ChatGoogleGenerativeAI:
    """Create a configured Gemini chat model from application settings.

    ``max_output_tokens`` is left at the provider default unless set: thinking
    models bill reasoning tokens as output, and a tight cap can truncate a
    response before its tool call.

    ``thinking_budget`` is only forwarded when provided, because older
    ``langchain-google-genai`` releases do not understand it and silently drop
    unknown fields. Pass ``0`` to disable thinking on models that allow it
    (e.g. Gemini 2.5 Flash), which keeps tool-selection latency low.
    """
    if not 0.0 <= temperature <= 2.0:
        raise LLMConfigError(f"temperature must be between 0 and 2, got {temperature!r}.")
    if max_output_tokens is not None and max_output_tokens < 1:
        raise LLMConfigError("max_output_tokens must be positive when set.")
    if max_retries < 0:
        raise LLMConfigError("max_retries must be zero or greater.")
    if timeout <= 0:
        raise LLMConfigError("timeout must be greater than zero seconds.")

    try:
        model_name = settings.require_gemini_model()
        api_key = settings.require_google_api_key()
    except ConfigError as error:
        raise LLMConfigError(str(error)) from error

    kwargs: dict[str, Any] = {
        "model": model_name,
        "temperature": temperature,
        "max_retries": max_retries,
        "timeout": timeout,
    }
    if max_output_tokens is not None:
        kwargs["max_output_tokens"] = max_output_tokens
    if thinking_budget is not None:
        kwargs["thinking_budget"] = thinking_budget

    # Pydantic wraps the plain key in SecretStr, so it stays masked in repr and
    # serialised output; the client never logs it.
    model = ChatGoogleGenerativeAI(google_api_key=api_key, **kwargs)

    if thinking_budget is not None and getattr(model, "thinking_budget", None) != thinking_budget:
        raise LLMConfigError(
            "The installed langchain-google-genai ignored thinking_budget; "
            "upgrade it to a version that supports Gemini thinking controls."
        )
    return model
