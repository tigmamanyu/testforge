# Native validation, no-request assertion and human-action wait — plan

Status: **draft for human approval**. No source file has been changed. The only
files written by this plan are under `plans/human-and-assertions/`.

Read `PLANNING_INSTRUCTIONS.md` and `AGENTS.md` before approving. Each
implementation task is written for one fresh DeepSeek V4.1 Flash session: one
purpose, at most three source files plus their tests, and a green repository at
the end. `STATUS.md` is the checklist every session reads first and updates last.

## 1. What the code already provides

| Area | Current code | Consequence for this plan |
|---|---|---|
| Assertions | `browser/assertions.py`: `AssertionResult`, `Assertions`, `_poll`, `_substitute`, `_clip`, `_result`, `_validate_mode`, `_matches` | New assertions are methods on `Assertions`; `error` means a tool problem, `passed=False` means a normal mismatch. |
| Evidence gate | `agent/graph.py` `_dispatch_assertion` → `_from_assertion_result`; `agent/state.py` `missing_outcomes` | A registered assertion with an `outcome` argument counts toward `finish(pass)` automatically. Do not change the gate. |
| Tool registry | `agent/prompts.py` (`BROWSER_TOOL_NAMES`, `ASSERTION_TOOL_NAMES`, `SYSTEM_PROMPT`), `agent/graph.py` (`tool_schemas()`, `_dispatch_action`, `_dispatch_assertion`), `agent_meta/tools.json` | Every tool must be added to all three. `tests/unit/test_agent_meta.py` pins the exact set and the `required` list order; `tests/unit/test_prompts.py` requires every name in `SYSTEM_PROMPT`. |
| Guardrails | `safety/guardrails.py`: `check_tool_call`, `_READ_ONLY_TOOLS`, `pause_clock`, `ActionDeniedError` | `wait_for_human` counts a step, is read-only for destructive-pattern scanning, and wraps the human wait in `pause_clock()`. The step cap is unchanged. |
| HITL prompt | `safety/approval.py`, `reporting/approval_prompt.py` (`ConsoleApprover`, injected `ask` seam, live pause/resume, default deny) | Reuse the console pattern and the injected-reader test seam. Do **not** record a human action as an `ApprovalRecord` or an `agentest.approval` span. |
| Network | `browser/observe.py` listens to `response`/`requestfailed`; there is no request log | A separate capture is required. It records method/URL/type/time only, never headers or bodies. |
| Browser | `browser/session.py`: sync Playwright, Chromium, no locale option, `new_context(viewport=...)` | Add `locale="en-US"` to the config and context, and `--lang=en-US` to the launch. |
| Vendor spec | `specs/vendor_product_required_fields.yaml` uses `story:` / `acceptance_criteria[].text:` | `models.Story` requires `user_story:` / `criterion:`, so the spec does not load. TASK-10 fixes the spec. |
| Prompt | `SYSTEM_PROMPT` says “Never ask questions. No human is available while a test runs.” | This conflicts with `wait_for_human`; TASK-08 replaces it. `test_prompts.py` requires every tool name in the prompt. |

## 2. Design summary

### 2.1 Native validation message

```python
def assert_validation_message(
    self,
    expected: str,
    *,
    field: str | None = None,
    mode: MatchMode = "equals",
    timeout_ms: int | None = None,
) -> AssertionResult
```

- One `page.evaluate` reads `document.activeElement`: whether something is
  focused, whether it is a form field (`input`/`select`/`textarea`, excluding
  hidden/button/submit/reset/image inputs), tag, type, name, id, joined label
  text, `validationMessage`, `willValidate` and `validity.valid`.
- If `field` is supplied, the focused element must be one of its matches:
  `to_locator(page, field).evaluate_all("(els) => els.some((el) => el === document.activeElement)")`.
- Fail when nothing is focused, the focused element is not a form field, it is
  not the expected field, the message is empty, or the message does not match.
- Error only for tool problems (bad selector, browser error, invalid regex).
- Evidence: field name/label, the actual message, the expected value, the mode
  and `validity.valid=true/false`.
- `validationMessage` is set on an invalid field even before a submit is
  attempted, so the assertion alone does **not** prove the submission was
  blocked. The prompt requires a companion `assert_url`, `assert_text` or
  `assert_no_request`, and the final task always pairs it with the URL check.
- Locale: `BrowserSessionConfig.locale = "en-US"`, passed to `new_context`, and
  `BrowserManager` passes `--lang=en-US` to the Chromium launch. v1 is Chromium
  only and adds no env var. The standalone session passes its config locale to
  its own manager; a borrowed manager keeps its process locale.

### 2.2 No API request was sent

New `browser/network.py`:

```python
@dataclass(frozen=True, slots=True)
class RequestRecord:
    method: str          # upper-case
    url: str             # raw; redaction happens in Assertions evidence
    resource_type: str
    started_at: float    # time.monotonic()

class NetworkCapture:
    def __init__(self, session: BrowserSession) -> None: ...
    @property
    def records(self) -> tuple[RequestRecord, ...]: ...
    def mark(self) -> int: ...
    def since(self, mark: int) -> tuple[RequestRecord, ...]: ...
    def close(self) -> None: ...
```

- Subscribes to `page.on("request")` and stores only the four fields. It never
  reads `post_data`, headers, cookies or auth values, so a body or bearer token
  cannot reach a log or a trace.
- `Assertions` takes an optional `network: NetworkCapture`; `run_test_case`
  creates the capture before the graph starts, so nothing before the first
  action is missed. Redaction of URLs happens when `Assertions._clip` builds
  evidence, using the existing redactor.

**Window and marking**

- `Assertions.mark_network()` stores the capture index. The graph calls it at
  the start of `_dispatch_action` for `navigate`, `click`, `fill`, `select`,
  `press_key` and `wait_for_human`.
- `wait_for` and every `assert_*` do **not** reset the mark. This is the main
  silent-pass guard: a click that sent the request, followed by a failed
  `wait_for`, must still fail `assert_no_request`. TASK-05 tests exactly that.
- `assert_no_request(method, url_pattern, *, mode="contains", timeout_ms=None)`
  checks the records since the mark. Default window 500 ms, minimum 250 ms even
  if the model passes `0`. The wait uses `page.wait_for_timeout(50)` so sync
  Playwright keeps dispatching events; `time.sleep` is not used.
- Pass only when the window expires with no match. Fail as soon as a match
  appears. Error when no capture is configured, no action has been marked, the
  method is blank, or the mode/regex is invalid.
- Evidence lists the method, pattern, mode, measured window, the number of
  requests observed in the window, and every matching URL (redacted). No header
  or body data exists to leak.

**Pattern source and the silent-pass guard**

- `Story.network_watch: list[NetworkWatch]` declares each expected or forbidden
  request (`method`, `url_pattern`, `mode`, `expect`, optional `status`,
  `description`). `expect` defaults to `absent` (a forbidden request); a
  `present` entry is a positive assertion and may require an HTTP `status`. The
  method is upper-cased and a `regex` pattern is compiled at load time.
- `Story.human_actions: list[str]` optionally marks the actions only a human can
  perform. `build_case_prompt` renders it as `HUMAN-ONLY ACTIONS`; the prompt
  restricts `wait_for_human` to those entries or to a browser-native dialog no
  tool can operate. This is a prompt contract, not a code gate (see open
  question 3).
- `build_case_prompt` renders `EXPECTED REQUESTS` (with `assert_request`) and
  `FORBIDDEN REQUESTS` (`assert_no_request`) sections with the exact triples.
  The prompt says to use them verbatim.
- `_dispatch_assertion` rejects an undeclared triple with a step error listing
  the declared triples. An empty `network_watch` rejects either tool entirely.
- A declared-but-wrong pattern is caught by tests, not trusted: the integration
  tests include a positive control (a real POST fails the assertion) and the
  final task includes a negative control (a real POST through the declared
  pattern fails) plus the allowlist guard.

### 2.3 `wait_for_human`

Shared interfaces in `safety/human.py` (no Rich, no browser imports):

```python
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
    interactive -> False; ask(...) -> done=False with a clear note
```

`reporting/human_prompt.py` adds `ConsoleHumanActionPrompt`, mirroring
`ConsoleApprover`: TTY detection, an injected `reader` seam, a redacted Rich
panel, pause/resume of the live panel, `y`/`yes`/`done` accepted, everything else
(including empty input, EOF and Ctrl-C) is **not done**.

`BrowserTools.wait_for_human(instruction, *, verify_selector=None,
verify_timeout_ms=10_000)`:

- Refuses immediately with a clear `ToolResult(ok=False, ...)` when the session
  is headless or the prompt is not interactive. It never hangs.
- Runs the prompt in a daemon worker thread while the main thread calls
  `page.wait_for_timeout(50)`, so Playwright keeps pumping events. The worker
  never touches Playwright.
- Wraps the human wait in `guardrails.pause_clock()`: human time is excluded from
  the run timeout. The step still counts and the step cap is unchanged.
- `no` → `ToolResult(ok=False, data={"human_action": "no"}, error="human reported
  the action was not done: ...")`. The graph ends the case as `ERROR` (not
  `FAIL`), and `"human reported"` in `NON_RETRYABLE_ERROR_MARKERS` stops the
  harness from retrying and re-prompting.
- `yes` + `verify_selector` → poll visibility; if it never appears, return
  `ok=False` with “human said done but <selector> is not visible”. `yes` without
  a selector → `ok=True, verified=False`.
- The tool is **not** evidence. The prompt requires the model to re-observe and
  call `assert_*` on the concrete result.
- Native file dialog: no `filechooser` listener and no `set_input_files`
  fallback. The human uses the real dialog. TASK-07 records a manual headed check;
  if Playwright intercepts the chooser, the session stops and asks the human.
- `wait_for_human` is in guardrails `_READ_ONLY_TOOLS` so an instruction with
  “delete” is not scanned as a model action, but `agent_meta/tools.json` keeps
  `readOnlyHint: false` (it is not a pure read) — `test_agent_meta.py` requires
  that. Those two flags serve different systems; do not make them agree.
- CLI/runner wiring: the CLI builds `ConsoleHumanActionPrompt` (or the
  non-interactive one) and passes it through `run_cases` → `TestRunner` →
  `run_test_case` → `BrowserTools`.
- Telemetry: the generic `telemetry.record_tool` already emits an
  `execute_tool wait_for_human` span with redacted arguments and result. Do not
  fabricate an `agentest.approval` span.

## 3. Task order

| # | Task file | Purpose | Main changes | Done when |
|---|---|---|---|---|
| 01 | `TASK-01-shared-interfaces-and-fixtures.md` | Shared capture/human interfaces, console prompt, fixture pages | `browser/network.py` (new), `safety/human.py` (new), `reporting/human_prompt.py` (new), 4 fixture pages | `pytest tests/unit/test_network_capture.py tests/unit/test_human_prompt.py` |
| 02 | `TASK-02-validation-assertion.md` | `assert_validation_message` + explicit locale | `browser/assertions.py`, `browser/session.py` | `pytest tests/unit/test_assertion_result.py tests/unit/test_browser_session.py tests/integration/test_assertions.py` |
| 03 | `TASK-03-register-validation-assertion.md` | Graph schema/dispatch, prompt rules, `tools.json` | `agent/graph.py`, `agent/prompts.py`, `agent_meta/tools.json` | `pytest tests/unit/test_agent_meta.py tests/unit/test_prompts.py tests/integration/test_agent_graph.py` |
| 04 | `TASK-04-network-assertion.md` | `assert_no_request` + `mark_network()` + absence polling | `browser/assertions.py` | `pytest tests/unit/test_assertion_result.py tests/integration/test_assertions.py` |
| 05 | `TASK-05-register-network-assertion.md` | Create the capture, mark actions, register the tool, `wait_for` guard test | `agent/graph.py`, `agent/prompts.py`, `agent_meta/tools.json` | `pytest tests/unit/test_agent_meta.py tests/unit/test_prompts.py tests/integration/test_agent_graph.py` |
| 06 | `TASK-06-spec-network-patterns.md` | `NetworkWatch` + `human_actions`, brief sections, undeclared-pattern guard | `models.py`, `agent/prompts.py`, `agent/graph.py` | `pytest tests/unit/test_models.py tests/unit/test_spec_loader.py tests/unit/test_prompts.py tests/integration/test_agent_graph.py` |
| 07 | `TASK-07-human-action-tool.md` | `BrowserTools.wait_for_human`, worker thread, paused clock, read-only guardrail entry | `browser/tools.py`, `safety/guardrails.py` | `pytest tests/unit/test_human_action_tool.py tests/unit/test_guardrails.py tests/integration/test_browser_tools.py` |
| 08 | `TASK-08-register-human-action.md` | Graph schema/dispatch, `no` → `ERROR`, prompt rules, `tools.json`, non-retryable marker | `agent/graph.py`, `agent/prompts.py`, `harness/runner.py`, `agent_meta/tools.json` | `pytest tests/unit/test_agent_meta.py tests/unit/test_prompts.py tests/unit/test_harness_runner.py tests/integration/test_agent_graph.py` |
| 09 | `TASK-09-cli-human-prompt-wiring.md` | Pass the console prompt through CLI and runner | `cli.py`, `harness/runner.py` | `pytest tests/unit/test_cli_run.py tests/unit/test_harness_runner.py tests/integration/test_cli_run_flow.py` |
| 10 | `TASK-10-vendor-spec-and-fixtures.md` | Fix the spec keys, add `network_watch`, login `?next=` | `specs/vendor_product_required_fields.yaml`, `tests/fixtures/site/login.html` | `pytest tests/unit/test_spec_loader.py tests/unit/test_models.py` |
| 11 | `TASK-11-end-to-end-vendor-check.md` | Vendor spec AC1–AC6, network positive control, allowlist guard | `tests/integration/test_vendor_product_end_to_end.py` (new) | `pytest tests/integration/test_vendor_product_end_to_end.py` then `pytest -q` |

Dependencies: 01→02, 01→04, 02→03, 04→05, 05→06, 01→07, 07→08, 08→09,
06→10, 10→11. Do not start a task whose dependency is unchecked in `STATUS.md`.

## 4. Acceptance for the whole plan

- `python -m pytest -q` passes with no live LLM call and no real human input.
  Human input in tests is simulated by a fake `HumanActionPrompt` or a stubbed
  `wait_for_human` on a `BrowserTools` instance.
- The final task runs the vendor required-fields spec end to end against the
  local fixture replica and proves AC1–AC6 with the new assertions, plus a
  positive control that the declared POST pattern really matches a request.
- `missing_outcomes` still gates every `finish(pass)`; `check_tool_call` still
  counts steps; no destructive-action or host guard is weakened.
- `SECRET_*` placeholders are still redacted. New evidence passes through
  `_clip`; network evidence never contains headers or bodies.
- `agent_meta/tools.json` and `tool_schemas()` match exactly, including
  `required` order, and every new tool gets an `execute_tool` span through the
  existing generic path.

## 5. Risks

- **Native message brittleness**: the text varies by browser, locale and field
  type. v1 pins Chromium and `en-US` and tests a required text input only.
- **Network timing**: sync Playwright dispatches events only during Playwright
  calls. The assertion uses `page.wait_for_timeout`; the evidence records the
  measured window. Service-worker requests are a v1 limitation.
- **Human wait thread**: if the page closes while the prompt is open, the daemon
  thread may stay blocked on stdin. The case ends as an error and the thread is
  abandoned; do not join without a timeout.
- **Native file dialog**: if Playwright intercepts the chooser, the manual check
  in TASK-07 must stop and ask the human. Never silently replace the human action
  with `set_input_files`.
- **Wrong declared network pattern**: the allowlist blocks invented patterns;
  the positive and negative controls prove a declared pattern is not vacuous.
- **Prompt conflict**: the current “Never ask questions” rule must change, and
  `test_prompts.py` requires every new tool name in `SYSTEM_PROMPT`.
- **Registry drift**: `test_agent_meta.py` and `test_prompts.py` fail unless
  `tools.json`, `tool_schemas()` and the prompt are updated in the same task.

## 6. Code vs `PLAN.md` / spec differences

1. `PLAN.md` does not mention `wait_for_human`, network assertions or a
   validation-message assertion. This is an approved extension of M3
   (assertions), M4 (guardrails), M5 (graph), M8 (CLI) and M9 (telemetry), like
   the existing HITL add-on. Do not rewrite `PLAN.md`; the extension is recorded
   here.
2. The HITL approval module is an approved add-on, not part of the original M4
   text. `wait_for_human` reuses its console prompt pattern but is a separate
   decision type with no approval record.
3. The vendor spec uses `story:` / `acceptance_criteria[].text:`, while
   `models.Story` requires `user_story:` / `criterion:`. TASK-10 updates the
   spec. If the spec is externally owned, stop and ask the human; the fallback is
   a documented alias task in `models.py`.
4. `SYSTEM_PROMPT` says “Never ask questions. No human is available while a test
   runs.” TASK-08 replaces it with the `wait_for_human` contract.
5. `BrowserSessionConfig` has no locale today. TASK-02 adds one; v1 fixes
   `en-US` and adds no env var.
6. `run_test_case` creates `BrowserTools` and `Assertions` internally. TASK-05
   adds the capture parameter; TASK-08 adds the prompt parameter. The CLI wires
   the prompt in TASK-09. This is the smallest plumbing that keeps existing
   callers working.

## 7. Open questions

1. **Vendor spec keys**: update the spec (chosen) or add `story`/`text` aliases
   to `models.py`? If the spec is externally owned, use aliases.
2. **Real create-product endpoint**: the replica uses `POST /vendor/products`.
   Confirm the real path before running the spec against the real app; if it
   differs, update `network_watch` and the fixture together.
3. **Human-only enforcement**: v1 uses the optional `Story.human_actions` list
   plus a prompt rule; it does not add a typed `human_steps` field with
   instructions or code enforcement (a hard gate would also block a CAPTCHA or
   native dialog discovered at runtime). Confirm this is acceptable.
4. **Answer vocabulary**: `y`/`yes`/`done` and `n`/`no`; default `no`. Confirm.
5. **Abort option**: `wait_for_human` has no “abort the run” answer in v1; `no`
   ends the case as `ERROR`. Confirm.
6. **Network window**: it starts at the last state-changing action, not at case
   start, and any new action resets it. `wait_for`/`assert_*` do not. Confirm.
7. **Pattern home**: `Story.network_watch` rather than test-case data or an env
   var. Confirm.
8. **Locale surface**: fixed `en-US`, no `BROWSER_LOCALE` env var in v1. Confirm.
9. **No declared watch**: `assert_no_request` is rejected when the spec declares
   none. Is that too strict for ad-hoc cases?
10. **Telemetry shape**: `wait_for_human` is an ordinary `execute_tool` span, not
    an `agentest.approval` span. Confirm agentest does not require a dedicated
    human-action span.
11. **`readOnlyHint` mismatch**: guardrails treat `wait_for_human` as read-only
    for pattern scanning, while `tools.json` publishes `readOnlyHint: false`
    because the human acts on the page. Confirm this split is acceptable.

## 8. Deliverables

- `plans/human-and-assertions/OVERVIEW.md` (this file)
- `plans/human-and-assertions/TASK-01-...md` … `TASK-11-end-to-end-vendor-check.md`
- `plans/human-and-assertions/STATUS.md`

Nothing under `src/`, `tests/`, `specs/` or `agent_meta/` has been changed.
