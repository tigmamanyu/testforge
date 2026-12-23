---
name: test-data-management
description: Load when choosing test inputs, handling records created by a workflow, or assessing data safety and repeatability.
---

# Test Data Management

## Purpose

Use safe, understandable, repeatable data for UI-level functional tests. The harness and configured environment own data provisioning and cleanup.

## Data sources

The agent's input may include test data from a local file and approved configuration. Use only data explicitly provided for the run.

- Do not invent real identities, payment details, or sensitive personal information.
- Prefer synthetic values clearly intended for testing.
- Do not use production data or real customer data.
- Treat secrets and credentials as sensitive even when supplied in a test-data file.
- Do not copy secrets into screenshots, logs, traces, memory, or reports.

## Choosing test values

- Match formats and constraints documented for the field.
- Use distinct values when uniqueness is required and the source permits generating synthetic values.
- Keep values simple and recognizable so they can be identified in the UI.
- Avoid values that trigger real communications, payments, publishing, or external side effects unless explicitly approved and permitted by guardrails.
- Use boundary and invalid values only when the requirement calls for them.

Do not assume a field's validation rules from its label or placeholder alone; use application documentation or ask for clarification.

## State-changing workflows

Before creating, editing, or deleting a record:
1. Confirm the case requires the state change.
2. Identify the record and expected postcondition.
3. Check whether the action is destructive or consequential under the guardrails.
4. Obtain any required human approval.
5. Use only supported browser tools.
6. Prove the documented result with assertion tools.

Do not use APIs, SQL, database consoles, fixtures, shell commands, or backend scripts to seed, inspect, or clean data. API and database testing/setup are outside the v1 agent's scope.

## Repeatability and shared state

A story run may use a shared browser session across cases. Account and application data may therefore be affected by earlier cases.

- Be aware of case preconditions and any known starting state.
- Avoid depending on records created by another case unless the dependency is explicit.
- Prefer cases that can identify their own test records by unique, synthetic values.
- Flag cases that alter shared permissions, credentials, or other state in ways that may affect later cases.
- Do not implement cleanup, resets, or case ordering; the harness/generator owns those decisions.

## Cleanup

Do not assume that data can be safely deleted after a test. Cleanup may itself be destructive and must follow the guardrails and harness design. If the test requires cleanup but no approved UI path or tool is available, report the limitation rather than using an API or database workaround.

## Data-related failure diagnosis

Distinguish:
- Test data missing or invalid.
- A uniqueness conflict caused by reused data.
- Existing application state that violates a precondition.
- The application accepting/rejecting data contrary to documented rules.
- A cleanup or reset operation that is unavailable.

Do not classify a data setup problem as an application defect without evidence.
