"""Unit tests for ``BrowserTools.wait_for_human`` (TASK-07).

The fake page, session and prompt keep these tests browser-free and
deterministic. The real worker-thread path is exercised, but the prompt answers
immediately and ``wait_for_timeout`` only records its argument.
"""

from __future__ import annotations

from webtest_agent.browser.session import BrowserSessionConfig
from webtest_agent.browser.tools import BrowserTools
from webtest_agent.safety.guardrails import Guardrails
from webtest_agent.safety.human import (
    HumanActionDecision,
    HumanActionRequest,
)


class FakeLocator:
    def __init__(self, visible: bool) -> None:
        self.visible = visible

    @property
    def first(self) -> FakeLocator:
        return self

    def count(self) -> int:
        return 1

    def is_visible(self) -> bool:
        return self.visible


class FakePage:
    def __init__(self, *, visible: bool = True) -> None:
        self.visible = visible
        self.waits: list[int] = []
        self.verification_waits: list[int] = []
        self.selectors: list[str] = []
        self._verifying = False

    def locator(self, selector: str) -> FakeLocator:
        self.selectors.append(selector)
        self._verifying = True
        return FakeLocator(self.visible)

    def wait_for_timeout(self, timeout_ms: int) -> None:
        self.waits.append(timeout_ms)
        if self._verifying:
            self.verification_waits.append(timeout_ms)


class FakeSession:
    def __init__(
        self, *, headless: bool = False, page: FakePage | None = None
    ) -> None:
        self.config = BrowserSessionConfig(headless=headless)
        self.page = page or FakePage()
        self.current_url = "http://localhost:8000/x"


class FakeHumanPrompt:
    def __init__(
        self,
        *,
        done: bool = True,
        note: str = "",
        interactive: bool = True,
        error: Exception | None = None,
    ) -> None:
        self.done = done
        self.note = note
        self.interactive = interactive
        self.error = error
        self.requests: list[HumanActionRequest] = []

    def ask(self, request: HumanActionRequest) -> HumanActionDecision:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return HumanActionDecision(done=self.done, note=self.note)


def tools_for(
    *,
    prompt: FakeHumanPrompt | None = None,
    session: FakeSession | None = None,
    guardrails: Guardrails | None = None,
) -> BrowserTools:
    return BrowserTools(
        session or FakeSession(),  # type: ignore[arg-type]
        guardrails=guardrails,
        human_prompt=prompt or FakeHumanPrompt(),
    )


def test_yes_without_a_verify_selector_is_not_verified() -> None:
    prompt = FakeHumanPrompt(done=True)
    tools = tools_for(prompt=prompt)

    result = tools.wait_for_human("Type your name in the page")

    assert result.ok is True
    assert result.error is None
    assert result.data == {"human_action": "yes", "verified": False}
    assert result.duration_ms >= 0
    assert [request.instruction for request in prompt.requests] == [
        "Type your name in the page"
    ]


def test_no_is_a_failed_result_but_does_not_raise() -> None:
    prompt = FakeHumanPrompt(done=False, note="the human did not confirm the action")
    tools = tools_for(prompt=prompt)

    result = tools.wait_for_human("Complete the CAPTCHA")

    assert result.ok is False
    assert result.error is not None
    assert result.error.startswith("human reported the action was not done")
    assert "the human did not confirm the action" in result.error
    assert result.data["human_action"] == "no"


def test_a_yes_with_a_visible_selector_is_verified() -> None:
    page = FakePage(visible=True)
    tools = tools_for(session=FakeSession(page=page))

    result = tools.wait_for_human(
        "Upload the CSV", verify_selector="#uploaded-file"
    )

    assert result.ok is True
    assert result.error is None
    assert result.data == {
        "human_action": "yes",
        "verified": True,
        "selector": "#uploaded-file",
    }
    assert page.selectors == ["#uploaded-file"]


def test_a_yes_with_a_hidden_selector_fails_without_waiting_at_zero_timeout() -> None:
    page = FakePage(visible=False)
    tools = tools_for(session=FakeSession(page=page))

    result = tools.wait_for_human(
        "Upload the CSV",
        verify_selector="#uploaded-file",
        verify_timeout_ms=0,
    )

    assert result.ok is False
    assert result.error == "human said done but '#uploaded-file' is not visible"
    assert result.data == {"human_action": "yes", "verified": False}
    assert page.verification_waits == []


def test_a_hidden_selector_polls_in_hundred_millisecond_steps() -> None:
    page = FakePage(visible=False)
    tools = tools_for(session=FakeSession(page=page))

    result = tools.wait_for_human(
        "Upload the CSV",
        verify_selector="#uploaded-file",
        verify_timeout_ms=250,
    )

    assert result.ok is False
    assert page.verification_waits == [100, 100, 50]


def test_a_headless_session_refuses_before_asking_the_human() -> None:
    prompt = FakeHumanPrompt(done=True)
    tools = tools_for(prompt=prompt, session=FakeSession(headless=True))

    result = tools.wait_for_human("Type your name")

    assert result.ok is False
    assert result.error is not None
    assert "headed browser" in result.error
    assert prompt.requests == []


def test_a_non_interactive_prompt_refuses_before_asking() -> None:
    prompt = FakeHumanPrompt(interactive=False)
    tools = tools_for(prompt=prompt)

    result = tools.wait_for_human("Type your name")

    assert result.ok is False
    assert result.error is not None
    assert "interactive terminal" in result.error
    assert prompt.requests == []


def test_a_blank_instruction_is_refused_before_asking() -> None:
    prompt = FakeHumanPrompt()
    tools = tools_for(prompt=prompt)

    result = tools.wait_for_human("   ")

    assert result.ok is False
    assert result.error == "instruction must not be empty"
    assert prompt.requests == []


def test_a_prompt_exception_becomes_a_not_done_result() -> None:
    prompt = FakeHumanPrompt(error=RuntimeError("prompt exploded\nsecond line"))
    tools = tools_for(prompt=prompt)

    result = tools.wait_for_human("Type your name")

    assert result.ok is False
    assert result.error == "human reported the action was not done: prompt exploded"
    assert result.data["human_action"] == "no"


def test_the_request_carries_the_stripped_instruction_and_verify_hint() -> None:
    prompt = FakeHumanPrompt()
    tools = tools_for(prompt=prompt)

    tools.wait_for_human(
        "  Type your name  ", verify_selector="#name", verify_timeout_ms=0
    )

    assert len(prompt.requests) == 1
    request = prompt.requests[0]
    assert request.instruction == "Type your name"
    assert request.verify_hint == "#name"
    assert request.step == 0


def test_human_wait_time_is_excluded_from_the_run_clock() -> None:
    now = [0.0]
    guardrails = Guardrails(["localhost"], clock=lambda: now[0]).start()

    class AdvancingPrompt(FakeHumanPrompt):
        def ask(self, request: HumanActionRequest) -> HumanActionDecision:
            self.requests.append(request)
            now[0] += 30.0
            return HumanActionDecision(done=True)

    prompt = AdvancingPrompt()
    tools = tools_for(prompt=prompt, guardrails=guardrails)

    result = tools.wait_for_human("Type your name")

    assert result.ok is True
    assert now[0] == 30.0
    assert guardrails.elapsed_s() == 0.0
