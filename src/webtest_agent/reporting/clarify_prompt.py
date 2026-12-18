"""Terminal prompt for clarifying questions before generation.

Mirrors :mod:`webtest_agent.reporting.human_prompt`: the prompt is a rich
``Panel`` plus an injected ``reader`` seam so tests need no terminal or real
keyboard input. Clarifying questions run before any run console exists, so
there is no live panel to pause or resume.

Only the redacted question and reason are shown. The question is skipped when
the clarifier is not interactive, when the reader hits end-of-input or when
the tester presses Ctrl+C.
"""

from __future__ import annotations

from collections.abc import Callable

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Prompt
from rich.text import Text

from webtest_agent.clarify import ClarifyingQuestion
from webtest_agent.reporting.approval_prompt import _stdin_is_tty
from webtest_agent.safety.redact import SecretRedactor

ANSWER_MENU = "Your answer (Enter to skip)"
DEFAULT_ANSWER = ""


class ConsoleClarifier:
    """Ask clarifying questions in the terminal.

    ``interactive`` defaults to "stdin is a TTY on an interactive console", so
    CI, pipes and ``--non-interactive`` never hang waiting for a keyboard.
    """

    def __init__(
        self,
        *,
        console: Console,
        redactor: SecretRedactor | None = None,
        interactive: bool | None = None,
        reader: Callable[[str, str], str] | None = None,
    ) -> None:
        self.console = console
        self.redactor = redactor or SecretRedactor()
        self.interactive = (
            _stdin_is_tty() and bool(console.is_terminal)
            if interactive is None
            else interactive
        )
        self._read = reader or self._prompt

    def ask(self, question: ClarifyingQuestion, *, index: int, total: int) -> str:
        if not self.interactive:
            return ""
        self._render(question, index=index, total=total)
        try:
            answer = self._read(ANSWER_MENU, DEFAULT_ANSWER)
        except (EOFError, KeyboardInterrupt):
            return ""
        return (answer or "").strip()

    # -- internals ---------------------------------------------------------

    def _prompt(self, message: str, default: str) -> str:
        return Prompt.ask(
            escape(message),
            default=default,
            console=self.console,
        )

    def _render(
        self, question: ClarifyingQuestion, *, index: int, total: int
    ) -> None:
        body = Text()
        body.append(self.redactor.redact(question.question), style="bold")
        why = self.redactor.redact(question.why).strip()
        if why:
            body.append("\nWhy: ", style="bold")
            body.append(why)
        self.console.print(
            Panel(
                body,
                title=Text(
                    f"Clarifying question {index}/{total}",
                    style="bold cyan",
                ),
                border_style="cyan",
                expand=False,
            )
        )
