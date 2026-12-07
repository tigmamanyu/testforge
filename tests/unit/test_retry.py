"""Unit tests for transient provider-error classification (M5)."""

from __future__ import annotations

import pytest

from webtest_agent.agent.retry import is_transient_model_error


class CodedError(Exception):
    """Stand-in for a provider error that carries an HTTP/gRPC code."""

    def __init__(self, message: str, *, code: object = None, status: object = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


class FakedResponse:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


class ResponsedError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"http {status_code}")
        self.response = FakedResponse(status_code)


class ServiceUnavailable(Exception):
    """Name-matched stand-in for ``google.api_core.exceptions.ServiceUnavailable``."""


@pytest.mark.parametrize("code", [408, 425, 429, 500, 502, 503, 504])
def test_transient_http_codes_are_retried(code: int) -> None:
    assert is_transient_model_error(CodedError("failed", code=code)) is True


@pytest.mark.parametrize("code", [400, 401, 403, 404, 422])
def test_permanent_http_codes_are_not_retried(code: int) -> None:
    assert is_transient_model_error(CodedError("failed", code=code)) is False


@pytest.mark.parametrize(
    "status", ["UNAVAILABLE", "RESOURCE_EXHAUSTED", "DEADLINE_EXCEEDED", "unavailable"]
)
def test_transient_grpc_status_names_are_retried(status: str) -> None:
    assert is_transient_model_error(CodedError("failed", status=status)) is True


def test_invalid_argument_status_is_not_retried() -> None:
    assert is_transient_model_error(CodedError("failed", status="INVALID_ARGUMENT")) is False


def test_response_status_code_is_used_when_there_is_no_code() -> None:
    assert is_transient_model_error(ResponsedError(503)) is True
    assert is_transient_model_error(ResponsedError(401)) is False


def test_timeout_and_connection_errors_are_retried() -> None:
    assert is_transient_model_error(TimeoutError("slow")) is True
    assert is_transient_model_error(ConnectionResetError("reset")) is True
    assert is_transient_model_error(ServiceUnavailable("try later")) is True


def test_message_text_is_the_last_resort() -> None:
    assert is_transient_model_error(RuntimeError("503 UNAVAILABLE: high demand")) is True
    assert is_transient_model_error(RuntimeError("rate limit reached")) is True


def test_a_generic_provider_failure_is_not_retried() -> None:
    assert is_transient_model_error(RuntimeError("provider is down")) is False


def test_an_auth_failure_is_not_retried() -> None:
    assert is_transient_model_error(RuntimeError("API key not valid")) is False


def test_a_wrapped_transient_cause_is_found() -> None:
    try:
        try:
            raise CodedError("busy", code=503)
        except CodedError as inner:
            raise RuntimeError("model call failed") from inner
    except RuntimeError as outer:
        assert is_transient_model_error(outer) is True


def test_a_cause_cycle_does_not_loop_forever() -> None:
    first = RuntimeError("first")
    second = RuntimeError("second")
    first.__cause__ = second
    second.__cause__ = first

    assert is_transient_model_error(first) is False
