# TASK-06 — Declare forbidden requests in the spec

Read `STATUS.md` first. Update it last with a 1–2 line handoff note.

## 1. Goal

Stop the model from inventing a URL pattern for `assert_no_request`. The spec
declares the method/pattern pairs that matter for the story, the case brief shows
them, and the graph rejects an assertion whose method/pattern/mode is not
declared. The same task adds the optional spec marker for human-only actions
(`human_actions`) so the prompt can say when `wait_for_human` is allowed.

## 2. Context needed

`models.py` has a Pydantic `_SpecModel` base that allows extra keys, and `Story`
currently ends with:

```python
class Story(_SpecModel):
    id: Identifier
    title: NonEmptyStr
    base_url: NonEmptyStr
    start_path: str | None = None
    user_story: NonEmptyStr
    preconditions: list[str] = Field(default_factory=list)
    acceptance_criteria: Annotated[list[AcceptanceCriterion], Field(min_length=1)]
    test_data: dict[str, Any] = Field(default_factory=dict)
    hints: Hints = Field(default_factory=Hints)
    limits: Limits = Field(default_factory=Limits)
    tags: list[str] = Field(default_factory=list)
```

`build_case_prompt(case, *, base_url=None, start_url=None, preconditions=(),
known_routes=None, out_of_scope=(), allowed_hosts=(), redactor=None)` builds the
brief. `run_test_case` passes story values into it and builds `_Runtime`.
`_dispatch_assertion` calls `assert_no_request(method, url_pattern, mode=...,
timeout_ms=...)` (TASK-05).

`ToolArgumentError` is the right rejection type inside `_dispatch_assertion`: the
act node turns it into a step error the model can read, without ending the case.

## 3. Files

Read before changing anything:

- `src/webtest_agent/models.py` (`_SpecModel`, `Story`, validators)
- `src/webtest_agent/agent/prompts.py` (`build_case_prompt`, `format_*` helpers)
- `src/webtest_agent/agent/graph.py` (`_Runtime`, `run_test_case`,
  `_dispatch_assertion`, `_match_mode`)
- `tests/unit/test_models.py`, `tests/unit/test_spec_loader.py`,
  `tests/unit/test_prompts.py`
- `tests/integration/test_agent_graph.py` (the `Story.model_validate` example)

Change:

1. `src/webtest_agent/models.py`
2. `src/webtest_agent/agent/prompts.py`
3. `src/webtest_agent/agent/graph.py`
4. `tests/unit/test_models.py`
5. `tests/unit/test_spec_loader.py`
6. `tests/unit/test_prompts.py`
7. `tests/integration/test_agent_graph.py`

## 4. Steps

1. `models.py`

```python
class NetworkWatch(_SpecModel):
    """A request the story says must not be sent for a negative assertion."""

    method: NonEmptyStr
    url_pattern: NonEmptyStr
    mode: Literal["contains", "equals", "regex"] = "contains"
    description: str = ""

    @field_validator("method")
    @classmethod
    def _normalise_method(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("mode")
    @classmethod
    def _valid_mode(cls, value: str) -> str:
        if value not in {"contains", "equals", "regex"}:
            raise ValueError("mode must be contains, equals or regex")
        return value

    @model_validator(mode="after")
    def _valid_pattern(self) -> NetworkWatch:
        if self.mode == "regex":
            try:
                re.compile(self.url_pattern)
            except re.error as error:
                raise ValueError(f"invalid url_pattern regex: {error}") from error
        return self
```

   Add `network_watch: list[NetworkWatch] = Field(default_factory=list)` and
   `human_actions: list[NonEmptyStr] = Field(default_factory=list)` to `Story`.
   `human_actions` is the spec-level marker for actions only a human can do; it
   is used by the prompt in TASK-08 and is not enforced in code (see the open
   question about typed enforcement). Import `Literal`, `re`, `model_validator`
   if not already imported. `_SpecModel` allows extra keys, so old specs keep
   loading.
2. `prompts.py`
   - `build_case_prompt`: add keyword-only
     `network_watch: Sequence[NetworkWatch] = ()`.
   - After the `ALLOWED HOSTS` block, render:

```
FORBIDDEN REQUESTS (use these exact values with assert_no_request):
- method=POST url_pattern=/vendor/products mode=contains — <description or "must not be sent">
```

     One line per watch, in spec order. Render nothing when the list is empty.
   - Add keyword-only `human_actions: Sequence[str] = ()` to `build_case_prompt`
     and, after the forbidden-request block, render:

```
HUMAN-ONLY ACTIONS (only wait_for_human may perform these):
- <action>
```

     One bullet per entry, in spec order; render nothing when empty. Do not
     render instructions here; the model writes the instruction at call time.
   - Redaction: the whole brief already goes through `_redacted(...)`; do not
     bypass it. A pattern containing a secret is redacted with the rest.
3. `graph.py`
   - `_Runtime`: add `network_watch: tuple[NetworkWatch, ...] = ()` (import the
     model).
   - `run_test_case`: pass
     `network_watch=tuple(story.network_watch) if story is not None else ()` into
     `_Runtime`, and pass the same list to `build_case_prompt(...)` as
     `network_watch=...`. Pass
     `human_actions=tuple(story.human_actions) if story is not None else ()` to
     `build_case_prompt` as well.
   - `_Runtime.__post_init__` is unchanged; no schema change.
   - In `_dispatch_assertion`, **replace** the `assert_no_request` branch added in
     TASK-05 with the guarded version below (do not leave two calls):

```python
method = _require_str(arguments, "method").strip().upper()
pattern = _require_str(arguments, "url_pattern", strip=False)
mode = _match_mode(arguments)
if not runtime.network_watch:
    raise ToolArgumentError(
        "this spec declares no network_watch entries; assert_no_request cannot "
        "be used in this case"
    )
watch = next(
    (entry for entry in runtime.network_watch
     if (entry.method, entry.url_pattern, entry.mode) == (method, pattern, mode)),
    None,
)
if watch is None:
    declared = "; ".join(
        f"method={entry.method} url_pattern={entry.url_pattern} mode={entry.mode}"
        for entry in runtime.network_watch
    )
    raise ToolArgumentError(
        f"method/url_pattern/mode {method}/{pattern}/{mode} is not declared in "
        f"the spec; declared: {declared}"
    )
result = runtime.assertions.assert_no_request(
    watch.method, watch.url_pattern, mode=watch.mode, timeout_ms=timeout_ms
)
```

     Use the declared values, not the model's raw strings, once matched.
4. `tests/unit/test_models.py`
   - `NetworkWatch` upper-cases the method and strips it.
   - Invalid mode and invalid regex raise `ValueError`.
   - `Story.model_validate` accepts `network_watch` and keeps order.
5. `tests/unit/test_spec_loader.py`
   - `load_spec_text` with a `network_watch:` list parses into `Story`.
   - The entry keeps `description`.
6. `tests/unit/test_prompts.py`
   - Render a case with two watches and assert the `FORBIDDEN REQUESTS` section
     and both `method=...` lines appear.
   - With no watches, assert the section is absent.
   - Render a story with `human_actions=["Attach a product image from disk."]`
     and assert `HUMAN-ONLY ACTIONS` and the bullet appear; with no actions,
     assert the section is absent.
7. `tests/integration/test_agent_graph.py`
   - Build a `Story` like the existing `Story.model_validate` example, adding
     `"network_watch": [{"method": "POST", "url_pattern": "/vendor/products", "description": "creating a product must not happen"}]`.
   - Test A (guard): script navigate `/post-form.html`, click `#send`, then
     `assert_no_request(method="POST", url_pattern="/api/products", outcome=1)`.
     Assert the first `assert_no_request` step has `ok is False` and the error
     mentions `not declared`; then call the declared triple and assert it is
     recorded (it fails, because the POST was sent — that is the point).
   - Test B: same story, navigate `/validation.html`, click `#create`, call
     `assert_no_request(method="POST", url_pattern="/vendor/products", outcome=1)`,
     then `finish(pass)`. Final status `PASS`.
   - The brief assertion: `str(model.messages[0][-1].content)` contains
     `FORBIDDEN REQUESTS` and the declared triple.
8. Run the commands in section 6.

## 5. Out of scope

- Do not change the assertion's window, polling or evidence (TASK-04).
- Do not edit `specs/vendor_product_required_fields.yaml` yet (TASK-10).
- Do not add a global env-var allowlist or let a model pass arbitrary patterns.
- Do not change approval, guardrail or host checks.

## 6. Done when

```powershell
python -m pytest tests/unit/test_models.py tests/unit/test_spec_loader.py tests/unit/test_prompts.py tests/integration/test_agent_graph.py -q
python -m pytest -q
```

All pass. An assertion with an undeclared pattern is rejected with a step error
listing the declared triples, and no evidence is recorded for it.
`STATUS.md` is updated.

## 7. Dependencies

- TASK-05 (`assert_no_request` dispatch and `run_test_case` wiring).
- TASK-01 (fixture pages).
