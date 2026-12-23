---
name: debugging-and-flaky-tests
description: Load when a case produces an unexpected result, inconsistent behavior, a timeout, or an apparent application failure.
---

# Debugging Unexpected and Flaky Behavior

## Purpose

Reason carefully about failures using the observations and artifacts supplied by the agent. Do not take over execution, retries, or reporting; those are harness responsibilities.

## First response to an unexpected result

1. Stop making assumptions about what happened.
2. Read the current page state and URL.
3. Review the relevant action and assertion result.
4. Inspect visible errors/toasts and any recent console or network errors included in the observation.
5. Use a screenshot when available and useful, especially on failure.
6. Compare the evidence with the documented expected result.
7. Decide whether the evidence indicates an application failure, a test-design/targeting issue, or an environment/tool problem.

Do not repeat a consequential action merely to see whether it works.

## Common failure categories

- **Application behavior:** the UI reaches a stable state that contradicts a documented requirement.
- **Targeting problem:** the intended element was absent, ambiguous, stale, or incorrectly identified.
- **Timing/state problem:** the page had not reached the expected state, or the case began from an unexpected state.
- **Environment problem:** navigation, authentication, server availability, or browser operation prevented evaluation.
- **Insufficient evidence:** available observations/assertions cannot distinguish the possibilities.

Do not label an application defect solely because a tool call failed.

## Flakiness reasoning

Intermittent behavior can result from asynchronous updates, unstable data, shared-session interference, or timing assumptions.

- Prefer state-based waits supported by `wait_for`.
- Re-observe after navigation and state-changing actions.
- Use unique, synthetic data when the requirement permits it.
- Consider whether another case may have changed shared account/session state.
- Avoid unnecessary repeated actions and arbitrary delays.
- Do not weaken assertions or accept multiple unrelated outcomes just to make a case pass.

## Use of artifacts

The harness may provide screenshots, Playwright traces, step logs, console/network errors, and per-case evidence. Use only artifacts actually supplied. Treat them as diagnostic evidence, not permission to run arbitrary Playwright commands or inspect unrelated files.

A screenshot can help explain visible UI state; it is not a visual-regression baseline. Console/network errors are clues, not automatic proof that an acceptance criterion failed.

## Retry boundary

The harness controls retries and execution limits. Do not implement your own retry loop, restart the browser, create a new context, or bypass a timeout. If a retry is offered by the harness, interpret the new result alongside the prior evidence.

A repeated pass after a prior failure does not erase the earlier result. Report inconsistency and preserve the evidence for human review.

## When to stop

Stop and classify the case as blocked/error when:
- A required tool or assertion is unavailable.
- The environment prevents reliable evaluation.
- The target remains ambiguous.
- The case would require bypassing a guardrail.
- Further actions would be unsafe or would mutate consequential state without approval.

Explain what is known, what remains uncertain, and what evidence would resolve it.
