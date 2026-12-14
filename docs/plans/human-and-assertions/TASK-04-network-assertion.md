# TASK-04 — `assert_no_request` on `Assertions`

Read `STATUS.md` first. Update it last with a 1–2 line handoff note.

## 1. Goal

Add the deterministic "no matching request was sent" assertion to
`browser/assertions.py`, backed by the `NetworkCapture` from TASK-01:

```python
def mark_network(self) -> None: ...
def assert_no_request(
    self,
    method: str,
    url_pattern: str,
    *,
    mode: MatchMode = "contains",
    timeout_ms: int | None = None,
) -> AssertionResult: ...
```

The assertion passes only if no recorded request in the window matches both the
HTTP method and the URL pattern. This task adds the assertion; the graph creates
the capture, marks before actions and registers the tool in TASK-05.

## 2. Context needed

`Assertions` today:

```python
class Assertions:
    def __init__(self, session: BrowserSession, *, default_timeout_ms: int = 0,
                 redactor: SecretRedactor | None = None) -> None:
        ...
```

`_poll(check, timeout_ms)` polls `check()` with `time.sleep(0.1)` until it passes
or errors. **Do not use `_poll` for this assertion**: a sync Playwright page only
dispatches network events while a Playwright call is running, so the wait must be
`self.session.page.wait_for_timeout(ms)`.

`NetworkCapture` (TASK-01):

```python
@dataclass(frozen=True, slots=True)
class RequestRecord:
    method: str
    url: str
    resource_type: str
    started_at: float

class NetworkCapture:
    def mark(self) -> int: ...
    def since(self, mark: int) -> tuple[RequestRecord, ...]: ...
    @property
    def records(self) -> tuple[RequestRecord, ...]: ...
    def close(self) -> None: ...
```

Recorded URLs are raw. `Assertions._clip` runs `SecretRedactor.redact` before
truncating, so every URL put into evidence goes through `_clip`. Recorded
requests never contain headers or bodies.

Fixture pages available: `tests/fixtures/site/post-form.html` (a POST form to
`/vendor/products`) and `tests/fixtures/site/validation.html` (native `required`
fields; a blocked submit sends nothing).

## 3. Files

Read before changing anything:

- `src/webtest_agent/browser/assertions.py` (whole file)
- `src/webtest_agent/browser/network.py` (TASK-01)
- `tests/integration/test_assertions.py` (extend; keep existing helpers)
- `tests/fixtures/site/post-form.html`, `tests/fixtures/site/validation.html`
- `tests/integration/conftest.py` (`browser_session`, `fixture_base_url`)

Change:

1. `src/webtest_agent/browser/assertions.py`
2. `tests/integration/test_assertions.py`
3. `tests/unit/test_assertion_result.py` (only if you add a pure helper test;
   optional, see step 3)

Do not edit `browser/network.py`; if its interface is missing something, stop
and report it instead of changing the interface.

## 4. Steps

1. `Assertions`
   - Add keyword-only `network: NetworkCapture | None = None` to `__init__`;
     store it as `self.network` and initialise `self._network_mark: int | None = None`.
     Import `NetworkCapture` under `TYPE_CHECKING` to avoid a cycle.
   - `mark_network()` sets `self._network_mark = self.network.mark()` when a
     capture is configured; otherwise it does nothing. Docstring: the graph
     calls this immediately before an action that can send a request.
   - Preserve every existing method and behaviour.
2. `assert_no_request`
   - Module constants: `_NO_REQUEST_WINDOW_MS = 500`,
     `_NO_REQUEST_MIN_WINDOW_MS = 250`, `_NO_REQUEST_POLL_MS = 50`.
   - Validate first and return `error` results for tool problems:
     - no capture configured → `"network capture is not configured"`;
     - `self._network_mark is None` → `"no action has been marked yet; call an action before assert_no_request"`;
     - blank method → `"method must not be empty"`;
     - `_validate_mode(mode, url_pattern)` reports a bad mode/regex.
     Normalise the method with `.strip().upper()`.
   - Window: `timeout_ms` when given, else 500 ms; clamp to at least 250 ms so a
     model-supplied `0` cannot miss a late request. The poll budget ends the
     wait; it does not change the match rule.
   - Loop until a matching record appears or the window expires:
     `self.network.since(self._network_mark)`, filter
     `record.method == method` and `_matches(record.url, url_pattern, mode)`,
     then `self.session.page.wait_for_timeout(_NO_REQUEST_POLL_MS)`.
     Catch `PlaywrightError` and return an `error` result with
     `short_error(error)` (a closed page is a tool problem, not a pass).
   - Evidence (all through `_clip`):
     - pass: `no <METHOD> request matching <mode> '<pattern>' in the <N>ms window since the last action; observed <K> request(s)`
     - fail: `<METHOD> request matching <mode> '<pattern>' was sent in the <N>ms window since the last action: <METHOD> <url>`.
       Append up to 2 more matches as `; also <METHOD> <url>`. `K` is the number
       of records in the window, matching or not, so a wrong pattern is visible
       in the evidence.
     - The reported window is the measured elapsed time, not the requested
       budget, rounded to ms.
   - Return `self._result("assert_no_request", passed, evidence, started=started, error=...)`.
   - Docstring: the window starts at the **last action mark**, not at case start;
     a later action resets it; `wait_for` and `assert_*` calls do not reset it.
3. Integration tests — `tests/integration/test_assertions.py`
   Add a helper:

```python
def no_request_assertions(browser_session):
    capture = NetworkCapture(browser_session)
    return Assertions(browser_session, network=capture), capture
```

   Cover:
   - POST is observed and fails: navigate `/post-form.html`, `mark_network()`,
     click `#send`, `assert_no_request("POST", "/vendor/products")` → `passed is
     False`, `error is None`, evidence contains `POST` and the URL.
   - Method filter avoids a false positive: same setup,
     `assert_no_request("GET", "/vendor/products")` passes; evidence says
     `observed 1 request(s)` or more.
   - Lower-case method is normalised: `"post"` behaves like `"POST"`.
   - Native validation blocks the request: navigate `/validation.html`,
     `mark_network()`, click `#create`,
     `assert_no_request("POST", "/vendor/products")` passes.
   - No action marked: a fresh `Assertions(session, network=capture)` (no
     `mark_network`) returns `error is not None` with "no action has been
     marked".
   - No capture: plain `Assertions(session)` returns an error, not a pass.
   - Regex mode: `assert_no_request("POST", r"/vendor/products$", mode="regex")`
     after the post-form submit fails; an invalid regex (`"["`) is an error.
   - A URL containing a configured secret is redacted: use a session redactor
     that maps a placeholder to a value and a fixture URL that contains it is not
     easy here, so instead assert that the evidence never contains
     `"post_data"` or `"headers"` (the capture cannot record them).
4. Run the commands in section 6.

## 5. Out of scope

- Do not call `mark_network()` from the graph yet (TASK-05).
- Do not create or close the capture in `run_test_case` (TASK-05).
- Do not add spec-level patterns or the `network_watch` allowlist (TASK-06).
- Do not read headers, cookies, auth tokens or request bodies anywhere.
- Do not change the default timeout of any existing assertion.

## 6. Done when

```powershell
python -m pytest tests/unit/test_assertion_result.py tests/integration/test_assertions.py -q
python -m pytest -q
```

Both pass. The positive control (a real POST fails the assertion) and the
negative control (a blocked native submit passes) both exist and pass.
`STATUS.md` is updated.

## 7. Dependencies

- TASK-01 (`NetworkCapture`, fixture pages).
- TASK-02 is not required, but the validation fixture is shared.
