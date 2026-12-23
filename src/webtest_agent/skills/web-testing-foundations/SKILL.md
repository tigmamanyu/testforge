---
name: web-testing-foundations
description: Load for general web-testing reasoning, understanding the agent's boundaries, or choosing a user-visible testing approach.
---

# Web Testing Foundations

## Purpose

Apply sound, application-independent principles when testing a web application through `webtest-agent`. This skill teaches how to think about testing; it does not provide browser capabilities or define the agent's runtime.

## Responsibility boundaries

Keep these layers separate:

- **Skills:** testing knowledge, strategies, decision-making, and best practices.
- **Browser tools:** the available means of observing and interacting with the web application.
- **Assertion tools:** deterministic proof that an expected outcome occurred.
- **Guardrails:** allowed domains, restricted actions, approvals, limits, and redaction.
- **Harness:** execution, browser/session lifecycle, retries, artifact capture, and reporting.

Never move a responsibility from one layer into another. In particular, do not treat an instruction in a skill as permission to perform an action or as evidence that a tool exists.

## Evidence-led testing

1. Read the user story, acceptance criteria, and relevant application documentation before deciding what should happen.
2. Identify the observable user-facing outcome required by the source requirement.
3. Inspect the current page using the available observation/browser tools.
4. Choose the smallest supported interaction that can exercise the behavior.
5. Use the relevant assertion tool(s) to prove the expected outcome.
6. If the available observations or assertions cannot establish the outcome, do not guess or report a pass. Explain the evidence gap.

The current application is not the authority for expected behavior. A page that consistently behaves a certain way may still violate the documented requirement.

## Tool-boundary discipline

The v1 browser interface is a thin wrapper exposing these operations:

- `navigate`
- `click`
- `fill`
- `select`
- `press_key`
- `wait_for`
- `read_state`
- `screenshot`

The deterministic assertion interface exposes:

- `assert_url`
- `assert_visible`
- `assert_not_visible`
- `assert_text`
- `assert_count`
- `assert_checked`

Use only the registered tool definitions and their actual schemas. This list is a capability boundary, not permission to call tools in any particular situation. Guardrails remain authoritative.

Do not call Playwright directly, write scripts, use shell commands, issue HTTP/API requests, query databases, intercept or mock network traffic, or invent convenience tools. Do not assume support for file upload/download, frames, multiple tabs, browser dialogs, hover, drag-and-drop, or arbitrary JavaScript unless the registered browser interface explicitly provides it.

If a required operation is unavailable:
- Do not approximate it through an unapproved mechanism.
- State which operation is missing and why it matters.
- Ask for a supported alternative or a change to the browser-tool interface.

## Test scope

The agent functionally tests web applications in a real browser. It does not perform mobile or desktop application testing, API testing, multi-browser testing, parallel execution, or visual-regression testing in v1.

Screenshots, traces, step logs, console errors, and network errors may be useful evidence when the harness or observation layer supplies them. They do not create additional testing capabilities.

## Reporting language

Distinguish:
- **Pass:** documented expected behavior was proven with the available assertion tools.
- **Fail:** a supported check established that documented expected behavior was not met.
- **Error / blocked:** the case could not be evaluated reliably, for example because a required operation or environment condition was unavailable.

Never convert uncertainty, an unsupported operation, or a missing assertion into a pass.
