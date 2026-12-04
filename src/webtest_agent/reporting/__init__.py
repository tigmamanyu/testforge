"""Reporting layer: JSON, JUnit XML and console output (M8)."""

from __future__ import annotations


class ReportError(RuntimeError):
    """Raised when a run report cannot be loaded, rendered or written."""


__all__ = ["ReportError"]
