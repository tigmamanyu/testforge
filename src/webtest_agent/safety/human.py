"""Plain data types for a human-only action (M4 extension).

A *human-only* action is something the browser tools cannot perform: a CAPTCHA,
a one-time code, a native file dialog or a payment confirmation. The browser
tool only needs to know whether a human reported the action as done, so the
shared contract lives here.

This module is deliberately dependency-free: dataclasses, a protocol and
nothing else. No ``rich``, no Playwright, no I/O. That keeps the decision types
importable by the tools, the graph and the tests without dragging a terminal or
a browser process along.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class HumanActionRequest:
    """What the agent asks a human to do, in the human's own terms.

    ``instruction`` is shown to the human (redacted first by the prompt), ``step``
    is the agent step that asked, and ``verify_hint`` optionally describes what
    should be visible once the action is done.
    """

    instruction: str
    step: int = 0
    verify_hint: str | None = None


@dataclass(frozen=True, slots=True)
class HumanActionDecision:
    """Whether the human confirmed the action, plus an optional note."""

    done: bool
    note: str = ""


class HumanActionPrompt(Protocol):
    """The one method the browser tool needs from a human prompt UI."""

    @property
    def interactive(self) -> bool: ...

    def ask(self, request: HumanActionRequest) -> HumanActionDecision: ...


class NonInteractiveHumanActionPrompt:
    """A prompt that never asks and never blocks.

    Used for headless runs, CI and tests: the action is reported as not done
    with a clear note instead of waiting for a keyboard that is not there.
    """

    @property
    def interactive(self) -> bool:
        return False

    def ask(self, request: HumanActionRequest) -> HumanActionDecision:
        return HumanActionDecision(
            done=False,
            note="no interactive terminal; a human action cannot be performed",
        )
