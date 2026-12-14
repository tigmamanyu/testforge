# TASK-07 — `BrowserTools.wait_for_human`

Read `STATUS.md` first. Update it last with a 1–2 line handoff note.

## 1. Goal

Add the browser tool that pauses for a human-only action:

```python
def wait_for_human(
    self,
    instruction: str,
    *,
    verify_selector: str | None = None,
    verify_timeout_ms: int = 10_000,
) -> ToolResult
```

It shows the instruction in the terminal, lets the human act in the headed
browser, and accepts `yes`/`done` or `no`. It fails clearly instead of hanging
when the run is headless or non-interactive. Human wait time does not count
against the run timeout. Registering it with the graph is TASK-08; CLI wiring is
TASK-09.

## 2. Context needed

`BrowserTools` (`browser/tools.py`) wraps every tool in `ToolResult(ok, url,
error, duration_ms, data, denied)` and scrubs it with `self._scrub(...)`.
`_execute(action)` catches `PlaywrightError, ValueError, OSError` and returns a
failed `ToolResult`. `to_locator(page, selector)` supports CSS and role
selectors. `short_error(error)` returns the first line of an exception.

From TASK-01:

```python
# safety/human.py
@dataclass(frozen=True, slots=True)
class HumanActionRequest:
    instruction: str
    step: int = 0
    verify_hint: str | None = None

@dataclass(frozen=True, slots=True)
class HumanActionDecision:
    done: bool
    note: str = ""

class HumanActionPrompt(Protocol):
    @property
    def interactive(self) -> bool: ...
    def ask(self, request: HumanActionRequest) -> HumanActionDecision: ...

class NonInteractiveHumanActionPrompt:
    interactive -> False
    ask(...) -> HumanActionDecision(done=False, note="no interactive terminal; ...")
```

`Guardrails.pause_clock()` is a context manager that subtracts the enclosed time
from `elapsed_s()`, so the run timeout does not fire while a human thinks. It
does not change the step cap.

Hard rules:

- The human prompt must run in a **daemon worker thread** while the main thread
  calls `page.wait_for_timeout(50)`. A sync Playwright page only pumps events
  during Playwright calls; a blocking `input()` would freeze network capture.
- The worker must never touch Playwright.
- Do not attach a `filechooser` listener and do not fall back to
  `set_input_files`. The human uses the real browser dialog.
- This tool is **not evidence**. The model must re-observe and assert the
  concrete result.

## 3. Files

Read before changing anything:

- `src/webtest_agent/browser/tools.py` (whole file; `wait_for` is the closest
  method)
- `src/webtest_agent/safety/guardrails.py` (`_READ_ONLY_TOOLS`, `verify`,
  `check_action`, `pause_clock`)
- `src/webtest_agent/safety/human.py` (TASK-01)
- `src/webtest_agent/reporting/human_prompt.py` (TASK-01; do not change it)
- `tests/unit/test_guardrails.py`
- `tests/integration/test_browser_tools.py`
- `tests/integration/conftest.py`

Change:

1. `src/webtest_agent/browser/tools.py`
2. `src/webtest_agent/safety/guardrails.py`
3. `tests/unit/test_human_action_tool.py` (new)
4. `tests/integration/test_browser_tools.py` (extend)
5. `tests/unit/test_guardrails.py` (extend)

## 4. Steps

1. `BrowserTools.__init__`
   - Add keyword-only `human_prompt: HumanActionPrompt | None = None`; store
     `self.human_prompt = human_prompt or NonInteractiveHumanActionPrompt()`.
   - Import `threading`, `contextlib.nullcontext` and the `HumanAction*` types.
2. `wait_for_human`
   - Reject `not instruction.strip()` with
     `"instruction must not be empty"`.
   - Reject `self.session.config.headless` with
     `"wait_for_human needs a headed browser; rerun with HEADLESS=false"`.
   - Reject `not self.human_prompt.interactive` with
     `"wait_for_human needs an interactive terminal; human actions are disabled in this run"`.
   - Build `HumanActionRequest(instruction=instruction.strip(), verify_hint=verify_selector)`
     and ask through the worker-thread helper below.
   - `done=False` → `ToolResult(ok=False, url=..., error=f"human reported the action was not done: {decision.note or 'the human did not confirm the action'}", data={"human_action": "no"})`.
     The graph maps this to `ERROR` (TASK-08); do not raise.
   - `done=True` and no `verify_selector` →
     `ok=True, data={"human_action": "yes", "verified": False}`.
   - `done=True` with `verify_selector` → poll visibility for
     `max(0, verify_timeout_ms)` ms (100 ms steps, `page.wait_for_timeout`).
     If visible: `data={"human_action": "yes", "verified": True, "selector": ...}`.
     If not: `ok=False, error=f"human said done but {verify_selector!r} is not visible", data={"human_action": "yes", "verified": False}`.
   - Every returned result goes through `self._scrub(...)`.
   - Duration: `round((time.perf_counter() - started) * 1000)`.
3. Worker helper

```python
def _ask_human(self, request: HumanActionRequest) -> HumanActionDecision:
    decisions: list[HumanActionDecision] = []

    def run() -> None:
        try:
            decisions.append(self.human_prompt.ask(request))
        except Exception as error:  # a prompt bug must not hang the case
            decisions.append(
                HumanActionDecision(done=False, note=short_error(error))
            )

    worker = threading.Thread(target=run, name="webtest-human-action", daemon=True)
    pause = (
        self.guardrails.pause_clock()
        if self.guardrails is not None
        else nullcontext()
    )
    with pause:
        worker.start()
        while worker.is_alive():
            try:
                self.session.page.wait_for_timeout(50)
            except PlaywrightError:
                # The page closed while the human was deciding. Stop pumping;
                # the daemon thread is abandoned, never joined indefinitely.
                return HumanActionDecision(
                    done=False, note="the page closed before the human answered"
                )
        worker.join(timeout=0)
    if not decisions:
        return HumanActionDecision(done=False, note="the human prompt returned no answer")
    return decisions[0]
```

   Do not join without a timeout. A page that closes while the prompt is open
   leaves the daemon thread blocked on stdin; that is documented and accepted.
4. `safety/guardrails.py`
   - Add `"wait_for_human"` to `_READ_ONLY_TOOLS` so an instruction containing
     "delete" or "pay" is not mistaken for a model action. The step is still
     counted by `begin_step`/`check_tool_call`; do not change that.
5. Unit tests — `tests/unit/test_human_action_tool.py` (fakes, no browser)
   - `FakeSession` with `config=BrowserSessionConfig(headless=False)`,
     `page=FakePage()`, `current_url="http://localhost:8000/x"`.
   - `FakePage.wait_for_timeout(ms)` records the call and returns; `locator()`
     returns `FakeLocator(visible=...)` with `count() == 1`, `.first` and
     `is_visible()`.
   - `FakeHumanPrompt(interactive=True, decision=...)` records requests.
   - Cover: yes without verification; no (error starts with
     `human reported the action was not done` and `data["human_action"] == "no"`);
     yes with a visible selector (`verified True`); yes with a hidden selector
     and `verify_timeout_ms=0` (`ok False`, "is not visible"); headless refusal
     (prompt never asked); non-interactive refusal; blank instruction; prompt
     exception becomes a not-done result; the request carries the instruction.
   - Cover `pause_clock`: use `Guardrails(["localhost"])`, record
     `guardrails.elapsed_s()` around the call with a fake clock that advances
     only inside the prompt, or monkeypatch `pause_clock` with a counting
     context manager. Keep it simple and deterministic.
6. Integration test — `tests/integration/test_browser_tools.py`
   - The fixture session is headless: assert `tools.wait_for_human("click upload")`
     returns `ok is False` and mentions `headed browser`, and that a recording
     prompt was never asked.
7. Manual headed check (not part of pytest; record the result in `STATUS.md`)
   - Run once with `HEADLESS=false` against the fixture site, call
     `wait_for_human("Type your name in the page")` from a scratch script, and
     confirm: the instruction panel appears, the terminal blocks on the question,
     the browser stays responsive, and `yes` is accepted.
   - If a real **file** dialog is needed and Playwright intercepts it, stop and
     report it to the human. Do not add `set_input_files`.
8. Run the commands in section 6.

## 5. Out of scope

- Do not add the tool to `agent/graph.py`, `agent/prompts.py` or
  `agent_meta/tools.json` (TASK-08).
- Do not pass the prompt through the CLI/runner yet (TASK-09).
- Do not reuse `ApprovalRecord` or emit `agentest.approval` spans.
- Do not let the tool produce evidence or relax `missing_outcomes`.
- Do not add a timeout that ends a case while the human is still deciding; the
  run clock is paused instead.

## 6. Done when

```powershell
python -m pytest tests/unit/test_human_action_tool.py tests/unit/test_guardrails.py tests/integration/test_browser_tools.py -q
python -m pytest -q
```

Both pass. Headless and non-interactive runs return a clear error immediately
instead of hanging. `STATUS.md` records the task and the manual check result.

## 7. Dependencies

- TASK-01 (`safety/human.py`, `reporting/human_prompt.py`).
- TASK-05 is not required for the tool itself, but `wait_for_human` is already in
  `_NETWORK_ACTION_TOOLS` there.
