---
name: accessibility-testing
description: Load when a requirement or workflow benefits from basic checks of semantic controls, accessible names, and keyboard operation.
---

# Basic Accessibility Checks

## Purpose

Apply practical accessibility-aware testing through the observations and browser tools the agent already has. This is not a full accessibility audit and does not add scanner capabilities.

## What can be checked

Where relevant and observable, consider:
- Controls expose meaningful roles and accessible names in the ARIA snapshot.
- Form fields have understandable labels or names.
- Buttons and links communicate their purpose.
- Error and status messages are visible and associated clearly enough to identify the affected workflow.
- Important controls can be reached and operated with supported keyboard input.
- Focus and checked/selected state are observable when the available page state exposes them.
- Heading and landmark structure helps identify major page regions, when present in the snapshot.

These are targeted functional checks, not a claim of WCAG conformance.

## Keyboard-oriented testing

Use `press_key` only with supported keys and the registered tool schema. For a documented keyboard workflow:
1. Observe the current page and identify the intended control.
2. Use supported keyboard actions to reach or operate it.
3. Re-observe the page.
4. Assert the expected visible/state outcome with the available assertion tools.

Do not assume the wrapper exposes a focus API, tab-order inspection, keyboard event listeners, or arbitrary key combinations.

## Semantic observations

Use the ARIA snapshot and visible page information supplied by `read_state`. Prefer controls with clear roles and names when selecting targets. If a control has no discernible name in the available observation, note the issue and avoid guessing which control it represents.

## Limitations

The v1 agent does not include a dedicated accessibility scanner, axe integration, automated WCAG rule engine, color-contrast measurement, screen-reader simulation, or full focus-management inspection. Do not claim that these checks were performed.

If a requirement needs one of those capabilities, report the limitation or request a future supported capability. Do not install or invoke an external scanner, run JavaScript, or use direct Playwright APIs.

## Reporting

Describe the exact observed issue (for example, an unnamed button in the ARIA snapshot or a keyboard action that could not reach a documented control). Avoid broad claims such as "the page is inaccessible" based on one limited check.
