# TASK-08 — Register `wait_for_human` with the agent

Read `STATUS.md` first. Update it last with a 1–2 line handoff note.

## 1. Goal

Make `wait_for_human` a real agent action tool:

- graph schema and dispatch, passing an optional prompt into `BrowserTools`;
- prompt rules that replace the current "Never ask questions" rule;
- a human `no` ends the case as `ERROR` (not `FAIL`) and is not retried;
- `agent_meta/tools.json` entry with accurate hints.

## 2. Context needed

`ACTION_TOOL_NAMES` is derived from `BROWSER_TOOL_NAMES` in `agent/prompts.py`
(minus `screenshot`), so adding the name there also makes it dispatchable.
`_dispatch_action` is one `if/elif` chain and returns `_from_tool_result(name,
result)`. `_ToolOutcome` is:

```python
@dataclass(slots=True)
class _ToolOutcome:
    ok: bool
    summary: str
    url: str | None = None
    error: str | None = None
    duration_ms: int = 0
    evidence: Evidence | None = None
    denied: bool = False
```

The `act` node builds the step and history from the outcome, then returns
`{"pending": None, "steps": [...], "history": [...]}`; `after_observe` ends the
graph when `state["done"]` is true. `handle_finish`/`finish_error` show how to set
`done`, `status` and `reason`.

`tests/unit/test_prompts.py` requires every `BROWSER_TOOL_NAMES` entry to appear
in `SYSTEM_PROMPT`. `tests/unit/test_agent_meta.py` requires `wait_for_human` to
have `readOnlyHint: false` (it only exempts `assert_*`, `finish` and
`wait_for`), and pins `tools.json` to `tool_schemas()` including the `required`
list order.

`harness/runner.py` has `NON_RETRYABLE_ERROR_MARKERS` and
`is_retryable_error(reason)`; an `ERROR` whose reason contains a marker is not
retried with a fresh browser context.

`BrowserTools` must not be constructed in a test with a fake page here; TASK-07
already covers the tool. This task's graph test stubs `wait_for_human` on the
instance to exercise the graph mapping.

## 3. Files

Read before changing anything:

- `src/webtest_agent/agent/graph.py` (`tool_schemas`, `_dispatch_action`,
  `_ToolOutcome`, `_from_tool_result`, the `act` node, `run_test_case`)
- `src/webtest_agent/agent/prompts.py` (`BROWSER_TOOL_NAMES`, `SYSTEM_PROMPT`)
- `src/webtest_agent/browser/tools.py` (`wait_for_human`, TASK-07)
- `src/webtest_agent/harness/runner.py` (`NON_RETRYABLE_ERROR_MARKERS`)
- `agent_meta/tools.json` (`wait_for` is the closest entry)
- `tests/unit/test_prompts.py`, `tests/unit/test_harness_runner.py`,
  `tests/integration/test_agent_graph.py`

Change:

1. `src/webtest_agent/agent/graph.py`
2. `src/webtest_agent/agent/prompts.py`
3. `src/webtest_agent/harness/runner.py`
4. `agent_meta/tools.json`
5. `tests/unit/test_prompts.py`
6. `tests/unit/test_harness_runner.py`
7. `tests/integration/test_agent_graph.py`

## 4. Steps

1. `agent/prompts.py`
   - Append `"wait_for_human"` to `BROWSER_TOOL_NAMES`.
   - Replace the single line `- Never ask questions. No human is available while a test runs.`
     with:
     - "Never ask the human for clarification or for a decision you can make \
yourself."
     - "wait_for_human is only for an action listed under HUMAN-ONLY ACTIONS in \
the brief, or for a browser-native dialog no tool can operate (file chooser, \
MFA, CAPTCHA). Show one short instruction and nothing else."
     - "After wait_for_human answers yes, look at the page again and prove the \
result with an assert_* call. The answer itself is not evidence. If it answers \
no, the case ends as an error, so do not retry it."
   - Add `wait_for_human` to the `Page actions:` line in `TOOLS`.
   - Keep every other rule, including the destructive-denial rule.
2. `agent/graph.py` — schema
   - Add after `wait_for`:

```python
{
    "name": "wait_for_human",
    "description": (
        "Ask the human to perform one browser action no tool can do, such as a "
        "native file chooser, MFA or a CAPTCHA. Show a single short "
        "instruction. After a yes, re-observe the page and assert the result."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "instruction": {"type": "string"},
            "verify_selector": {"type": "string"},
            "verify_timeout_ms": {"type": "integer", "minimum": 0},
        },
        "required": ["instruction"],
    },
},
```

3. `agent/graph.py` — dispatch
   - Add a branch in `_dispatch_action`:

```python
elif name == "wait_for_human":
    verify_timeout = _optional_int(arguments, "verify_timeout_ms", minimum=0)
    result = runtime.tools.wait_for_human(
        _require_str(arguments, "instruction", strip=False),
        verify_selector=_optional_str(arguments, "verify_selector"),
        verify_timeout_ms=10_000 if verify_timeout is None else verify_timeout,
    )
```

   - Add `human_declined: bool = False` to `_ToolOutcome`.
   - In `_from_tool_result`, set
     `human_declined=result.data.get("human_action") == "no"` on both the failure
     return and the success return. Keep `denied` unchanged.
   - In the `act` node, after `update` is built and before `emit(step)`, add:

```python
if outcome.human_declined:
    reason = outcome.error or "human reported the action was not done"
    update.update(
        {"done": True, "status": TestStatus.ERROR, "reason": runtime.redactor.redact(reason)}
    )
```

     A `no` ends the case as `ERROR`; do not retry the step and do not set
     `fail`.
   - Add `"wait_for_human"` to `NON_IDEMPOTENT_TOOL_NAMES` so the comment about
     `idempotentHint: false` stays true. The tool is in `_READ_ONLY_TOOLS`, so
     this does not add a guardrail prompt.
   - In `_action_summary`, add a `wait_for_human` branch for the success path:
     `"human confirmed the action; re-observe and assert the result"`, or
     `"human confirmed the action and the expected element is visible"` when
     `result.data.get("verified")` is true. The failure path already uses the
     tool's error.
4. `agent/graph.py` — prompt plumbing
   - `run_test_case`: add keyword-only `human_prompt: HumanActionPrompt | None = None`.
     Pass `human_prompt=human_prompt` into the default
     `BrowserTools(session, guardrails=..., redactor=..., human_prompt=...)`.
     When the caller supplies `tools`, ignore it (they own the tools).
   - Document in the docstring: with no prompt, `wait_for_human` refuses and the
     case cannot use it.
5. `harness/runner.py`
   - Add `"human reported"` to `NON_RETRYABLE_ERROR_MARKERS`.
   - Do not add the prompt parameter yet; TASK-09 wires the CLI through the
     runner.
6. `agent_meta/tools.json`
   - Add `wait_for_human` after `wait_for`:
     properties `instruction`, `verify_selector`, `verify_timeout_ms`
     (`type: integer`, `minimum: 0`), `required: ["instruction"]`.
   - Annotations: `readOnlyHint: false`, `destructiveHint: false`,
     `idempotentHint: false`, `openWorldHint: true` (the human may open a native
     dialog outside the page).
   - Description must say it is only for a human-only action and that the reply
     is not evidence.
7. Tests
   - `tests/unit/test_prompts.py`: assert `"wait_for_human"` is documented, the
     old "No human is available" sentence is gone, and the prompt says the
     answer is not evidence.
   - `tests/unit/test_harness_runner.py`: `is_retryable_error("human reported the action was not done: not done")`
     is `False`; `is_retryable_error("browser crashed")` stays `True`.
   - `tests/integration/test_agent_graph.py`: one test with a scripted model:
     navigate `/index.html`, then `wait_for_human(instruction="Type your name in the page")`.
     Pass a real `BrowserTools(browser_session, human_prompt=FakePrompt(...))` via
     `run_test_case(tools=...)` and monkeypatch that instance's
     `wait_for_human` to return
     `ToolResult(ok=False, error="human reported the action was not done: the human did not confirm the action", data={"human_action": "no"})`.
     Then assert `result.status is Status.ERROR`, the reason contains
     `human reported`, and the scripted model was not asked for another step.
   - Optional but recommended: a schema test asserting `wait_for_human` is in
     `tool_schemas()` names and `binding` includes it.
8. Run the commands in section 6.

## 5. Out of scope

- Do not change `wait_for_human` itself (TASK-07) or `reporting/human_prompt.py`.
- Do not add CLI/runner prompt wiring (TASK-09).
- Do not let the tool produce evidence; `missing_outcomes` stays untouched.
- Do not emit an `agentest.approval` span; `record_tool` already covers the tool.
- Do not add `wait_for_human` to `_READ_ONLY_TOOLS` again (already done).

## 6. Done when

```powershell
python -m pytest tests/unit/test_agent_meta.py tests/unit/test_prompts.py tests/unit/test_harness_runner.py tests/integration/test_agent_graph.py -q
python -m pytest -q
```

All pass. A human `no` produces `ERROR` with reason `human reported ...`, and the
harness will not retry it. `STATUS.md` is updated.

## 7. Dependencies

- TASK-07 (`BrowserTools.wait_for_human`).
- TASK-01 (`HumanActionPrompt`).
