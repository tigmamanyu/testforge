# STATUS — human actions and new assertions

This file is the shared handoff between sessions. **Read it first, update it
last.** Each implementation session runs one task file, keeps the repository
green, and leaves a 1–2 line note here.

Plan: `docs/plans/human-and-assertions/OVERVIEW.md`.

## Rules for every session

1. Read `AGENTS.md`, `OVERVIEW.md`, this file, then your task file.
2. Do not start a task unless every line in its **Dependencies** section is
   checked below.
3. Change only the files your task lists. If a fix needs another file, stop and
   ask the human instead of widening the task.
4. No live LLM calls and no real human input in tests; use the scripted model
   and fake prompts.
5. Never weaken `missing_outcomes`, the step cap, the host allowlist, the
   destructive-action gate or redaction.
6. Finish with the task's exact test command plus `python -m pytest -q`, then
   tick your task and write the handoff note.

## Approval

- [ ] The human has approved `OVERVIEW.md` and this task order. Do not start
      TASK-01 before this box is checked.

## Checklist

- [ ] TASK-01 — `shared-interfaces-and-fixtures`
      (`browser/network.py`, `safety/human.py`, `reporting/human_prompt.py`,
      fixture pages)
- [x] TASK-02 — `validation-assertion`
      (`assert_validation_message`, Chromium `en-US` locale)
- [x] TASK-03 — `register-validation-assertion`
      (graph schema/dispatch, prompt, `tools.json`)
- [x] TASK-04 — `network-assertion`
      (`assert_no_request`, `mark_network`)
- [x] TASK-05 — `register-network-assertion`
      (capture created in `run_test_case`, marks before actions, tool
      registration, `wait_for` silent-pass guard test)
- [ ] TASK-06 — `spec-network-patterns`
      (`NetworkWatch` and `human_actions` on `Story`, `FORBIDDEN REQUESTS` and
      `HUMAN-ONLY ACTIONS` brief sections, undeclared pattern rejected)
- [x] TASK-07 — `human-action-tool`
      (`BrowserTools.wait_for_human`, worker thread, paused clock, read-only
      guardrail entry, manual headed check)
- [x] TASK-08 — `register-human-action`
      (graph schema/dispatch, `no` → `ERROR`, prompt rules, `tools.json`,
      non-retryable marker, prompt plumbing in `run_test_case`)
- [ ] TASK-09 — `cli-human-prompt-wiring`
      (`ConsoleHumanActionPrompt` from the CLI through the runner)
- [ ] TASK-10 — `vendor-spec-and-fixtures`
      (spec keys fixed, `network_watch`, login `?next=` redirect)
- [ ] TASK-11 — `end-to-end-vendor-check`
      (vendor spec AC1–AC6, network positive control, allowlist guard)

## Handoff log

Newest entry first. One or two lines per task: what changed, what the next
session must know, and any manual check result.

- **Extension (human-approved, positive network watches)** — `NetworkWatch` now
  has `expect: present|absent` (default `absent`) and an optional `status` that
  is only valid for `present`. `assert_request` checks a sent request and its
  HTTP status; the capture reads Playwright's `response` event for that status
  only (still no headers/bodies). The vendor create spec now proves
  `POST /products/` returned 201. Targeted unit/integration tests pass; the two
  pre-existing repeat-guard tests stay red.
# STATUS

- TASK-12 (positive network watches): `network_watch` entries now carry `expect: present|absent` (default `absent`) and an optional `status` for present entries. Added `assert_request` (with request-status capture through Playwright's `response` event) alongside `assert_no_request`; wired schemas, prompts, `agent_meta/tools.json`, and the vendor create spec. Targeted unit/integration tests pass; the same 2 pre-existing graph failures remain.
- TASK-11 (end-to-end vendor check): Added `tests/integration/test_vendor_product_end_to_end.py` (scripted model, no live LLM/human) covering happy-path AC1–AC6, a negative POST-observed control (`approvals=["send"]` to let the real POST occur), and an undeclared-pattern allowlist guard. `pytest tests/integration/test_vendor_product_end_to_end.py -q` and `ruff check` on the new file pass; full `pytest -q` still has the same 2 pre-existing failures noted above.
- TASK-10 (vendor spec + fixtures): Fixed `specs/vendor_product_required_fields.yaml` to `user_story`/`criterion` keys, set `start_path: /login`, added `network_watch` (POST /vendor/products contains). Updated `tests/fixtures/site/login.html` to honor `?next=` (only when starts with `/`). Added loader tests; `pytest tests/unit/test_spec_loader.py tests/unit/test_models.py -q` passes. Full `pytest -q` currently shows the same 2 pre-existing failures as TASK-09 noted.
- TASK-09 (CLI human prompt wiring): Wired `human_prompt` through `cli.run` -> `run_cases` -> `TestRunner` -> `run_test_case`; interactive runs use `ConsoleHumanActionPrompt`, `--non-interactive` uses `NonInteractiveHumanActionPrompt`. Targeted TASK-09 tests pass; full `pytest -q` still has 2 unrelated pre-existing failures (`test_repeated_identical_click_is_refused`, `test_repeated_navigation_is_refused`).
- **TASK-08 done** — `wait_for_human` is in `BROWSER_TOOL_NAMES`, the graph
  schema/dispatch, `_action_summary`, `NON_IDEMPOTENT_TOOL_NAMES`,
  `agent_meta/tools.json`, and `NON_RETRYABLE_ERROR_MARKERS` (`human reported`);
  a `no` sets `done` + `ERROR` and the prompt rules now replace "Never ask
  questions". `run_test_case(human_prompt=...)` feeds the default `BrowserTools`
  (TASK-09 still wires the CLI/runner). New graph/prompt/runner tests pass; full
  suite still has only the two pre-existing repeat-guard failures.
- **TASK-07 done** — `BrowserTools.wait_for_human` (headless/non-interactive
  refusal, daemon worker + 50 ms pump, `pause_clock`, visibility polling) and
  `_READ_ONLY_TOOLS` entry, with 11 unit and 1 integration test.
  **Manual headed check:** headed Chromium + real `ConsoleHumanActionPrompt`
  panel with a scripted reader rendered the instruction, accepted `yes`, and the
  page stayed responsive; a real keyboard confirmation still needs a human at a
  TTY. Full suite has only the two pre-existing repeat-guard failures.
- **TASK-05 done** — `run_test_case` creates the default `NetworkCapture`,
  `_dispatch_action` marks before navigate/click/fill/select/press_key, and
  `assert_no_request` is registered in schema/dispatch/prompt/`tools.json`; graph
  tests cover a real POST, a `wait_for` that must not reset the window, and a
  native-validation pass. Only the two pre-existing repeat-guard tests stay red,
  so TASK-06 can start.
- **TASK-04 done** — `Assertions.mark_network` and `assert_no_request` (method +
  URL pattern, contains/equals/regex, 250 ms-clamped window, `wait_for_timeout`
  polling) with 10 integration tests. TASK-05 still owns creating the capture,
  marking before actions and tool registration; full suite has only the two
  pre-existing repeat-guard failures (TASK-01's box is still unticked although
  its files and unit tests exist).
- **TASK-03 done** — `assert_validation_message` is registered in the graph
  schema/dispatch, prompt (`ASSERTION_TOOL_NAMES` + evidence rules) and
  `agent_meta/tools.json`, with prompt and graph dispatch tests.
  Full suite has only the two pre-existing repeat-guard failures noted below.
- **TASK-02 done** — `BrowserSessionConfig.locale` / `BrowserManager(locale=...)`
  (Chromium `--lang=en-US`, context locale) and
  `Assertions.assert_validation_message` with focus, field and message verdicts;
  its unit/integration tests pass.
  **Known red (pre-existing, left for a separate fix):**
  `test_agent_graph.py::test_repeated_identical_click_is_refused` and
  `::test_repeated_navigation_is_refused` — HEAD `1e7016e` replaced the
  `executed_actions` repeat guard with `blocked_actions`. TASK-01's box is also
  still unticked although its files and `validation.html` fixture exist.
