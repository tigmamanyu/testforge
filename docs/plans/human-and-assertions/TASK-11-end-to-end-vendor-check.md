# TASK-11 — End-to-end check with the vendor required-fields spec

Read `STATUS.md` first. Update it last with a 1–2 line handoff note.

This is the final acceptance task. It runs the real
`specs/vendor_product_required_fields.yaml` through the agent graph against the
local fixture replica with a scripted model (no live LLM, no real human). It
proves AC1–AC6 with the new assertions.

## 1. Goal

Create `tests/integration/test_vendor_product_end_to_end.py` with:

1. a happy-path run of the vendor spec, where the model follows the flow and
   every one of AC1–AC6 gets exactly one passing assertion;
2. a negative control that proves the declared `network_watch` pattern is not
   vacuous: a real POST to `/vendor/products` makes `assert_no_request` fail;
3. a guard that an undeclared pattern is rejected (the allowlist) without
   touching the graph code.

Only the new test file changes. If a test exposes a real bug in an earlier
task, fix it in the owning file and say so in `STATUS.md`; do not weaken the
assertion or the test to make it pass.

## 2. Context needed

Spec after TASK-10:

```yaml
id: vendor-product-required-fields
start_path: /login
user_story: As a vendor, ...
acceptance_criteria:
  - {id: AC1, criterion: "After a successful login, the vendor lands on /vendor/dashboard."}
  - {id: AC2, criterion: "Clicking \"Add Product\" on the dashboard opens /vendor/products/new."}
  - {id: AC3, criterion: "With every required field empty, clicking \"Create Product\" does not submit ... stays on /vendor/products/new."}
  - {id: AC4, criterion: "... browser validation message \"Please fill out this field.\" on the first empty required field in form order, and that field receives focus."}
  - {id: AC5, criterion: "... a later one is empty, the message appears on that later field, the first one still missing."}
  - {id: AC6, criterion: "While any required field is empty, no create-product API request is sent."}
network_watch:
  - {method: POST, url_pattern: /vendor/products, mode: contains}
```

Fixture replica (TASK-01 and TASK-10):

| URL | Content |
|---|---|
| `/login.html?next=/vendor/dashboard.html` | form GET with `#username`, `#password`, `#login`; the script posts to `next` |
| `/vendor/dashboard.html` | heading and `<a id="add-product" href="products/new.html">` |
| `/vendor/products/new.html` | form `#product-form` POST to `/vendor/products`; required `#product-name`, `#sku`, `#price` in order; `#create` |
| `/post-form.html` | form POST to `/vendor/products` with `#send` |

Graph behaviour to rely on:

- `run_test_case` opens `story.start_path` before the first observation and
  renders the numbered acceptance criteria as expected outcomes in brief order.
- `assert_no_request` must match a `network_watch` triple exactly (method
  upper-cased, pattern string, mode); the triple above is declared.
- The request window starts at the last action mark. `fill`, `click`, `navigate`
  mark; `wait_for` and `assert_*` do not. So an `assert_no_request` placed after
  several assertions still covers the preceding `Create Product` click.
- `finish(pass)` requires one passing assertion per outcome number.

`ScriptedModel` and `guardrails_for` exist in `tests/integration/test_agent_graph.py`.
Either import them (`from tests.integration.test_agent_graph import ...` may not
be importable as a package) or copy the 30-line `ScriptedModel` helper into the
new file. Prefer a local copy so this file is self-contained.

`tests/integration/conftest.py` provides `browser_session` (headed? no —
headless, which is fine: `wait_for_human` is not used) and `fixture_base_url`.

## 3. Files

Read before changing anything:

- `specs/vendor_product_required_fields.yaml`
- `tests/fixtures/site/login.html`, `tests/fixtures/site/vendor/dashboard.html`,
  `tests/fixtures/site/vendor/products/new.html`,
  `tests/fixtures/site/post-form.html`
- `tests/integration/test_agent_graph.py` (`ScriptedModel`, `guardrails_for`,
  the `Story.model_validate` example)
- `tests/integration/conftest.py`
- `src/webtest_agent/spec_loader.py` (`load_spec(path, env=...)`)
- `src/webtest_agent/agent/graph.py` (`run_test_case`)
- `src/webtest_agent/models.py` (`TestCase`, `TestStatus`)

Create:

1. `tests/integration/test_vendor_product_end_to_end.py`

Change nothing else unless a real earlier bug is exposed (see section 1).

## 4. Steps

1. Module setup

```python
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from langchain_core.messages import AIMessage

from webtest_agent.agent.graph import run_test_case
from webtest_agent.browser.session import BrowserSession
from webtest_agent.models import TestCase as CaseModel
from webtest_agent.models import TestStatus as Status
from webtest_agent.safety.guardrails import Guardrails
from webtest_agent.safety.redact import PLACEHOLDER_PASSWORD, PLACEHOLDER_USERNAME, SecretRedactor
from webtest_agent.spec_loader import load_spec

pytestmark = pytest.mark.integration
SPEC_PATH = Path(__file__).resolve().parents[2] / "specs" / "vendor_product_required_fields.yaml"
REDACTOR = SecretRedactor({PLACEHOLDER_USERNAME: "alice", PLACEHOLDER_PASSWORD: "hunter2"})
```

   Copy `ScriptedModel` (with its `call` helper) from `test_agent_graph.py`.
2. Helpers

```python
def vendor_story(fixture_base_url: str):
    story = load_spec(SPEC_PATH, env={"BASE_URL": fixture_base_url})
    return story.model_copy(
        update={
            "base_url": fixture_base_url,
            "start_path": "/login.html?next=/vendor/dashboard.html",
        }
    )

def vendor_case(story) -> CaseModel:
    return CaseModel(
        id="vendor-required-fields",
        title=story.title,
        goal=story.user_story,
        preconditions=list(story.preconditions),
        expected=[criterion.criterion for criterion in story.acceptance_criteria],
        data={"username": PLACEHOLDER_USERNAME, "password": PLACEHOLDER_PASSWORD},
    )

def guardrails_for(fixture_base_url: str) -> Guardrails:
    return Guardrails([urlsplit(fixture_base_url).netloc], redactor=REDACTOR)
```

3. Happy-path test (AC1–AC6)

   Scripted responses, in order:

```python
model.call("fill", selector="#username", value="{{TEST_USERNAME}}"),
model.call("fill", selector="#password", value="{{TEST_PASSWORD}}"),
model.call("click", selector="#login"),
model.call("assert_url", expected="/vendor/dashboard", outcome=1),
model.call("click", selector="#add-product"),
model.call("assert_url", expected="/vendor/products/new", outcome=2),
model.call("click", selector="#create"),
model.call("assert_url", expected="/vendor/products/new", outcome=3),
model.call(
    "assert_validation_message",
    expected="Please fill out this field.",
    field="#product-name",
    outcome=4,
),
model.call(
    "assert_no_request",
    method="POST",
    url_pattern="/vendor/products",
    outcome=6,
),
model.call("fill", selector="#product-name", value="Fixture widget"),
model.call("fill", selector="#sku", value="SKU-1"),
model.call("click", selector="#create"),
model.call(
    "assert_validation_message",
    expected="Please fill out this field.",
    field="#price",
    outcome=5,
),
model.call(
    "assert_no_request",
    method="POST",
    url_pattern="/vendor/products",
    outcome=6,
),
model.call(
    "finish",
    verdict="pass",
    reason="The form blocked both submits with the native message and sent no create request.",
),
```

   Run `run_test_case(case, session=browser_session, story=story, model=model,
   guardrails=guardrails_for(fixture_base_url), redactor=REDACTOR)`.

   Assert:
   - `result.status is Status.PASS`;
   - `{entry.outcome for entry in result.evidence if entry.passed} == {1, 2, 3, 4, 5, 6}`;
   - every `assert_no_request` evidence entry for outcome 6 has
     `entry.passed is True` and `"no POST request matching"` in `entry.evidence`,
     and there are two of them (after each Create click);
   - the evidence for outcome 4 mentions `product_name`;
   - no evidence or step error contains the literal `"hunter2"` (the login form
     is a GET, so the password is in the URL; `_clip`/`_scrub` must replace it
     with `{{TEST_PASSWORD}}`);
   - the model's first message contains the spec's AC4 text and
     `FORBIDDEN REQUESTS` with `method=POST url_pattern=/vendor/products`;
   - the tool sequence includes `assert_validation_message` and
     `assert_no_request`.

   Do not silently weaken any assertion if a step fails: inspect the
   `StepResult.error` list first.
4. Negative control (the declared pattern is real)

   Build a second `ScriptedModel` for a one-outcome case:

```python
model.call("navigate", url="/post-form.html"),
model.call("click", selector="#send"),
model.call(
    "assert_no_request",
    method="POST",
    url_pattern="/vendor/products",
    outcome=1,
),
model.call("finish", verdict="fail", reason="The create request was sent."),
```

   Use the same `vendor_story` (so the pattern is declared) and a one-outcome
   `CaseModel`. Assert `result.status is Status.FAIL`, the `assert_no_request`
   evidence entry has `passed is False`, and its evidence contains `POST` and the
   fixture host. This proves the passing case is not a vacuous pattern.
5. Allowlist guard (no graph edits)

   Third run: `navigate /post-form.html`, `click #send`, then
   `assert_no_request(method="POST", url_pattern="/api/does-not-exist", outcome=1)`.
   Assert the step for that tool has `ok is False` and its error contains
   `not declared`, and that no passing evidence exists for outcome 1. Then let
   the model call `finish(verdict="fail", reason="...")` and assert the case ends
   `FAIL` (a rejected assertion is not evidence).
6. Run the commands in section 6. Also run the full suite.

## 5. Out of scope

- Do not call the real vendor application; the local replica is the target.
- Do not use a live LLM or a real human. The model is scripted; no
  `wait_for_human` is needed for this spec.
- Do not change `specs/`, the fixture pages, the assertions or the graph to make
  the test pass, unless a genuine earlier bug is proven and documented.
- Do not skip or xfail the test.

## 6. Done when

```powershell
python -m pytest tests/integration/test_vendor_product_end_to_end.py -q
python -m pytest -q
python -m ruff check src tests
```

All pass. The happy path proves AC1–AC6 with six passing assertions, the
negative control proves the POST is really observed, and the allowlist guard
proves an invented pattern cannot produce a silent pass. `STATUS.md` is complete
with the final handoff note.

## 7. Dependencies

- TASK-10 (spec loads, `login.html?next=`).
- TASK-08/TASK-09 are not needed for this spec (no human action), but TASK-05 and
  TASK-06 are required for `assert_no_request`.
