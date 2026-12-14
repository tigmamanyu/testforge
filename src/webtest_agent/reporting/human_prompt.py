"""Interactive terminal prompt for an action only a human can perform.

This is the console counterpart of
:class:`~webtest_agent.safety.human.HumanActionPrompt`, and it mirrors
:mod:`webtest_agent.reporting.approval_prompt`:

* **No answer is not a confirmation.** A bare Enter, an unknown key,
  end-of-input or a ``KeyboardInterrupt`` all mean "the human did not do it".
  Only an explicit ``y``/``yes``/``done`` confirms.
* **The live panel is paused first.** ``rich``'s ``Live`` would overwrite the
  prompt on its next refresh, so the panel is stopped, the question is asked,
  and the panel is restarted in a ``finally``.
* **The instruction is redacted.** The agent's instruction may quote a
  placeholder or, by accident, a real secret; the panel only ever shows the
  redacted form.

Nothing here decides whether an action needs a human; the browser tool asks
because the page needs a person, and this module only turns a keystroke into a
:class:`~webtest_agent.safety.human.HumanActionDecision`.
"""

from __future__ import annotations

from collections.abc import Callable

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Prompt
from rich.text import Text

from webtest_agent.reporting.approval_prompt import LiveController, _stdin_is_tty
from webtest_agent.safety.human import HumanActionDecision, HumanActionRequest
from webtest_agent.safety.redact import SecretRedactor

HUMAN_ACTION_CHOICES = ("y", "yes", "done", "n", "no")
DEFAULT_HUMAN_ACTION_CHOICE = "no"
HUMAN_ACTION_MENU = "[y] yes, I did it   [n] no, I did not"
DONE_ANSWERS = frozenset({"y", "yes", "done"})
NOT_CONFIRMED_NOTE = "the human did not confirm the action"
NON_INTERACTIVE_NOTE = "no interactive terminal; a human action cannot be performed"


class ConsoleHumanActionPrompt:
    """Ask a human in the terminal whether a human-only action was done.

    ``interactive`` defaults to "stdin is a TTY on an interactive console". In
    CI, behind a pipe or in ``--non-interactive`` mode it is False and the
    answer is always "not done", so no run can hang waiting for a keyboard.
    """

    def __init__(
        self,
        *,
        console: Console,
        redactor: SecretRedactor | None = None,
        live: LiveController | None = None,
        interactive: bool | None = None,
        reader: Callable[[str, str], str] | None = None,
    ) -> None:
        self.console = console
        self.redactor = redactor or SecretRedactor()
        self.live = live
        self.interactive = (
            _stdin_is_tty() and bool(console.is_terminal)
            if interactive is None
            else interactive
        )
        self._read = reader or self._prompt

    def ask(self, request: HumanActionRequest) -> HumanActionDecision:
        if not self.interactive:
            return HumanActionDecision(done=False, note=NON_INTERACTIVE_NOTE)

        self._pause()
        try:
            self._render(request)
            try:
                answer = self._read(HUMAN_ACTION_MENU, DEFAULT_HUMAN_ACTION_CHOICE)
            except (EOFError, KeyboardInterrupt):
                # No answer is "not done", never a confirmation.
                answer = ""
        finally:
            self._resume()
        return self._decision(answer)

    # -- internals ---------------------------------------------------------

    def _prompt(self, menu: str, default: str) -> str:
        return Prompt.ask(
            escape(menu),
            choices=list(HUMAN_ACTION_CHOICES),
            default=default,
            console=self.console,
            show_choices=False,
            show_default=True,
        )

    def _pause(self) -> None:
        if self.live is not None:
            try:
                self.live.pause_live()
            except Exception:  # a view must never block a prompt
                pass

    def _resume(self) -> None:
        if self.live is not None:
            try:
                self.live.resume_live()
            except Exception:  # a view must never break a run
                pass

    def _render(self, request: HumanActionRequest) -> None:
        body = Text()
        body.append("Instruction: ", style="bold")
        body.append(self.redactor.redact(request.instruction), style="bold yellow")
        if request.step > 0:
            body.append("\nStep: ", style="bold")
            body.append(str(request.step))
        if request.verify_hint:
            body.append("\nExpected afterwards: ", style="bold")
            body.append(self.redactor.redact(request.verify_hint))
        self.console.print(
            Panel(
                body,
                title=Text("Human action required", style="bold yellow"),
                border_style="yellow",
                expand=False,
            )
        )

    def _decision(self, answer: str) -> HumanActionDecision:
        if (answer or "").strip().lower() in DONE_ANSWERS:
            return HumanActionDecision(done=True, note="")
        return HumanActionDecision(done=False, note=NOT_CONFIRMED_NOTE)
