# TASK-03 — Register the validation-message assertion with the agent

Read `STATUS.md` first. Update it last with a 1–2 line handoff note.

## 1. Goal

Register `assert_validation_message` as a real agent tool: graph schema and
dispatch, prompt rules, and `agent_meta/tools.json`. After this task the model
can call it, and a passing call counts as `finish(pass)` evidence for its
`outcome` number like every other assertion.

## 2. Context needed

The tool registry is duplicated in three places that must agree:

- `agent/prompts.py`: `ASSERTION_TOOL_NAMES` (a tuple of names) and
  `SYSTEM_PROMPT`. `tests/unit/test_prompts.py` asserts that every name in
  `BROWSER_TOOL_NAMES` and `ASSERTION_TOOL_NAMES` appears in `SYSTEM_PROMPT`.
- `agent/graph.py`: `tool_schemas()` (the JSON schemas bound to the model) and
  `_dispatch_assertion` (validates arguments, calls `Assertions`, then
  `_from_assertion_result(name, result, outcome)`). `ASSERTION_TOOL_NAMES` in
  the graph is derived from the prompt tuple.
- `agent_meta/tools.json`: the MCP descriptors read by agentest.
  `tests/unit/test_agent_meta.py` pins the declared set to `KNOWN_TOOL_NAMES`
  and to `tool_schemas()`, compares `inputSchema.properties` and
  `inputSchema.required` exactly (order included), and requires
  `readOnlyHint: true` for every `assert_*` tool.

No gating code changes: `_dispatch_assertion` already passes `outcome` into
`_from_assertion_result`, and `agent/state.py` `missing_outcomes` decides
`finish(pass)`.

Existing assertion schema shape (copy it):

```python
{
    "name": "assert_text",
    "description": "Assert the rendered text of the first matching element.",
    "parameters": {
        "type": "object",
        "properties": {
            "selector": {"type": "string"},
            "expected": {"type": "string"},
            "mode": match_mode,
            "timeout_ms": timeout,
            "outcome": outcome,
        },
        "required": ["selector", "expected", "outcome"],
    },
}
```

`_dispatch_assertion` helpers available: `_require_str`, `_optional_str`,
`_optional_int(..., minimum=0)`, `_match_mode(arguments)`, `_outcome(...)`.

## 3. Files

Read before changing anything:

- `src/webtest_agent/agent/graph.py` (`tool_schemas`, `_dispatch_assertion`,
  `_require_str`, `_optional_str`, `_match_mode`)
- `src/webtest_agent/agent/prompts.py` (`ASSERTION_TOOL_NAMES`, `SYSTEM_PROMPT`,
  the `EVIDENCE AND ASSERTIONS` section)
- `src/webtest_agent/browser/assertions.py` (the method added in TASK-02)
- `agent_meta/tools.json` (the `assert_checked` entry is the closest example)
- `tests/unit/test_agent_meta.py`
- `tests/unit/test_prompts.py`
- `tests/integration/test_agent_graph.py` (`ScriptedModel`, `call`)

Change:

1. `src/webtest_agent/agent/graph.py`
2. `src/webtest_agent/agent/prompts.py`
3. `agent_meta/tools.json`
4. `tests/unit/test_prompts.py` (one small test)
5. `tests/integration/test_agent_graph.py` (one test)

## 4. Steps

1. `agent/prompts.py`
   - Append `"assert_validation_message"` to `ASSERTION_TOOL_NAMES`.
   - In `TOOLS`, extend the `Evidence:` line with the new name.
   - Add two rules to `EVIDENCE AND ASSERTIONS`:
     - "assert_validation_message reads the browser's native validation message \
on the focused form field; field=<selector> (optional) pins which field must be \
focused."
     - "A validation message alone does not prove submission was blocked: pair \
it with assert_url (the URL did not change), assert_text or assert_no_request."
2. `agent/graph.py`
   - Add a schema entry after `assert_checked`:

```python
{
    "name": "assert_validation_message",
    "description": (
        "Assert the browser's native validation message on the focused form "
        "field. field=<selector> optionally pins which field must be focused."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "expected": {"type": "string"},
            "field": {"type": "string"},
            "mode": match_mode,
            "timeout_ms": timeout,
            "outcome": outcome,
        },
        "required": ["expected", "outcome"],
    },
},
```

   - Add a branch in `_dispatch_assertion` before the final `else`:

```python
elif name == "assert_validation_message":
    result = runtime.assertions.assert_validation_message(
        _require_str(arguments, "expected", strip=False),
        field=_optional_str(arguments, "field"),
        mode=_match_mode(arguments),
        timeout_ms=timeout_ms,
    )
```

   - Keep `_dispatch_assertion`'s existing order: parse `outcome` and
     `timeout_ms` first, then the `if/elif` chain, then
     `return _from_assertion_result(...)`.
3. `agent_meta/tools.json`
   - Add one entry (place it after `assert_checked`):

```json
{
  "name": "assert_validation_message",
  "description": "Assert the browser's native validation message on the focused form field. field=<selector> optionally pins which field must be focused.",
  "inputSchema": {
    "type": "object",
    "properties": {
      "expected": { "type": "string" },
      "field": { "type": "string" },
      "mode": { "enum": ["contains", "equals", "regex"], "type": "string" },
      "timeout_ms": { "minimum": 0, "type": "integer" },
      "outcome": { "minimum": 1, "type": "integer" }
    },
    "required": ["expected", "outcome"]
  },
  "annotations": {
    "readOnlyHint": true,
    "destructiveHint": false,
    "idempotentHint": true,
    "openWorldHint": false
  }
}
```

   - `required` must be exactly `["expected", "outcome"]` in that order; the
     test compares the list, not the set.
4. `tests/unit/test_prompts.py`
   - Add `test_system_prompt_warns_validation_message_is_not_proof` asserting
     `"does not prove submission was blocked"` is in `SYSTEM_PROMPT`.
5. `tests/integration/test_agent_graph.py`
   - Add one test using the existing `ScriptedModel`: navigate to
     `/validation.html`, click `#create`, call
     `assert_validation_message(expected="Please fill out this field.", field="#product-name", outcome=1)`,
     then `finish(verdict="pass", reason="...")`. The case has exactly one
     expected outcome. Assert the final status is `PASS`, the evidence tuple has
     one entry whose `assertion == "assert_validation_message"`, and the tool
     name appears in `model.bound_tools` names.
   - Use a fake `HumanActionPrompt` later; nothing here needs one.
6. Run the commands in section 6, then `python -m pytest -q`.

## 5. Out of scope

- Do not change `agent/state.py`, `missing_outcomes` or finish gating.
- Do not add the no-request assertion or `wait_for_human`.
- Do not change `agent-card.json`; skills are unchanged.
- Do not add a telemetry span function: `telemetry.record_tool` already emits an
  `execute_tool` span for every dispatched tool.
- Do not relax the `readOnlyHint` contract in `test_agent_meta.py`.

## 6. Done when

```powershell
python -m pytest tests/unit/test_agent_meta.py tests/unit/test_prompts.py tests/integration/test_agent_graph.py -q
python -m pytest -q
```

Both pass; a `finish(pass)` after only this assertion is accepted when it is
tagged with the right outcome. `STATUS.md` is updated.

## 7. Dependencies

- TASK-02 (`Assertions.assert_validation_message` must exist).
- TASK-01 for the fixture page used by the graph test.
