# TASK-05 — Wire the network capture and register `assert_no_request`

Read `STATUS.md` first. Update it last with a 1–2 line handoff note.

## 1. Goal

Make `assert_no_request` a real agent tool and give it a truthful window:

- `run_test_case` creates one `NetworkCapture` before the graph runs and passes
  it to `Assertions`.
- The graph marks the request log immediately before every action that can send
  a request, so the assertion covers the action and nothing earlier.
- The tool is registered in `tool_schemas()`, `_dispatch_assertion`,
  `ASSERTION_TOOL_NAMES`/`SYSTEM_PROMPT` and `agent_meta/tools.json`.
- A `wait_for` call between the action and the assertion does **not** reset the
  window. This is the main silent-pass guard and has a dedicated test.

## 2. Context needed

From TASK-04:

```python
class Assertions:
    def __init__(self, session, *, default_timeout_ms=0, redactor=None,
                 network: NetworkCapture | None = None) -> None: ...
    def mark_network(self) -> None: ...
    def assert_no_request(self, method, url_pattern, *, mode="contains",
                          timeout_ms=None) -> AssertionResult: ...
```

`run_test_case` currently builds the runtime like this:

```python
runtime = _Runtime(
    session=session,
    tools=tools or BrowserTools(session, guardrails=guardrails, redactor=runtime_redactor),
    assertions=assertions or Assertions(session, redactor=runtime_redactor),
    observer=observer or PageObserver(session, max_chars=6000, redactor=runtime_redactor),
    ...
)
```

`_dispatch_action(call, runtime)` is the single entry point for browser actions;
`_dispatch` routes `ASSERTION_TOOL_NAMES` to `_dispatch_assertion` and
`ACTION_TOOL_NAMES` to `_dispatch_action`. `ACTION_TOOL_NAMES` is
`BROWSER_TOOL_NAMES` minus `screenshot`, i.e. navigate, click, fill, select,
press_key, wait_for.

Registering an assertion with `outcome` needs no gating change: `_dispatch_assertion`
already calls `_from_assertion_result(name, result, outcome)`.

`tests/unit/test_agent_meta.py` pins `tools.json` to `tool_schemas()` and
compares `required` **lists in order**.

## 3. Files

Read before changing anything:

- `src/webtest_agent/agent/graph.py` (`run_test_case`, `_Runtime`,
  `_dispatch_action`, `_dispatch_assertion`, `tool_schemas`)
- `src/webtest_agent/agent/prompts.py` (`ASSERTION_TOOL_NAMES`, `SYSTEM_PROMPT`)
- `src/webtest_agent/browser/network.py`
- `src/webtest_agent/browser/assertions.py` (TASK-04 methods)
- `agent_meta/tools.json` (`assert_url` is the closest entry)
- `tests/integration/test_agent_graph.py` (`ScriptedModel`, `call`)
- `tests/unit/test_agent_meta.py`, `tests/unit/test_prompts.py`

Change:

1. `src/webtest_agent/agent/graph.py`
2. `src/webtest_agent/agent/prompts.py`
3. `agent_meta/tools.json`
4. `tests/integration/test_agent_graph.py`
5. `tests/unit/test_prompts.py` (one small assertion)

## 4. Steps

1. `agent/graph.py` — capture and marking
   - Import `NetworkCapture` from `webtest_agent.browser.network`.
   - Add a module constant:

```python
_NETWORK_ACTION_TOOLS: Final[frozenset[str]] = frozenset(
    {"navigate", "click", "fill", "select", "press_key", "wait_for_human"}
)
```

     `wait_for_human` is not a tool until TASK-08; listing it now is harmless and
     makes the human action window correct later. **Do not add `wait_for`.**
   - In `_dispatch_action`, first line after `name = call.name`:
     `if name in _NETWORK_ACTION_TOOLS: runtime.assertions.mark_network()`.
     Add a comment: a `wait_for` must not reset the window, or an assertion after
     a failed click would pass vacuously.
   - `run_test_case`: add keyword-only `network: NetworkCapture | None = None`.
     When `assertions` is supplied, use it unchanged (its own capture wins).
     Otherwise build the default:

```python
runtime_assertions = assertions or Assertions(
    session,
    redactor=runtime_redactor,
    network=network or NetworkCapture(session),
)
```

     and pass `assertions=runtime_assertions` into `_Runtime`. The capture
     starts before the first observation, so no action can be missed. Do not
     close the capture here; the session owns the page and `NetworkCapture.close`
     is only a stop flag. Document this in the docstring.
2. `agent/graph.py` — tool schema and dispatch
   - Schema after the existing assertion schemas (after
     `assert_validation_message` when TASK-03 is done):

```python
{
    "name": "assert_no_request",
    "description": (
        "Assert that no request with the given method and URL pattern was "
        "observed since your last page action. Call it immediately after the "
        "action that should not send a request."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "method": {"type": "string"},
            "url_pattern": {"type": "string"},
            "mode": match_mode,
            "timeout_ms": timeout,
            "outcome": outcome,
        },
        "required": ["method", "url_pattern", "outcome"],
    },
},
```

   - Dispatch branch before the final `else`:

```python
elif name == "assert_no_request":
    result = runtime.assertions.assert_no_request(
        _require_str(arguments, "method"),
        _require_str(arguments, "url_pattern", strip=False),
        mode=_match_mode(arguments),
        timeout_ms=timeout_ms,
    )
```

3. `agent/prompts.py`
   - Append `"assert_no_request"` to `ASSERTION_TOOL_NAMES` and to the
     `Evidence:` line.
   - Add rules to `EVIDENCE AND ASSERTIONS`:
     - "assert_no_request(method, url_pattern) checks the request log since your \
last page action. Use the exact method and URL pattern from the brief; never \
invent a pattern."
     - "Call assert_no_request immediately after the action that should not send \
a request. wait_for and assert_* do not reset the window, but any new page \
action does."
4. `agent_meta/tools.json`
   - Add `assert_no_request` with `inputSchema.properties` exactly
     `method`, `url_pattern`, `mode`, `timeout_ms`, `outcome` and
     `required: ["method", "url_pattern", "outcome"]`.
   - Annotations: `readOnlyHint: true`, `destructiveHint: false`,
     `idempotentHint: true`, `openWorldHint: false`.
5. `tests/unit/test_prompts.py`
   - Assert `"do not reset the window"` appears in `SYSTEM_PROMPT`.
6. `tests/integration/test_agent_graph.py` — three tests
   - **Positive control**: navigate `/post-form.html`, click `#send`, call
     `assert_no_request(method="POST", url_pattern="/vendor/products", outcome=1)`.
     Assert the evidence entry has `passed is False` and `error is None`.
   - **Silent-pass guard**: navigate `/post-form.html`, click `#send`,
     `wait_for(selector="#send", state="visible")`, then the same
     `assert_no_request`. It must still fail: the click mark was not reset by
     `wait_for`.
   - **Blocked native submit**: navigate `/validation.html`, click `#create`,
     `wait_for(selector="#create", state="visible")`, then
     `assert_no_request(method="POST", url_pattern="/vendor/products", outcome=1)`,
     then `finish(verdict="pass", ...)`. Final status `PASS`, with one passing
     evidence entry.
   - Give each case one expected outcome so `finish(pass)` can succeed.
7. Run the commands in section 6.

## 5. Out of scope

- Do not change `browser/network.py` or the assertion implementation.
- Do not add spec-level pattern declarations or the undeclared-pattern guard
  (TASK-06).
- Do not add `wait_for_human` to the graph yet (TASK-08); only the constant
  entry above.
- Do not log request headers or bodies; do not add a request-failure listener.
- Do not add a new telemetry span function.

## 6. Done when

```powershell
python -m pytest tests/unit/test_agent_meta.py tests/unit/test_prompts.py tests/integration/test_agent_graph.py -q
python -m pytest -q
```

All pass, including the `wait_for` silent-pass guard. `STATUS.md` is updated.

## 7. Dependencies

- TASK-04 (`assert_no_request`, `mark_network`).
- TASK-01 (`NetworkCapture`, fixture pages).
