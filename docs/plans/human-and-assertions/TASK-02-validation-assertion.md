# TASK-02 — Native validation-message assertion

Read `STATUS.md` first. Update it last with a 1–2 line handoff note.

## 1. Goal

Add `Assertions.assert_validation_message(...)` and make the Chromium locale
explicit (`en-US`) so the browser's native validation text is deterministic.
This task adds the assertion only; registering it with the agent graph is
TASK-03.

The assertion reads `document.activeElement` and its `validationMessage`. It
passes only when a form field is focused, the focused field is the expected one
(when one is named), the message is non-empty, and the message matches.

## 2. Context needed

`browser/assertions.py` already provides the pattern to follow:
`AssertionResult`, `Assertions._poll`, `_substitute`, `_clip`, `_result`,
`_validate_mode`, `_matches`, `MatchMode`. `_poll` runs `check()` once and then
polls until pass/error/timeout. A **normal mismatch** returns `passed=False`;
`error` is reserved for tool problems (bad selector, browser error).

`browser/session.py` today:

```python
@dataclass(slots=True)
class BrowserSessionConfig:
    headless: bool = True
    step_timeout_s: float = 15.0
    base_url: str | None = None
    viewport_width: int = 1280
    viewport_height: int = 720
    trace_path: Path | None = None
    slow_mo_ms: int = 0

class BrowserManager:
    def __init__(self, *, headless: bool = True, slow_mo_ms: int = 0) -> None: ...

# BrowserSession.start() calls:
context = manager.browser.new_context(viewport={...})
# standalone sessions build: BrowserManager(headless=..., slow_mo_ms=...)
```

The fixture site (created by TASK-01) has
`tests/fixtures/site/validation.html` with three `required` fields in order:
`#product-name` (`name="product_name"`), `#sku`, `#price`, and a submit button
`#create`. Chromium's `en-US` message for an empty required text input is
`Please fill out this field.`

`to_locator(page, selector)` (`browser/selectors.py`) accepts CSS, `role=...`
and `text=...` selectors. Use
`locator.evaluate_all("(els) => els.some((el) => el === document.activeElement)")`
to check which element is focused.

## 3. Files

Read before changing anything:

- `src/webtest_agent/browser/assertions.py` (whole file — it is the pattern)
- `src/webtest_agent/browser/session.py` (whole file)
- `src/webtest_agent/browser/selectors.py` (`to_locator`)
- `tests/unit/test_assertion_result.py`
- `tests/unit/test_browser_session.py`
- `tests/integration/test_assertions.py`
- `tests/fixtures/site/validation.html` (created in TASK-01)

Change:

1. `src/webtest_agent/browser/session.py`
2. `src/webtest_agent/browser/assertions.py`
3. `tests/unit/test_browser_session.py`
4. `tests/integration/test_assertions.py` (extend; do not rewrite)

## 4. Steps

1. Locale in `browser/session.py`
   - `BrowserSessionConfig`: add `locale: str = "en-US"`. In `__post_init__`,
     strip it and raise `ValueError("locale must be a non-empty string")` when
     the stripped value is empty.
   - `BrowserManager.__init__`: add keyword-only `locale: str = "en-US"`, apply
     the same validation, store it, and launch Chromium with
     `args=[f"--lang={self.locale}"]` (keep `headless` and `slow_mo`).
   - `BrowserSession.start()`: standalone sessions pass
     `locale=self.config.locale` to `BrowserManager(...)`; `new_context(...)`
     always passes `locale=self.config.locale`. A borrowed manager keeps its own
     process locale; the context locale still applies.
   - Update the module docstring: the locale is fixed so native messages are
     predictable; v1 is Chromium + `en-US`.
2. `Assertions.assert_validation_message`

```python
def assert_validation_message(
    self,
    expected: str,
    *,
    field: str | None = None,
    mode: MatchMode = "equals",
    timeout_ms: int | None = None,
) -> AssertionResult:
```

   - Start with `expected = self._substitute(expected)` and
     `_validate_mode(mode, expected)`; return an `error` result on an invalid
     mode/regex.
   - Read focus state with one `page.evaluate(_FOCUS_SCRIPT)`. The script
     returns a dict; return only these keys:
     `focused` (bool), `isFormField` (bool), `tag`, `type`, `name`, `id`,
     `label` (joined `el.labels` text), `message` (`el.validationMessage`),
     `valid` (`el.validity.valid`), `willValidate`.
     Treat `input/select/textarea` as form fields, except
     `input[type=hidden|button|submit|reset|image]`. `_FOCUS_SCRIPT` is a
     module-level constant in `assertions.py`.
   - Verdicts, in this order:
     1. no element focused (or `activeElement` is `body`) → fail,
        `"no form field is focused"`;
     2. focused element is not a form field → fail,
        `"focused element <tag> is not a form field"`;
     3. `field` is supplied and the focused element is not one of its matches
        → fail, `"focused field does not match <field>"`. A selector that
        matches nothing is a fail, not an error;
     4. `message` is empty → fail, `<description> reports no validation message`;
     5. otherwise `passed = _matches(message, expected, mode)`.
   - Evidence: `<description>: validationMessage '<actual>' <matches|does not match> <mode> '<expected>' (validity.valid=<bool>)`
     where `<description>` is
     `focused field name='<name>' label='<label>'` (omit `label=''` when
     empty). All evidence goes through `self._clip`, which redacts first.
   - A `PlaywrightError` while reading focus or evaluating `field` returns an
     `error` result with `short_error(error)`.
   - Docstring must state: Chromium sets `validationMessage` on an invalid field
     even before a submit is attempted, so a passing call does not by itself
     prove that submission was blocked. Pair it with `assert_url`,
     `assert_text` or `assert_no_request` (registered in TASK-03/TASK-05).
3. Unit tests — `tests/unit/test_browser_session.py`
   - Default `locale == "en-US"`.
   - `BrowserSessionConfig(locale="")` and `BrowserSessionConfig(locale="  ")`
     raise `ValueError` (add `{"locale": ""}` to the existing parametrized bad
     values test).
   - `BrowserManager(locale="")` raises `ValueError`.
4. Integration tests — `tests/integration/test_assertions.py`
   Add a local helper `validation_assertions(browser_session)` that returns
   `Assertions(browser_session)`. Each test navigates to `/validation.html`
   first.
   - Pass: click `#create` (empty form), then
     `assert_validation_message("Please fill out this field.", field="#product-name")`
     passes; evidence contains `product_name`, the message and
     `validity.valid=false`.
   - Wrong message: same setup, expected `"This field is required."` fails with
     `passed is False` and `error is None`.
   - Wrong field: after clicking `#create`, pass `field="#sku"` → fails.
   - No focus: navigate to `/validation.html` and assert immediately (no click)
     → fails with `"no form field is focused"`.
   - Before submit: click `#product-name`, then assert → passes. Add a comment
     that this is why the assertion alone cannot prove a blocked submit.
   - Focus moves: after clicking `#create` with `#product-name` filled, the
     message appears on `#sku`; asserting `field="#product-name"` fails and
     `field="#sku"` passes.
   - Invalid selector `/^[/` → `error is not None` (tool error, not a failed
     assertion).
5. Run the commands in section 6.

## 5. Out of scope

- Do not register the tool in `agent/graph.py`, `agent/prompts.py` or
  `agent_meta/tools.json` (TASK-03).
- Do not add a `BROWSER_LOCALE` env var or a CLI flag; v1 fixes `en-US`.
- Do not add the no-request assertion or network capture wiring.
- Do not change `_poll` semantics or any existing assertion.
- Do not assert exact messages for `number`, `select` or `checkbox` inputs; v1
  only pins the required-text case.

## 6. Done when

```powershell
python -m pytest tests/unit/test_assertion_result.py tests/unit/test_browser_session.py tests/integration/test_assertions.py -q
python -m pytest -q
```

Both pass. `STATUS.md` records TASK-02 as done.

## 7. Dependencies

- TASK-01 (fixture `validation.html`).
- Do not start if TASK-01 is unchecked in `STATUS.md`.
