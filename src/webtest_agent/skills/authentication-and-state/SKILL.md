---
name: authentication-and-state
description: Load when a test involves sign-in, sign-out, roles, permissions, session expiry, or authenticated user state.
---

# Authentication and User State

## Purpose

Design user-visible functional tests involving identity and access. Browser/session lifecycle is controlled by the harness; this skill does not create contexts, manage cookies, or persist credentials.

## Sources and credentials

- Use only test accounts and credentials supplied through the approved story/configuration or designated test-data source.
- Never ask the model to invent credentials.
- Never expose passwords, tokens, cookies, or session identifiers in prompts, screenshots, logs, traces, memory, or reports.
- Do not use production accounts or real customer data.
- Follow the guardrails for credential handling, allowed domains, and consequential actions.

## Session model

The harness owns browser lifecycle. The current intended behavior is one shared browser session per story by default, with fresh sessions when the story/tester/configuration or generated case requires one. Multiple accounts may have separate sessions. Session recovery and teardown are harness responsibilities.

Do not:
- Create or close browser contexts directly.
- Use Playwright `storageState`, cookies, local storage, or session storage APIs.
- Save or reuse sign-in state between separate story runs.
- Implement login fixtures, setup projects, or session persistence.
- Assume a case has a fresh session unless its execution context says so.

Use the session/account context provided by the harness. If the required account/session is unclear, ask or flag the ambiguity.

## Designing authentication tests

When relevant to the requirements, consider:
- Successful sign-in with valid test credentials.
- Rejection of invalid credentials with the documented message/behavior.
- Sign-out and the resulting access state.
- Access to protected pages while signed out.
- Role-specific visibility and permitted actions.
- Denial of restricted actions for a lower-privilege role.
- Session expiry or re-authentication, only when the story specifies it and the environment can safely exercise it.
- Account switching, when multiple documented roles/accounts are part of the scenario.

Do not assume product behavior such as lockout thresholds, MFA, password policy, or redirect destinations unless documented.

## Shared-session hygiene

Because cases may share a story session:
- Understand the starting state declared for the case.
- Avoid leaving the app in a partially completed workflow when the harness expects a reset.
- Do not sign out or alter account settings unless the case requires it.
- Treat changes to passwords, roles, permissions, or other session-affecting settings as high impact; such cases may need to run last or in a fresh session as decided by the generator/harness.
- If the current session appears inconsistent with the case preconditions, report the mismatch rather than silently adapting the test.

Do not implement session reset, recovery, case ordering, or retries; those belong to the harness.

## Proving access behavior

Use the current page observation and available assertion tools to verify documented outcomes:
- Protected content is visible to an authorized role.
- Restricted content/action is absent or denied to an unauthorized role.
- Sign-in/sign-out state changes as required.
- The expected destination or error state is reached.

A hidden control alone may not prove authorization if the requirement concerns direct access or server enforcement. If the available UI and assertion tools cannot establish the required security outcome, report the evidence limitation; do not attempt API or backend checks.
