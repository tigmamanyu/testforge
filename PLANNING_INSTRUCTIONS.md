# Planning instructions: validation, network and human-action support

## Your job

Produce a **plan only**. Do not write or modify any source code. Stop after the plan and wait for human approval.

Before planning, read `AGENTS.md`, `PLAN.md` and the current code under `src/webtest_agent/`. Where the code differs from `PLAN.md`, follow the code and list the difference in your plan.

## Features to plan

### 1. Assert a field's native validation message

The browser's HTML5 message (e.g. "Please fill out this field.") is not part of the page, so ARIA snapshots and text assertions cannot see it.

- Add a deterministic assertion that reads the focused element's `validationMessage`.
- Inputs: expected message and, optionally, the expected field.
- Evidence: field name or label, actual message, whether it has focus, its validity state.
- Fail if no form field has focus or the message is empty or different.
- `validationMessage` is set on an invalid field even before any submit. Do not treat it alone as proof that submission was blocked.
- The text varies by browser, locale and field type. v1 targets Chromium; set the locale explicitly.
- If the app renders its own error text, the existing text assertions still apply.

### 2. Assert that no API request was sent

- Add a deterministic assertion for network traffic, e.g. `assert_no_request(method, url_pattern)`.
- Capture must start **before** the action being checked (the submit click), and cover a defined window with a short settle time after it.
- Evidence: the method and URL pattern checked, the window, and the matching requests (if any).
- A wrong pattern would pass silently. Explain how the pattern is supplied (spec or config, not guessed by the LLM) and how the plan guards against this.
- Never log request bodies or authorization headers. Run URLs through the existing redaction.

### 3. Wait for a human action

Example: uploading an image while creating or updating a product.

- Add a tool the agent calls to pause, e.g. `wait_for_human(instruction)`.
- Show the instruction in the terminal. The human acts in the browser window, then answers `yes`/`done` or `no`.
- Reuse the existing terminal approval mechanism if one is present.
- After `yes`/`done`, observe the page again and verify the action happened (e.g. the file is attached). Do not trust the reply alone.
- On `no`, end the case as `error`, not `fail`.
- Time spent waiting must not count against step, test or run timeouts.
- Requires a headed browser and an interactive terminal. Otherwise return a clear error instead of hanging.
- Waiting for input must not block Playwright event handling, or network capture may miss events.
- Confirm that the native file dialog opens for the human and is not intercepted by Playwright.
- Pause only for actions the spec marks as human, or that no tool can perform.

## Already handled: secrets

Do **not** plan a new redaction system. Any `.env` variable with the `SECRET_` prefix is redacted in logs, prompts and elsewhere. Verify how this works in the code and make sure the new tools' outputs pass through it.

## Requirements for all three features

- Register each new tool with the agent graph and update the prompt rules.
- New assertions must count as evidence for the `finish` verdict, in the same way as existing ones.
- Add each tool to `agent_meta/tools.json` with accurate hints, and emit telemetry spans for it.
- Unit and integration tests use the local fixture site and a faked LLM. No live LLM calls, and human input is simulated.
- Do not weaken existing guardrails or assertion gating.

## How to split the work

Each task will be done by **DeepSeek V4.1 Flash (free)**, one task per fresh session, with no memory of earlier sessions. Keep tasks small:

- One purpose per task.
- At most 3 source files changed, plus their tests.
- Aim for under about 200 lines of changes.
- Leaves the repository working, with tests passing.
- Define shared interfaces (signatures, result models) in the first task so later tasks do not invent their own.
- If a task breaks these limits, split it.

Each task file must be self-contained:

1. Goal
2. Context needed (relevant interfaces, copied in briefly)
3. Files to read and files to change
4. Steps
5. Out of scope
6. "Done when" checks, with the exact test command
7. Dependencies on earlier tasks

## Deliverables

- `plans/human-and-assertions/OVERVIEW.md`: design summary, task order, risks, open questions.
- `plans/human-and-assertions/TASK-01-<name>.md`, `TASK-02-<name>.md`, and so on.
- `plans/human-and-assertions/STATUS.md`: a checklist. Each session reads it first and updates it last, with a one or two line handoff note.

The final task should be an end-to-end check using the vendor product required-fields spec in `specs/`.

If anything is ambiguous, list it under open questions rather than assuming.