"""Unit tests for the terminal prompt for a human-only action.

The prompt is driven through an injected ``reader``, so no test needs a real
terminal or real keyboard input. The live panel is a fake that records its
pause/resume calls.
"""

from __future__ import annotations

from collections.abc import Callable
from io import StringIO

import pytest
from rich.console import Console

from webtest_agent.reporting.human_prompt import ConsoleHumanActionPrompt
from webtest_agent.safety.human import (
    HumanActionDecision,
    HumanActionRequest,
    NonInteractiveHumanActionPrompt,
)
from webtest_agent.safety.redact import PLACEHOLDER_PASSWORD, SecretRedactor


class Recorder:
    """A reader seam that records how it was called."""

    def __init__(self, answer: str | None) -> None:
        self.answer = answer
        self.calls: list[tuple[str, str]] = []

    def __call__(self, menu: str, default: str) -> str:
        self.calls.append((menu, default))
        if self.answer is None:
            raise EOFError
        return self.answer


class FakeLive:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def pause_live(self) -> None:
        self.calls.append("pause")

    def resume_live(self) -> None:
        self.calls.append("resume")


def console_with_output() -> tuple[Console, StringIO]:
    output = StringIO()
    return Console(file=output, force_terminal=False), output


def prompt_with(
    answer: str | None,
    *,
    live: object | None = None,
    console: Console | None = None,
    redactor: SecretRedactor | None = None,
    interactive: bool = True,
) -> ConsoleHumanActionPrompt:
    return ConsoleHumanActionPrompt(
        console=console or Console(file=StringIO(), force_terminal=False),
        redactor=redactor,
        live=live,  # type: ignore[arg-type]
        interactive=interactive,
        reader=Recorder(answer),
    )


def request_for(**overrides: object) -> HumanActionRequest:
    values: dict[str, object] = {
        "instruction": "Solve the CAPTCHA and continue",
        "step": 2,
        "verify_hint": "The form is submitted",
    }
    values.update(overrides)
    return HumanActionRequest(**values)  # type: ignore[arg-type]


def raising_reader(error: BaseException) -> Callable[[str, str], str]:
    def read(menu: str, default: str) -> str:
        raise error

    return read


def test_a_non_interactive_prompt_never_reads_input() -> None:
    reader = Recorder("yes")
    prompt = ConsoleHumanActionPrompt(
        console=Console(file=StringIO(), force_terminal=False),
        interactive=False,
        reader=reader,
    )

    decision = prompt.ask(request_for())

    assert decision.done is False
    assert "no interactive terminal" in decision.note
    assert reader.calls == []


def test_a_non_terminal_console_is_not_interactive_by_default() -> None:
    prompt = ConsoleHumanActionPrompt(
        console=Console(file=StringIO(), force_terminal=False),
        interactive=None,
    )

    assert prompt.interactive is False
    assert prompt.ask(request_for()).done is False


def test_the_non_interactive_implementation_never_confirms() -> None:
    prompt = NonInteractiveHumanActionPrompt()

    decision = prompt.ask(request_for())

    assert prompt.interactive is False
    assert decision == HumanActionDecision(
        done=False,
        note="no interactive terminal; a human action cannot be performed",
    )


@pytest.mark.parametrize("answer", ["yes", "y", "done", "DONE", "  Yes  "])
def test_an_explicit_confirmation_is_done(answer: str) -> None:
    decision = prompt_with(answer).ask(request_for())

    assert decision.done is True
    assert decision.note == ""


@pytest.mark.parametrize("answer", ["no", "n", "", "x", "not yet"])
def test_anything_else_is_not_done(answer: str) -> None:
    decision = prompt_with(answer).ask(request_for())

    assert decision.done is False
    assert decision.note == "the human did not confirm the action"


def test_end_of_input_is_not_done() -> None:
    decision = prompt_with(None).ask(request_for())

    assert decision.done is False
    assert decision.note == "the human did not confirm the action"


def test_ctrl_c_is_not_done() -> None:
    prompt = ConsoleHumanActionPrompt(
        console=Console(file=StringIO(), force_terminal=False),
        interactive=True,
        reader=raising_reader(KeyboardInterrupt()),
    )

    decision = prompt.ask(request_for())

    assert decision.done is False
    assert decision.note == "the human did not confirm the action"


def test_the_reader_receives_the_menu_and_the_default_denial() -> None:
    reader = Recorder("no")
    prompt = ConsoleHumanActionPrompt(
        console=Console(file=StringIO(), force_terminal=False),
        interactive=True,
        reader=reader,
    )

    prompt.ask(request_for())

    assert len(reader.calls) == 1
    menu, default = reader.calls[0]
    assert "yes" in menu
    assert default == "no"


def test_the_live_panel_is_paused_around_the_question() -> None:
    live = FakeLive()

    prompt_with("yes", live=live).ask(request_for())

    assert live.calls == ["pause", "resume"]


def test_end_of_input_still_resumes_the_live_panel() -> None:
    live = FakeLive()

    prompt_with(None, live=live).ask(request_for())

    assert live.calls == ["pause", "resume"]


def test_the_rendered_panel_shows_the_redacted_request() -> None:
    console, output = console_with_output()
    redactor = SecretRedactor({PLACEHOLDER_PASSWORD: "hunter2"})
    prompt = prompt_with("no", console=console, redactor=redactor)

    prompt.ask(
        request_for(
            instruction=f"Type {PLACEHOLDER_PASSWORD} into the CAPTCHA field",
            step=4,
        )
    )

    rendered = output.getvalue()
    assert "Human action required" in rendered
    assert "Type" in rendered
    assert "CAPTCHA field" in rendered
    assert "Step: 4" in rendered
    assert PLACEHOLDER_PASSWORD in rendered
    assert "hunter2" not in rendered


def test_the_step_is_hidden_when_it_is_zero() -> None:
    console, output = console_with_output()
    prompt = prompt_with("no", console=console)

    prompt.ask(request_for(step=0, verify_hint=None))

    rendered = output.getvalue()
    assert "CAPTCHA" in rendered
    assert "Step:" not in rendered
