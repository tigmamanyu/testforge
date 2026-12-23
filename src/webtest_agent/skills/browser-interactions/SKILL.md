---
name: browser-interactions
description: Load when planning user-visible interactions with forms, navigation, controls, lists, search, dialogs, or common web workflows.
---

# Browser Interaction Patterns

## Purpose

Apply good functional-testing practices to common web UI patterns while staying strictly within the browser wrapper's capabilities.

## Supported interaction vocabulary

The v1 wrapper exposes `navigate`, `click`, `fill`, `select`, `press_key`, `wait_for`, `read_state`, and `screenshot`. Use only these tools and their registered schemas. Do not call Playwright directly or assume additional browser APIs.

## Navigation

- Navigate only to the approved application and allowed destinations.
- Verify the resulting URL or page identity using current observations and, when required, `assert_url`.
- Treat unexpected redirects, error pages, or authentication redirects as evidence to investigate.
- Do not bypass domain allowlists or navigate to unapproved external destinations.

## Forms and validation

For a documented form workflow:
1. Identify required and optional fields from the story/application documentation.
2. Use observed labels and control context to select the correct fields.
3. Enter safe, synthetic test values using `fill` where supported.
4. Use `select` for supported selection controls.
5. Submit only when the action is within guardrails and any required approval has been obtained.
6. Prove the documented success or validation result with assertion tools.

Test relevant valid and invalid inputs, required-field behavior, boundary values, and correction paths when the requirements define them. Never invent business validation rules.

## Buttons, links, and controls

- Confirm the control's purpose from its accessible name, visible text, and context.
- Prefer one deliberate action at a time when the outcome affects subsequent decisions.
- Re-observe after actions that change page state.
- For checkboxes or toggles, verify the resulting state with `assert_checked` when applicable.

## Lists, tables, and search

- Use documented search/filter/sort behavior as the test oracle.
- Identify records by meaningful visible content, not row position alone.
- Check relevant populated, empty, and no-result states.
- Verify both the resulting content and any documented count or status.
- Do not infer that a search is correct merely because the UI accepted the input.

## Dialogs and multi-step flows

- Confirm that the dialog or step is visible before interacting with it.
- Keep actions within the current supported controls.
- Verify completion, cancellation, or validation outcomes as documented.
- Do not assume support for browser-native dialogs, multiple tabs/windows, frames, hover, drag-and-drop, or download events.

## File upload and other unsupported interactions

The application guidance may describe file-upload workflows, but the current v1 browser-tool list does not include a dedicated upload operation. Do not use `setInputFiles`, filesystem access, shell commands, or direct Playwright to work around that gap. If upload testing is required, flag the missing browser capability.

Apply the same rule to downloads, clipboard, camera/microphone, geolocation, and any other interaction not explicitly exposed by the wrapper.

## Destructive or consequential actions

Deleting, paying, sending, publishing, changing permissions, or other consequential actions are governed by guardrails and approval requirements. This skill does not grant permission. If an action is blocked or requires approval, stop and follow the guardrail/human-approval flow.

## Unsupported operation rule

When a workflow needs an unavailable action:
- Do not pretend the action succeeded.
- Do not substitute an API call or direct browser automation.
- Explain the exact capability gap and its impact on the test.
