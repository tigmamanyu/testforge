"""Unit tests for the terminal clarifying-question prompt.

The prompt is driven through an injected ``reader`` and a rich console backed
by a ``StringIO``, so no test needs a real terminal or keyboard input.
"""

from __future__ import annotations

from io import StringIO

import pytest
from rich.console import Console

from webtest_agent.clarify import ClarifyingQuestion
from webtest_agent.reporting.clarify_prompt import ConsoleClarifier
from webtest_agent.safety.redact import SecretRedactor


class Recorder:
    """A reader seam that records how it was called."""

    def __init__(self, answer: str = "") -> None:
        self.answer = answer
        self.calls: list[tuple[str, str]] = []

    def __call__(self, message: str, default: str) -> str:
        self.calls.append((message, default))
        return self.answer


class RaisingReader:
    """A reader seam that raises a terminal exception."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def __call__(self, message: str, default: str) -> str:
        self.calls.append((message, default))
        raise self.error


def console_with_output() -> tuple[Console, StringIO]:
    output = StringIO()
    return Console(file=output, force_terminal=False, width=200), output


def question(
    text: str = "What error should the vendor see?",
    *,
    why: str = "The expected outcome is missing.",
) -> ClarifyingQuestion:
    return ClarifyingQuestion(question=text, why=why)


# 1. interactive=False returns "" and does not call the reader
def test_non_interactive_clarifier_returns_empty_and_never_reads() -> None:
    console, output = console_with_output()
    reader = Recorder("an answer")
    clarifier = ConsoleClarifier(
        console=console,
        interactive=False,
        reader=reader,
    )

    answer = clarifier.ask(question(), index=1, total=3)

    assert answer == ""
    assert reader.calls == []
    assert output.getvalue() == ""


def test_a_non_terminal_console_is_not_interactive_by_default() -> None:
    console, _ = console_with_output()
    clarifier = ConsoleClarifier(console=console, interactive=None)

    assert clarifier.interactive is False
    assert clarifier.ask(question(), index=1, total=1) == ""


# 2. injected reader is called once with a menu-like string; answer is stripped
def test_injected_reader_is_called_once_and_answer_is_stripped() -> None:
    console, output = console_with_output()
    reader = Recorder("  Vendor lands on /vendor/dashboard  ")
    clarifier = ConsoleClarifier(
        console=console,
        interactive=True,
        reader=reader,
    )

    answer = clarifier.ask(question(), index=1, total=3)

    assert answer == "Vendor lands on /vendor/dashboard"
    assert len(reader.calls) == 1
    message, default = reader.calls[0]
    assert "answer" in message.lower()
    assert "skip" in message.lower()
    assert default == ""
    assert "What error should the vendor see?" in output.getvalue()


# 3. EOFError / KeyboardInterrupt from the reader -> ""
@pytest.mark.parametrize("error", [EOFError(), KeyboardInterrupt()])
def test_reader_interruptions_return_empty_answer(error: BaseException) -> None:
    console, _ = console_with_output()
    reader = RaisingReader(error)
    clarifier = ConsoleClarifier(
        console=console,
        interactive=True,
        reader=reader,
    )

    answer = clarifier.ask(question(), index=2, total=3)

    assert answer == ""
    assert len(reader.calls) == 1


# 4. console output contains question and why, and redacts a secret
def test_rendered_panel_shows_question_and_why_with_redaction() -> None:
    secret = "ultra-private-value-789"
    redactor = SecretRedactor({"{{API_KEY}}": secret})
    console, output = console_with_output()
    reader = Recorder("")
    clarifier = ConsoleClarifier(
        console=console,
        redactor=redactor,
        interactive=True,
        reader=reader,
    )

    clarifier.ask(
        question(
            f"Does the vendor type {secret} on the login page?",
            why=f"The story mentions {secret}.",
        ),
        index=2,
        total=3,
    )

    rendered = output.getvalue()
    assert "Clarifying question 2/3" in rendered
    assert "Does the vendor type" in rendered
    assert "Why:" in rendered
    assert "The story mentions" in rendered
    assert "{{API_KEY}}" in rendered
    assert secret not in rendered


def test_why_is_omitted_when_empty() -> None:
    console, output = console_with_output()
    clarifier = ConsoleClarifier(
        console=console,
        interactive=True,
        reader=Recorder(""),
    )

    clarifier.ask(question(why=""), index=1, total=1)

    rendered = output.getvalue()
    assert "What error should the vendor see?" in rendered
    assert "Why:" not in rendered
