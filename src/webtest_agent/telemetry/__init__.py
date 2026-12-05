"""Telemetry layer: OpenTelemetry GenAI spans exported as OTLP JSON lines."""

from webtest_agent.telemetry.otel import (
    AGENT_NAME,
    DEFAULT_FAMILIES,
    DEFAULT_PROVIDER,
    CaseTelemetry,
    TelemetryRecorder,
    messages_attr,
    text_message,
    tool_call_message,
)

__all__ = [
    "AGENT_NAME",
    "DEFAULT_FAMILIES",
    "DEFAULT_PROVIDER",
    "CaseTelemetry",
    "TelemetryRecorder",
    "messages_attr",
    "text_message",
    "tool_call_message",
]
