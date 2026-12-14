# TASK-09 — Wire the human prompt through the CLI and the runner

Read `STATUS.md` first. Update it last with a 1–2 line handoff note.

## 1. Goal

Give a real run a human-action channel so `wait_for_human` can be used:

- the CLI builds `ConsoleHumanActionPrompt` for an interactive run and
  `NonInteractiveHumanActionPrompt` for `--non-interactive`;
- the prompt travels `run_cases` → `TestRunner` → `run_test_case` →
  `BrowserTools`.

Without this task, `wait_for_human` always refuses, because the default prompt
is non-interactive.

## 2. Context needed

The CLI already builds the approval channel next to the run console:

```python
run_console = RunConsole(console=console, redactor=redactor, use_live=live)
...
approver = (
    DenyingApprover()
    if non_interactive
    else ConsoleApprover(console=console, redactor=redactor, live=run_console)
)
with run_console:
    report = run_cases(approved, story=story, settings=settings, ..., approver=approver, ...)
```

`RunConsole` implements the `LiveController` protocol (`pause_live` /
`resume_live`) expected by both prompts.

`run_cases` and `TestRunner.__init__` already forward `approver`; mirror that with
`human_prompt`. `run_test_case` already accepts `human_prompt` (TASK-08) and uses
it only when it builds the default `BrowserTools`.

## 3. Files

Read before changing anything:

- `src/webtest_agent/cli.py` (the `run` command, around the approver wiring)
- `src/webtest_agent/harness/runner.py` (`TestRunner.__init__`, `run_cases`,
  the `run_test_case(...)` call)
- `src/webtest_agent/reporting/human_prompt.py` (TASK-01)
- `src/webtest_agent/safety/human.py` (TASK-01)
- `tests/unit/test_cli_run.py`
- `tests/unit/test_harness_runner.py`
- `tests/integration/test_cli_run_flow.py`

Change:

1. `src/webtest_agent/harness/runner.py`
2. `src/webtest_agent/cli.py`
3. `tests/unit/test_cli_run.py`
4. `tests/unit/test_harness_runner.py`

## 4. Steps

1. `harness/runner.py`
   - Import `HumanActionPrompt` from `webtest_agent.safety.human`.
   - `TestRunner.__init__`: add keyword-only `human_prompt: HumanActionPrompt | None = None`;
     store `self.human_prompt = human_prompt`.
   - In `_execute_attempt` (the `run_test_case(...)` call), add
     `human_prompt=self.human_prompt`.
   - `run_cases`: add keyword-only `human_prompt: HumanActionPrompt | None = None`
     and forward it to `TestRunner(...)`.
   - Docstring: with no prompt, `wait_for_human` refuses in every case.
2. `cli.py`
   - Import `ConsoleHumanActionPrompt` and `NonInteractiveHumanActionPrompt`.
   - Next to the approver:

```python
human_prompt = (
    NonInteractiveHumanActionPrompt()
    if non_interactive
    else ConsoleHumanActionPrompt(
        console=console, redactor=redactor, live=run_console
    )
)
```

   - Pass `human_prompt=human_prompt` to `run_cases`.
   - Do not change the `--headless` behaviour here; `BrowserTools` already
     refuses a human action in a headless session with a clear error.
3. `tests/unit/test_cli_run.py`
   - The existing fake `run_cases` captures kwargs. Add assertions:
     - a normal run passes a `ConsoleHumanActionPrompt`;
     - `--non-interactive` passes a `NonInteractiveHumanActionPrompt`.
   - Keep the existing approver assertions unchanged.
4. `tests/unit/test_harness_runner.py`
   - There is no existing `run_test_case` patch seam in this file (it patches
     `Runner._execute_attempt`). Add two small tests:
     - `make_runner(..., human_prompt=prompt).human_prompt is prompt`;
     - `run_cases(..., human_prompt=prompt)` forwards it to `TestRunner`:
       monkeypatch `webtest_agent.harness.runner.TestRunner` with a recording
       stub whose constructor stores kwargs, whose `run` returns an empty
       `RunReport(run_id="run-1", spec_id="spec", base_url="http://localhost:5173")`,
       and whose `close()` is a no-op. Assert the stub received the same object.
   - Keep the existing `_execute_attempt` tests unchanged.
5. Run the commands in section 6, then `python -m pytest -q`.

## 5. Out of scope

- Do not change the prompt UI, the answer vocabulary or the tool behaviour.
- Do not add a new CLI flag; `--non-interactive` already decides.
- Do not change the approval channel or its spans.
- Do not make `wait_for_human` work in headless mode.
- Do not touch `run_test_case`'s graph logic (already done in TASK-08).

## 6. Done when

```powershell
python -m pytest tests/unit/test_cli_run.py tests/unit/test_harness_runner.py tests/integration/test_cli_run_flow.py -q
python -m pytest -q
```

All pass, and a unit test proves the CLI hands a live console prompt to
`run_cases` unless `--non-interactive` is set. `STATUS.md` is updated.

## 7. Dependencies

- TASK-08 (`run_test_case(human_prompt=...)`).
- TASK-01 (`ConsoleHumanActionPrompt`).
