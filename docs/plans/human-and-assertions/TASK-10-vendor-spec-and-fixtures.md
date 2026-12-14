# TASK-10 — Fix the vendor spec and add the login redirect

Read `STATUS.md` first. Update it last with a 1–2 line handoff note.

## 1. Goal

Make `specs/vendor_product_required_fields.yaml` actually load, and give the
fixture login page a `next` redirect so the end-to-end replica (TASK-11) can
follow the spec's flow to the vendor dashboard.

Today the spec cannot load: it uses `story:` where `models.Story` requires
`user_story:`, and `acceptance_criteria[].text:` where `AcceptanceCriterion`
requires `criterion:`. The loader does not auto-rename keys, and extra keys do
not satisfy required ones.

## 2. Context needed

`models.Story` (required fields marked):

```python
class Story(_SpecModel):
    id: Identifier
    title: NonEmptyStr
    base_url: NonEmptyStr
    start_path: str | None = None
    user_story: NonEmptyStr                 # required
    preconditions: list[str] = []
    acceptance_criteria: list[AcceptanceCriterion]   # required, min 1
    test_data: dict[str, Any] = {}
    hints: Hints = Hints()
    limits: Limits = Limits()
    tags: list[str] = []
    network_watch: list[NetworkWatch] = []   # added in TASK-06
```

`_SpecModel` allows extra keys, so `flow:` and `constraints:` are accepted but
ignored by the agent brief. Do not delete them: they document the intent for the
human and the final task.

`load_spec(path, env=...)` expands `${NAME}` from the supplied env mapping.
`specs/vendor_product_required_fields.yaml` uses `${BASE_URL}` and the
`{{TEST_USERNAME}}` / `{{TEST_PASSWORD}}` placeholders.

`tests/fixtures/site/login.html` currently submits `method="get"
action="dashboard.html"` and has a tiny submit handler that blocks an empty
form.

## 3. Files

Read before changing anything:

- `specs/vendor_product_required_fields.yaml`
- `specs/checkout_without_delivery_address.yaml` (a spec that already loads)
- `src/webtest_agent/models.py` (`Story`, `AcceptanceCriterion`, `NetworkWatch`)
- `src/webtest_agent/spec_loader.py` (`load_spec`, `_expand_env`)
- `tests/fixtures/site/login.html`
- `tests/unit/test_spec_loader.py` (existing style and spec path helpers)

Change:

1. `specs/vendor_product_required_fields.yaml`
2. `tests/fixtures/site/login.html`
3. `tests/unit/test_spec_loader.py`

Do not change any `src/` file. If the spec still cannot express something,
record it in `STATUS.md` instead of changing the models.

## 4. Steps

1. Spec keys
   - Rename `story:` to `user_story:`; keep the same folded text.
   - Rename every `acceptance_criteria[].text:` to `criterion:`; keep ids
     `AC1`–`AC6` and the text unchanged.
   - Keep `flow:` and `constraints:` as extra documentation keys.
   - Do not change `base_url`, `start_path`, `preconditions`, `test_data` or
     `tags`.
2. Add the forbidden request the story already describes in AC6:

```yaml
network_watch:
  - method: POST
    url_pattern: /vendor/products
    mode: contains
    description: >-
      Creating a product must not happen while a required field is empty.
```

   - `url_pattern` is a substring, so it also covers a query string. The
     `method: POST` filter keeps the GET navigation to
     `/vendor/products/new.html` out of the match.
3. Login redirect in `tests/fixtures/site/login.html`
   - At the start of the existing `<script>` block, before the submit listener:

```js
const next = new URLSearchParams(window.location.search).get("next");
if (next && next.startsWith("/")) {
  document.getElementById("login-form").action = next;
}
```

   - Keep the existing empty-field handler and the `get` method. Do not remove
     `action="dashboard.html"` from the markup; the script overrides it only when
     `next` is present.
4. Tests — `tests/unit/test_spec_loader.py`
   - Add a test that loads the real vendor spec:

```python
story = load_spec(
    REPO_ROOT / "specs" / "vendor_product_required_fields.yaml",
    env={"BASE_URL": "http://localhost:8000"},
)
assert [criterion.id for criterion in story.acceptance_criteria] == [
    "AC1", "AC2", "AC3", "AC4", "AC5", "AC6",
]
assert story.user_story.startswith("As a vendor")
assert story.start_path == "/login"
assert story.test_data["username"] == "{{TEST_USERNAME}}"
assert [(w.method, w.url_pattern, w.mode) for w in story.network_watch] == [
    ("POST", "/vendor/products", "contains"),
]
```

   - Add a negative test that the old `story:` key is rejected if it is the only
     key (use `load_spec_text` with a minimal YAML) so a future edit fails loudly.
   - Resolve the spec path with the same helper the file already uses for other
     specs; do not depend on the current working directory.
5. Run the commands in section 6.

## 5. Out of scope

- Do not add vendor fixture pages; TASK-01 already added
  `tests/fixtures/site/vendor/...`.
- Do not change `models.py` to accept `story:`/`text:` aliases. If the spec is
  externally owned and cannot be edited, stop and ask the human; the fallback is
  a separate tripwire task that adds aliases.
- Do not change `start_path` to `/login.html`; the replica test overrides it.
- Do not add `flow` rendering to the prompt.

## 6. Done when

```powershell
python -m pytest tests/unit/test_spec_loader.py tests/unit/test_models.py -q
python -m pytest -q
```

Both pass, the vendor spec loads with six criteria and one `network_watch`, and
the login page still works without `?next=...`. `STATUS.md` is updated.

## 7. Dependencies

- TASK-06 (`NetworkWatch` and `Story.network_watch`).
- TASK-01 (`vendor/...` fixture pages).
