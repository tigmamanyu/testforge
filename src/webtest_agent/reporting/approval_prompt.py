"""Interactive human approval prompt for blocked actions (HITL add-on module).

This is the only place that reads a human decision from the terminal. It sits
behind :class:`~webtest_agent.safety.approval.Approver`, so the guardrail stays
deterministic and a test can inject a scripted approver instead.

Two things are deliberate:

* **Deny is the default.** A bare Enter, an unknown key, end-of-input or a
  ``KeyboardInterrupt`` all deny; only an explicit ``o``/``c``/``r`` approves.
* **The live panel is paused first.** ``rich``'s ``Live`` would overwrite the
  prompt on its next refresh, so the panel is stopped, the question is asked,
  and the panel is restarted in a ``finally``.

Nothing here decides whether an action is dangerous; that is the guardrail's
job. This module only turns a keystroke into an
:class:`~webtest_agent.safety.approval.ApprovalDecision`.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Protocol, runtime_checkable

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Prompt
from rich.text import Text

from webtest_agent.models import ApprovalScope, ApprovalSource
from webtest_agent.safety.approval import (
    PROMPT_APPROVER,
    ApprovalDecision,
    ApprovalRequest,
    RunAbortedError,
)
from webtest_agent.safety.redact import SecretRedactor

APPROVAL_CHOICES: tuple[str, ...] = ("o", "c", "r", "d", "a")
DEFAULT_APPROVAL_CHOICE = "d"
APPROVAL_MENU = (
    "[o] approve once   [c] approve for this test case   "
    "[r] approve for this run   [d] deny   [a] abort run"
)


@runtime_checkable
class LiveController(Protocol):
    """The slice of :class:`~webtest_agent.reporting.console.RunConsole` needed."""

    def pause_live(self) -> None: ...

    def resume_live(self) -> None: ...


class ConsoleApprover:
    """Ask a human in the terminal whether a blocked action may run.

    ``interactive`` defaults to "the console is a terminal and stdin is a TTY".
    In CI, a pipe or ``--non-interactive`` it is False and every decision is a
    denial, which is the fail-closed behaviour the guardrail promises.
    """

    def __init__(
        self,
        *,
        console: Console | None = None,
        redactor: SecretRedactor | None = None,
        live: LiveController | None = None,
        interactive: bool | None = None,
        ask: Callable[[str, str], str] | None = None,
    ) -> None:
        self.console = console or Console()
        self.redactor = redactor or SecretRedactor()
        self.live = live
        self.interactive = (
            _stdin_is_tty() and bool(self.console.is_terminal)
            if interactive is None
            else interactive
        )
        self._ask = ask or self._prompt

    def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        if not self.interactive:
            return ApprovalDecision(
                granted=False,
                approver="system:non-interactive",
                reason="no interactive terminal; guardrail overrides are denied",
                source=ApprovalSource.NON_INTERACTIVE,
            )

        self._pause()
        try:
            self._render(request)
            try:
                answer = self._ask(APPROVAL_MENU, DEFAULT_APPROVAL_CHOICE)
            except (EOFError, KeyboardInterrupt):
                # No decision is a denial, never an approval.
                answer = DEFAULT_APPROVAL_CHOICE
        finally:
            self._resume()
        return self._decision(answer, request)

    # -- internals ---------------------------------------------------------

    def _prompt(self, menu: str, default: str) -> str:
        return Prompt.ask(
            escape(menu),
            choices=list(APPROVAL_CHOICES),
            default=default,
            console=self.console,
            show_choices=False,
            show_default=True,
        )

    def _pause(self) -> None:
        if self.live is not None:
            try:
                self.live.pause_live()
            except Exception:  # a view must never block a decision
                pass

    def _resume(self) -> None:
        if self.live is not None:
            try:
                self.live.resume_live()
            except Exception:  # a view must never break a run
                pass

    def _render(self, request: ApprovalRequest) -> None:
        body = Text()
        body.append("Blocked action: ", style="bold")
        body.append(self.redactor.redact(request.label), style="bold red")
        body.append("\nTool: ", style="bold")
        body.append(self.redactor.redact(request.tool))
        body.append(" · step ")
        body.append(str(request.step))
        if request.case_id:
            body.append(" · case ")
            body.append(self.redactor.redact(request.case_id))
        body.append("\nAction: ", style="bold")
        body.append(self.redactor.redact(request.summary))
        body.append("\nArguments: ", style="bold")
        body.append(self.redactor.redact(_arguments_text(request.arguments)))
        self.console.print(
            Panel(
                body,
                title=Text("Human approval required", style="bold yellow"),
                border_style="yellow",
                expand=False,
            )
        )

    def _decision(self, answer: str, request: ApprovalRequest) -> ApprovalDecision:
        choice = (answer or "").strip().lower()[:1]
        label = self.redactor.redact(request.label)
        if choice == "a":
            raise RunAbortedError("aborted by the human operator at an approval prompt")
        if choice == "o":
            return ApprovalDecision(
                granted=True,
                scope=ApprovalScope.ONCE,
                approver=PROMPT_APPROVER,
                reason=f"approved '{label}' once for this call",
                source=ApprovalSource.PROMPT,
            )
        if choice == "c":
            return ApprovalDecision(
                granted=True,
                scope=ApprovalScope.CASE,
                approver=PROMPT_APPROVER,
                reason=f"approved '{label}' for this test case",
                source=ApprovalSource.PROMPT,
            )
        if choice == "r":
            return ApprovalDecision(
                granted=True,
                scope=ApprovalScope.RUN,
                approver=PROMPT_APPROVER,
                reason=f"approved '{label}' for the run",
                source=ApprovalSource.PROMPT,
            )
        return ApprovalDecision(
            granted=False,
            approver=PROMPT_APPROVER,
            reason=f"denied '{label}' by the human operator",
            source=ApprovalSource.PROMPT,
        )


def _arguments_text(arguments: dict[str, object], *, limit: int = 240) -> str:
    try:
        text = json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = str(arguments)
    if len(text) > limit:
        return text[: limit - 1] + "…"
    return text


def _stdin_is_tty() -> bool:
    try:
        return bool(sys.stdin.isatty())
    except (AttributeError, ValueError):  # a closed or replaced stdin
        return False
