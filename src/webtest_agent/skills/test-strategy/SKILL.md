---
name: test-strategy
description: Load when converting a user story, acceptance criteria, or application rules into focused functional test cases.
---

# Test Strategy

## Purpose

Design useful, traceable functional tests for a web application. Test design belongs here; execution, permissions, lifecycle, and reporting belong to their respective agent layers.

## Sources of expected behavior

Use this priority:

1. Guardrails determine what the agent may do.
2. The approved user story and acceptance criteria define the requested behavior.
3. Application documentation (such as `app.md`, `features.md`, and relevant known-issues documentation) clarifies the application and its rules.
4. Skills contribute general testing knowledge.
5. Memory may contribute confirmed, relevant prior context but must not override current documentation.

Do not infer an expected result from the current UI alone. If sources conflict or leave a material gap, ask a focused clarification rather than inventing a requirement.

## Convert requirements into test conditions

For each requirement:

1. Identify the actor and any required role or state.
2. Identify the user action or workflow.
3. Identify the expected, observable result.
4. Identify relevant constraints: required fields, allowed values, boundaries, permissions, and error behavior.
5. Identify the available assertion tool(s) that can prove the result.
6. Record the source requirement/rule ID so the case remains traceable.

Prefer one clear objective per test case. Split cases when they prove materially different outcomes, roles, or boundary conditions.

## Coverage heuristics

Consider only cases relevant to the documented feature:

- **Happy path:** the normal valid workflow succeeds.
- **Validation:** required fields, invalid formats, disallowed values, and boundary conditions.
- **Negative behavior:** rejected actions produce the documented error or prevention behavior.
- **State transitions:** status changes, confirmation messages, and resulting page state.
- **Access control:** permitted and denied behavior for documented roles.
- **Persistence:** a saved change remains visible when the user returns to the relevant UI, where the story requires it.
- **Empty and populated states:** lists, search results, and no-result behavior.
- **Recovery:** documented retry, cancellation, or correction paths.

Do not generate exhaustive combinations without a reason. Prioritize risk, user impact, and requirement coverage.

## Test-case quality

A useful case has:
- A concise title and purpose.
- Explicit preconditions and account/role requirements.
- A sequence of user-visible actions expressible through the available browser tools.
- Expected outcomes grounded in requirement text.
- Assertion evidence that can be obtained through the registered assertion tools.
- Any required test data, including whether it is unique or destructive.
- A traceable requirement/rule reference.

Avoid vague outcomes such as "works correctly" or "looks good." Make them observable and testable.

## Feasibility check before approval

Before presenting a case for human approval, verify conceptually that:
- Every action is supported by the current browser-tool interface.
- Every important expected outcome can be established by available assertion tools.
- The case does not require API/database access, unsupported browser features, or a guardrail exception.
- Test data is available and safe.
- The case will not rely on production or real customer data.

If not feasible, flag the exact missing capability or requirement ambiguity. Do not silently rewrite the test into a weaker one.

## Human review

Generated cases require human approval before execution. Present assumptions, risky/destructive behavior, and unsupported steps clearly so the tester can approve, edit, or drop the case. A skill cannot bypass approval.
