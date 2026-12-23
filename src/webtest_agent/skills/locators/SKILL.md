---
name: locators
description: Load when identifying an element from page observations or deciding how to target an element reliably.
---

# Locators and Element Targeting

## Purpose

Choose stable, user-meaningful element targets using the page information available to the agent. The browser wrapper owns the actual locator implementation.

## Preferred targeting order

When the available browser tools accept a target or locator description, prefer:

1. Accessible role plus accessible name.
2. Associated label for form controls.
3. Visible text when it uniquely identifies the intended control.
4. A stable, user-visible attribute or identifier only when semantic information is insufficient and the tool supports it.

Use the most specific target that remains understandable and resilient to harmless layout or styling changes.

## Ground targets in observations

- Base target selection on the latest `read_state`/ARIA snapshot or other current observation.
- Confirm that the target refers to the intended control, not merely a similar label elsewhere.
- Include a containing region or nearby context when names repeat and the tool supports scoping.
- Re-observe after navigation, major state changes, opening/closing dialogs, or actions that may replace content.
- Do not assume an element exists because it appeared in an earlier observation.

## Ambiguous or missing targets

If multiple elements match:
- Use the surrounding page structure and labels to disambiguate.
- Prefer a more specific semantic target if supported.
- Do not select the first match arbitrarily.

If no reliable target is available:
- Refresh the page observation.
- Check whether the expected control is hidden behind a documented UI state.
- If still unresolved, report the missing/ambiguous target rather than guessing.

## Avoid brittle targeting

Avoid relying on:
- Screen coordinates or visual position.
- CSS classes that appear presentation-specific.
- Long DOM paths or implementation details.
- Positional selectors such as "the third button" unless the requirement itself identifies an ordered item and the current state proves the order.
- Text fragments that can match unrelated content.

Do not use direct DOM inspection, JavaScript evaluation, or Playwright locator APIs. The skill recommends targeting principles; only the browser wrapper can perform the operation.

## Dynamic content

For lists, tables, and search results:
- Identify the row/item by meaningful content where possible.
- Verify the relevant item before acting on it.
- Re-observe after filtering, sorting, pagination, or other content changes.
- Avoid carrying a target across a state change without confirming it still identifies the same item.

## Report locator problems precisely

Distinguish:
- Element absent from the observed page.
- Element present but ambiguous.
- Element not actionable or not currently visible.
- Observation too limited to identify the element.

These are different diagnoses and may require different next steps. Do not call a locator problem an application defect until the requirement and current page state support that conclusion.
