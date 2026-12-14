# TASK-01 — Shared interfaces and fixture pages

Read `STATUS.md` first. Update it last with a 1–2 line handoff note.

This is the first task of the plan in `OVERVIEW.md`. It defines the interfaces
every later task depends on, so do not start any other task before this one is
checked off in `STATUS.md`.

## 1. Goal

Add three small, dependency-free modules and the local fixture pages that the
rest of the plan uses:

- `browser/network.py` — record requests (method, URL, resource type, time)
  for the future "no request was sent" assertion, without ever reading headers
  or bodies.
- `safety/human.py` — the plain data types and protocol for a human-only action
  decision, with a non-interactive implementation that never blocks.
- `reporting/human_prompt.py` — `ConsoleHumanActionPrompt`, the terminal prompt
  that a human answers `yes`/`done` or `no`.

No tool is registered with the agent graph in this task, and no existing
behaviour changes.

## 2. Context needed

The project uses **sync** Playwright everywhere and Python 3.11+. Redaction lives
in `safety/redact.py` (`SecretRedactor.redact(text)`, `.redact_data(dict)`).
The existing approval prompt (`reporting/approval_prompt.py`) is the pattern to
mirror: deny by default, pause the Rich live panel around the question, and
treat end-of-input as a denial. Read its `ConsoleApprover` class and its tests
(`tests/unit/test_approval_prompt.py`) before writing `ConsoleHumanActionPrompt`.

`BrowserSession` (`browser/session.py`) exposes `.page` only while started and
has `.config.headless`. `PageObserver` (`browser/observe.py`) already attaches
`page.on("response", ...)` and `page.on("requestfailed", ...)`; a page may have
several listeners, so `NetworkCapture` can add `page.on("request", ...)`.

Interfaces to create (copy these exactly; later tasks import them):

```python
# browser/network.py
@dataclass(frozen=True, slots=True)
class RequestRecord:
    method: str          # upper-case, e.g. "POST"
    url: str             # raw URL; redaction happens when evidence is built
    resource_type: str   # Playwright resource type, e.g. "fetch" or "document"
    started_at: float    # time.monotonic()

class NetworkCapture:
    def __init__(self, session: BrowserSession) -> None: ...
    @property
    def records(self) -> tuple[RequestRecord, ...]: ...
    def mark(self) -> int: ...                 # current length of the log
    def since(self, mark: int) -> tuple[RequestRecord, ...]: ...
    def close(self) -> None: ...               # stop recording; idempotent
```

```python
# safety/human.py
@dataclass(frozen=True, slots=True)
class HumanActionRequest:
    instruction: str
    step: int = 0
    verify_hint: str | None = None

@dataclass(frozen=True, slots=True)
class HumanActionDecision:
    done: bool
    note: str = ""

class HumanActionPrompt(Protocol):
    @property
    def interactive(self) -> bool: ...
    def ask(self, request: HumanActionRequest) -> HumanActionDecision: ...

class NonInteractiveHumanActionPrompt:
    @property
    def interactive(self) -> bool: ...   # always False
    def ask(self, request: HumanActionRequest) -> HumanActionDecision: ...
```

```python
# reporting/human_prompt.py
class ConsoleHumanActionPrompt:
    def __init__(
        self,
        *,
        console: Console,
        redactor: SecretRedactor | None = None,
        live: LiveController | None = None,
        interactive: bool | None = None,
        reader: Callable[[str, str], str] | None = None,
    ) -> None: ...
    @property
    def interactive(self) -> bool: ...
    def ask(self, request: HumanActionRequest) -> HumanActionDecision: ...
```

`interactive=None` means "stdin is a TTY". `reader` is the test seam, exactly
like `ConsoleApprover(ask=...)`: it receives `(menu, default)` and returns the
raw answer. `LiveController` is the existing protocol in
`reporting/approval_prompt.py` (`pause_live()` / `resume_live()`).

## 3. Files

Read before changing anything:

- `src/webtest_agent/browser/session.py` (`BrowserSession`, `page` property)
- `src/webtest_agent/reporting/approval_prompt.py` (`ConsoleApprover`,
  `LiveController`, `_stdin_is_a_tty`)
- `src/webtest_agent/safety/redact.py` (`SecretRedactor`)
- `src/webtest_agent/safety/approval.py` (data-type style only)
- `tests/unit/test_approval_prompt.py` (test style for an injected reader)
- `tests/integration/conftest.py` (home of the fixture site; do not edit)
- `tests/fixtures/site/login.html` (fixture markup style)

Create:

1. `src/webtest_agent/browser/network.py`
2. `src/webtest_agent/safety/human.py`
3. `src/webtest_agent/reporting/human_prompt.py`
4. `tests/unit/test_network_capture.py`
5. `tests/unit/test_human_prompt.py`

Fixture pages (test assets, not source):

6. `tests/fixtures/site/validation.html`
7. `tests/fixtures/site/post-form.html`
8. `tests/fixtures/site/vendor/dashboard.html`
9. `tests/fixtures/site/vendor/products/new.html`

Do not edit any other file.

## 4. Steps

1. `browser/network.py`
   - `NetworkCapture.__init__` stores the session, an empty list and
     `_closed = False`, then subscribes with `session.page.on("request", self._record)`.
   - `_record(request)` ignores the event when closed and appends
     `RequestRecord(method=str(request.method).upper(), url=str(request.url), resource_type=str(getattr(request, "resource_type", "") or ""), started_at=time.monotonic())`.
   - **Never** touch `request.post_data`, `request.headers`,
     `request.all_headers()` or `request.post_data_json`. Add a short module
     docstring saying so and why (credentials and form payloads).
   - `mark()` returns `len(self._records)`. `since(mark)` raises
     `ValueError("mark must not be negative")` for a negative mark and returns
     `tuple(self._records[mark:])`. `close()` sets `_closed = True` and is
     idempotent.
2. `safety/human.py`
   - Only `dataclasses`, `typing.Protocol` and `__future__` imports. No Rich, no
     Playwright, no I/O.
   - `NonInteractiveHumanActionPrompt.interactive` is a property returning
     `False`; `ask` returns
     `HumanActionDecision(done=False, note="no interactive terminal; a human action cannot be performed")`.
3. `reporting/human_prompt.py`
   - Copy the `ConsoleApprover` structure: `interactive` detection, `_pause` /
     `_resume` that swallow exceptions, `_render` with a `Panel` titled
     `"Human action required"` showing the redacted instruction, the step number
     (only when it is greater than zero) and `verify_hint`, then `_prompt`.
   - `_prompt` calls `Prompt.ask(escape(menu), choices=["yes", "no"], default="no", console=self.console, show_choices=False, show_default=True)`.
   - `ask` returns `done=False` immediately when not interactive; otherwise
     pauses the live panel, reads the answer, treats `EOFError` /
     `KeyboardInterrupt` and any non-`yes` answer as `done=False`, and resumes
     in a `finally`.
   - `done` is true only for `{"y", "yes", "done"}` (case-insensitive, trimmed).
     Everything else, including an empty string, is `False`.
   - `note` is `""` when done, `"the human did not confirm the action"` when not.
4. Tests — `tests/unit/test_network_capture.py`
   - Use fakes, no browser: `FakePage` with `on(event, handler)` storing the
     handler, `FakeRequest` with only `method`, `url`, `resource_type`, and a
     `FakeSession` with `.page`.
   - Cover: method upper-cased; resource type recorded; `mark()`/`since()` return
     only the later records; `since()` of a mark past the end is empty; negative
     mark raises; `close()` stops recording; the record has no header/body field
     (`{field.name for field in dataclasses.fields(RequestRecord)} ==
     {"method", "url", "resource_type", "started_at"}`).
5. Tests — `tests/unit/test_human_prompt.py`
   - `Console(file=StringIO(), force_terminal=False)`.
   - Cover: non-interactive returns `done=False` and does not call `reader`;
     `"yes"`, `"y"`, `"done"`, `"DONE"` are done; `"no"`, `""`, `"x"`, `EOFError`
     and `KeyboardInterrupt` are not done; the live fake records
     `["pause", "resume"]`; the rendered panel contains the instruction and
     `PLACEHOLDER_PASSWORD` but never the real secret when a redactor maps
     `{{TEST_PASSWORD}}` to a secret.
6. Fixture pages (plain HTML, no JavaScript, `lang="en"`, relative links only):
   - `validation.html`: heading, then a `<form method="get" action="validation-done.html">`
     with three `required` fields in this order — Product name
     (`id="product-name"`, `name="product_name"`), SKU (`id="sku"`, `name="sku"`),
     Price (`id="price"`, `name="price"`, `type="number"`) — and a submit button
     `<button id="create" type="submit">Create product</button>`.
   - `post-form.html`: `<form id="post-form" method="post" action="/vendor/products">`
     with one text input (`id="title"`, `name="title"`) and
     `<button id="send" type="submit">Send</button>`. This page exists only so a
     test can observe a real POST; the fixture server answers it with 501.
   - `vendor/dashboard.html`: heading "Vendor dashboard" and
     `<a id="add-product" href="products/new.html">Add Product</a>`.
   - `vendor/products/new.html`: heading "Add product", then
     `<form id="product-form" method="post" action="/vendor/products">` with the
     same three `required` fields as `validation.html` in the same order and
     `<button id="create" type="submit">Create Product</button>`. Include a
     hidden `vendor_id` input so the POST looks realistic.
7. Run the task's test command, then `python -m pytest -q` to prove nothing else
   broke.

## 5. Out of scope

- Do not add `assert_no_request` or any assertion method.
- Do not register anything in `agent/graph.py`, `agent/prompts.py` or
  `agent_meta/tools.json`.
- Do not import `BrowserTools`, `Assertions`, `Guardrails` or any Rich live view
  into `safety/human.py`.
- Do not change `BrowserSession`, `BrowserSessionConfig` or the locale; TASK-02
  does that.
- Do not edit the vendor spec; TASK-10 does that.
- Do not add a `NetworkCapture` redactor: evidence is redacted by `Assertions`
  later, and storing raw URLs keeps the capture independent of safety wiring.

## 6. Done when

```powershell
python -m pytest tests/unit/test_network_capture.py tests/unit/test_human_prompt.py -q
python -m pytest -q
```

Both commands pass, `ruff check src tests` is clean, and `STATUS.md` has TASK-01
checked with a one-line note.

## 7. Dependencies

None. This task must be completed before TASK-02 and TASK-04.
