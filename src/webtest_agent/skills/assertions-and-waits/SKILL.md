---
name: assertions-and-waits
description: Load when choosing deterministic proof for an expected outcome or deciding whether the page needs time to settle.
---

# Assertions and Waits

## Purpose

Use the agent's deterministic assertion tools to prove outcomes and the supported wait tool to handle expected UI timing. This skill does not create new assertions or define their schemas.

## Available proof tools

Use only the registered assertion tools and their actual argument schemas:

- `assert_url`
- `assert_visible`
- `assert_not_visible`
- `assert_text`
- `assert_count`
- `assert_checked`

Select the assertion that most directly represents the acceptance criterion. Do not replace a failed assertion with a model-only judgment.

## Match the assertion to the requirement

- Navigation or destination requirement → `assert_url`.
- Required control, message, or region appears → `assert_visible`.
- Element or message must be absent → `assert_not_visible`.
- Specific user-visible content is required → `assert_text`.
- A documented number of matching items is required → `assert_count`.
- Checkbox/toggle checked state is required → `assert_checked`.

Use the narrowest assertion that proves the actual requirement. Do not assert incidental styling, arbitrary text, or implementation details unless the requirement explicitly calls for them.

## Proof discipline

- A successful click/fill/select only proves that an action was carried out; it does not prove the application accepted or saved the change.
- After an action, assert the resulting state that matters to the user.
- For a negative test, prove the documented prevention or error behavior; absence of a success message alone may be insufficient.
- If a requirement cannot be expressed with available assertion tools, flag the evidence gap. Do not invent an assertion or mark the case passed.
- Keep assertion expectations grounded in the story and application documentation, not in whatever the page happens to display.

## Waiting

Use `wait_for` only to wait for a relevant, expected UI condition or transition supported by its actual schema.

- Prefer waiting for a meaningful state over arbitrary delay.
- Wait after actions that are expected to trigger navigation, loading, validation, or asynchronous UI updates.
- Do not add waits speculatively after every action.
- Do not use waiting to conceal a wrong target, failed action, or genuine application defect.
- After the wait, observe the page and perform the relevant assertion.

Do not call Playwright `waitFor*` methods, `waitForResponse`, network-idle APIs, or fixed sleeps directly. The wrapper defines what can be awaited.

## Interpreting results

- **Assertion passes:** the specific condition was proven; continue to any remaining required checks.
- **Assertion fails:** inspect the current state and evidence. It may indicate an application failure, wrong target, stale state, or environment issue.
- **Assertion cannot run:** classify the case as blocked/error if no supported proof path exists. Do not downgrade the requirement to force a pass.

A test case passes only when all required outcomes have been proven by the assertion tools.
