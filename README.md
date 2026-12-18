# webtest-agent

> A local, terminal-driven AI agent that functionally tests a **web application** from a user
> story and acceptance criteria, then audits its own behaviour with
> [agentest](https://github.com/srpadmanabhuni/agentest).

Two verdicts are always reported separately and never merged:

1. **App verdict** — did the application meet the acceptance criteria?
2. **Agent audit verdict** — did the testing agent behave well?

Everything runs locally except the Gemini API calls.

## Status

M1–M9 are complete: models and the story-spec loader, the Playwright browser layer,
observations and deterministic assertions, guardrails and secret redaction, the LangGraph
agent loop, the sequential harness with artifacts, the Gemini test-case generator with
terminal review, the `generate` / `run` / `audit` / `report` CLI with JSON and JUnit reports,
OTel GenAI traces and the agentest audit.

M10 (hardening) is in progress. This README is the user guide; CI and the seeded-bug
scenarios are still to come.

---

## 1. What you need

- **Python 3.11+** (this repo's venv uses the local 3.13 interpreter).
- **Chromium** for Playwright (`playwright install chromium`).
- A **Google AI Studio API key** and a **Gemini model name**.
- The **base URL** of a test/staging environment (never production or real customer data).
- A **test account** (username + password) on that environment.

## 2. Install

```bash
# From the repository root
python -m venv .venv

# macOS / Linux
source .venv/bin/activate
# Windows PowerShell
.venv\Scripts\Activate.ps1
# Windows cmd.exe
.venv\Scripts\activate.bat

pip install --upgrade pip
pip install -e ".[dev,audit]"
playwright install chromium

# If cdn.playwright.dev is unreachable (TLS inspection / firewall), use the mirror:
#   PowerShell: $env:PLAYWRIGHT_DOWNLOAD_HOST="https://cdn.npmmirror.com/binaries/playwright"
#   bash:       export PLAYWRIGHT_DOWNLOAD_HOST="https://cdn.npmmirror.com/binaries/playwright"

# Verify the CLI is installed
webtest-agent --help
```

`[audit]` is only needed for the agentest audit. Without it, `run` still works but prints
that the audit was skipped.

---

## 3. Write your test as a YAML spec

Create one YAML file per story under `specs/`, for example `specs/checkout.yaml`.
Start by copying `specs/example_login.yaml` and editing it.

### 3.1 Complete boilerplate

```yaml
# specs/example_login.yaml
id: login-smoke
title: Registered user can log in
base_url: ${BASE_URL}
start_path: /login                    # NEW: first page to open

user_story: |
  As a registered user
  I want to log in with my email address and password
  So that I can reach my dashboard

preconditions:                        # NEW: state the agent can assume
  - Test user already exists and is logged out
  - Login form is on /login (no modal)

acceptance_criteria:
  - id: ac-1
    criterion: Entering valid credentials navigates to the dashboard.
    expect:                           # NEW: maps to assert_* tools
      url_path: /dashboard
  - id: ac-2
    criterion: The dashboard shows the signed-in user's email address.
    expect:
      text_visible: "{{TEST_USERNAME}}"
  - id: ac-3
    criterion: Entering an invalid password shows an error and stays on the login page.
    expect:
      url_path: /login
      text_visible: "Invalid email or password"

test_data:
  username: "{{TEST_USERNAME}}"
  password: "{{TEST_PASSWORD}}"
  invalid_password: "not-the-password-1!"   # CHANGED: literal, not a secret

hints:                                # NEW: keeps the agent from exploring
  known_routes:
    login: /login
    dashboard: /dashboard
  out_of_scope:
    - sign-up, forgot-password, social login

limits:
  max_steps: 12                       # NEW: per-spec override of MAX_STEPS_PER_TEST

tags: [smoke, auth]
```

### 3.2 What each field means

| Field | Required | Rules |
|---|---|---|
| `id` | yes | Unique spec id. Must match `^[A-Za-z0-9][A-Za-z0-9._:-]*$`. |
| `title` | yes | Short human-readable title. |
| `base_url` | yes | Absolute `http(s)` URL. No embedded credentials, no `#fragment`. Use `${BASE_URL}` to keep it out of the file. |
| `start_path` | no | First page to open: a site-relative path such as `/login` or an absolute URL (default: `base_url`). |
| `user_story` | yes | Free text. Keep the "As a… I want… So that…" shape. |
| `preconditions` | no | List of assumptions the agent may rely on (default `[]`). They are added to every case brief. |
| `acceptance_criteria` | yes | At least one item, each with a unique `id` and a `criterion` sentence. |
| `acceptance_criteria[].expect` | no | Observable outcome for the criterion: `url_path` and/or `text_visible`. Maps to the `assert_url` / `assert_text` tools. |
| `test_data` | no | Key/value map (default `{}`). Values are made available to the agent when it types. |
| `human_actions` | no | List of strings, each `<name>: <instruction>`, for work only a human can do. The agent pauses with `wait_for_human`. |
| `network_watch` | no | Requests the agent may assert on; see §3.3. |
| `hints` | no | Optional `known_routes` map and `out_of_scope` list that keep the agent from exploring unrelated pages. |
| `limits` | no | Optional `max_steps` (1–200) that overrides `MAX_STEPS_PER_TEST` for this spec. |
| `tags` | no | List of short labels (default `[]`). They are copied onto generated cases. |

Unknown top-level and criterion fields are preserved, so a spec written for a newer
version still loads on an older checkout. Required fields are still validated, so a typo
such as `acceptance_criterion` fails with a clear "Field required" error. Duplicate
acceptance-criterion ids are also rejected.

`limits.max_steps` wins over `MAX_STEPS_PER_TEST` for that spec, and the prompt budget and
guardrail cap use the same effective value.

### 3.3 Network watches

`network_watch` declares HTTP requests the agent may assert on. The default is a
forbidden request (`expect: absent`), proved with `assert_no_request`:

```yaml
network_watch:
  - method: POST
    url_pattern: /vendor/products
    mode: contains
    description: An incomplete form must not create a product.
```

Use `expect: present` to prove an action sent a request. Add `status` when the
response code is part of the requirement; it is checked with `assert_request`:

```yaml
network_watch:
  - method: POST
    url_pattern: /vendor/products
    mode: contains
    expect: present
    status: 201
    description: Creating a product returns 201.
```

`status` is only valid for `expect: present`. The assertion window starts at the
last page action, so call the network assertion immediately after the action
that sends (or must not send) the request.

### 3.4 How to write good acceptance criteria

Acceptance criteria are the contract the agent must prove. Write small, observable statements:

- ✅ "Entering a valid email and password navigates to `/dashboard`."
- ✅ "The dashboard shows the signed-in user's email address."
- ✅ "Submitting an empty email shows the message *Email is required*."
- ✅ "The login button is disabled while the password field is empty."
- ❌ "Login works." (not observable, no evidence)
- ❌ "The page looks correct." (not deterministic)
- ❌ "The implementation uses a secure cookie." (not visible in the UI)

Practical rules:

1. **One behaviour per criterion.** Each one should be checkable by a URL, visible text,
   element presence/absence, or a count.
2. **Cover a happy path plus failure and boundary cases.** The generator requires at least one
   negative and one boundary case; criteria that never exercise those paths make that harder.
3. **Give every criterion a unique id** (`ac-1`, `ac-2`, …) and refer to the same ids in the
   story only. The generator must map every id to at least one case.
4. **Put data in `test_data`, not inside the story prose.** The agent can type data values; it
   cannot invent credentials.
5. **Describe intent, not selectors.** Do not name CSS ids or XPath. The agent discovers the
   page itself.
6. **Keep the app state reachable from `base_url`.** Mention required preconditions in the
   story (for example, "the user already has an account").

### 3.5 Two placeholder syntaxes (important)

| Syntax | Where | Meaning |
|---|---|---|
| `${NAME}` | anywhere in the YAML | Replaced from the environment / `.env` **before** validation. Missing variables are a hard error. Use this only for non-secret values. |
| `{{NAME}}` | anywhere in the YAML | A secret placeholder. Left untouched in prompts and logs; browser tools and assertions substitute the real value only at typing/assertion time. |

`{{NAME}}` resolves from:

- the built-ins `TEST_USERNAME`, `TEST_PASSWORD` and `GOOGLE_API_KEY` (when set);
- any `SECRET_<NAME>` in `.env`, for example `SECRET_ADMIN_PASSWORD` → `{{ADMIN_PASSWORD}}`.

Use `${BASE_URL}` to avoid committing a URL. Use `{{TEST_USERNAME}}` /
`{{TEST_PASSWORD}}`, or a named `SECRET_*` placeholder, for credentials. Never paste a
real password into the YAML. `${SECRET_*}` is refused: it would inline the real value into
the parsed story and expose it to the LLM and logs.

The CLI validates placeholders before running: a typo such as `{{ADMIN_PASSWROD}}` fails
with the YAML path and tells you to add `SECRET_ADMIN_PASSWROD` to `.env`.

> `test_data` values that are **not** placeholders are visible to the LLM. Keep only
> non-secret test values there (search terms, sample names, invalid input).

---

## 3b. Describe your application instead of writing a YAML spec

Instead of writing a YAML spec per story, you can describe the application once
under `docs/app-context/` and then give plain-English stories. The shipped
directory contains editable Acme Store templates.

| File | Who writes it | What goes there |
|---|---|---|
| `app.md` | You / the app owner | What the app is, user roles, base URL and start page, page structure, test accounts **by name**, and hard constraints (for example, never trigger a real payment). |
| `features.md` | You / product / QA | One `## Feature` section per feature, with an optional `Tags:` line, flows with steps, expected outcomes, edge cases, and rules. |
| `known-bugs.md` | You / QA | Optional: known bugs, flaky areas, and a "do not test" list. `known-issues.md` is accepted as a fallback name. |
| `config.yaml` | You / QA | `base_url`, optional `start_path`, optional `allowed_hosts`, and `test_accounts`. |

### Rule IDs in `features.md`

Write each rule as a list item with a stable, unique uppercase ID:

```markdown
## Vendor adds a product
Tags: vendor, products

- VENDOR-ADD-4: Clicking "Add Product" opens `/vendor/products/new`.
- VENDOR-ADD-2: A product with an empty name is rejected with a validation message.
```

Rules inside a `##` section are sent to the generator as written. A rule-like
line without the `- ID: text` shape (for example a lowercase ID or a missing
separator) is rejected with the file and line number, as are duplicate IDs.
Every generated case cites the rule IDs that justify its expectations.

### `config.yaml` and test accounts

```yaml
base_url: "http://localhost:5173"     # or "${BASE_URL}" from .env
start_path: "/login"
allowed_hosts: ["localhost"]
test_accounts:
  vendor:
    username: "{{VENDOR_USERNAME}}"
    password: "{{VENDOR_PASSWORD}}"
  admin:
    username: "{{ADMIN_USERNAME}}"
    password: "{{ADMIN_PASSWORD}}"
```

`test_accounts` values **must** be `{{NAME}}` placeholders, never plain
passwords. Each placeholder is resolved from `.env` as `SECRET_<NAME>` (for
example `SECRET_VENDOR_PASSWORD` → `{{VENDOR_PASSWORD}}`) or from the built-in
`TEST_USERNAME` / `TEST_PASSWORD`. Every `{{...}}` in any context file is
validated against the configured secrets before the CLI runs, and unknown
placeholders fail with the file name.

### Generate and run from a plain-English story

```bash
webtest-agent generate --story "A vendor should not be able to create a product without filling required fields."
webtest-agent generate --story-file story.txt --context docs/app-context
webtest-agent generate --story "..." --story-id vendor-required-fields
webtest-agent run --story "A vendor should not be able to create a product without filling required fields."
```

- `--story "..."` supplies the plain-English story; `--story-file PATH` reads it from a UTF-8 file.
- `--context DIR` selects the application-context directory (default `docs/app-context`).
- `--story-id ID` overrides the derived id (`story-<slug>` from the story text).
- `--output PATH` / `--cases PATH` override the approved-cases file; otherwise context mode uses `specs/<story-id>.cases.json` (the same review and approval flow as §5).
- `--no-clarify` skips the clarifying-question call.

**Clarifying questions.** Before generating cases, one short model call looks for
real gaps between the story and the documents (at most three questions). When
the terminal is interactive the CLI asks them in **one** short round and adds
the answers to the generation prompt. When the terminal is non-interactive the
questions are not asked: each is printed as a warning and generation proceeds
with the documents as written. `--no-clarify` skips the gap-analysis call
entirely.

YAML specs still work exactly as described in §3–§6. Context mode never changes
them, and YAML-only features such as `network_watch` and `human_actions` remain
available only in YAML specs.

---

## 4. Configure the target and test credentials

Create a local `.env` from the template:

```bash
cp .env.example .env      # Windows: copy .env.example .env
```

Then fill it in:

```dotenv
# Gemini access
GOOGLE_API_KEY=your-google-ai-studio-key
GEMINI_MODEL=gemini-2.5-flash

# Application under test
BASE_URL=http://localhost:5173

# Test account — used only for the target app, never sent to the LLM
TEST_USERNAME=qa.user@example.test
TEST_PASSWORD=correct-horse-battery-staple

# Named secrets — referenced in specs as {{ADMIN_PASSWORD}} / {{REGISTRATION_PIN}}.
# Substituted only at typing/assertion time; redacted everywhere else.
SECRET_ADMIN_PASSWORD=correct-horse-battery-staple
SECRET_REGISTRATION_PIN=482913

# Optional safety net. Comma-separated hosts the agent may navigate to.
# When empty, the BASE_URL host is allowed.
ALLOWED_HOSTS=localhost,staging.example.test

# Limits (defaults shown)
MAX_STEPS_PER_TEST=25
STEP_TIMEOUT_S=15
RUN_TIMEOUT_S=300
HEADLESS=false
```

| Variable | Required | Purpose |
|---|---|---|
| `GOOGLE_API_KEY` | yes | Gemini API key used for case generation and the browser agent. |
| `GEMINI_MODEL` | yes | Gemini model id, for example a Flash-tier model. Never hardcoded. |
| `BASE_URL` | yes* | Default application URL, also used by `${BASE_URL}` in specs. |
| `TEST_USERNAME` | yes* | Test account username. Exposed to the agent only as `{{TEST_USERNAME}}`. |
| `TEST_PASSWORD` | yes* | Test account password. Exposed to the agent only as `{{TEST_PASSWORD}}`. |
| `SECRET_<NAME>` | no | Any additional named secret. `SECRET_ADMIN_PASSWORD` is referenced as `{{ADMIN_PASSWORD}}`. |
| `ALLOWED_HOSTS` | no | Host allowlist. Defaults to the `BASE_URL` host. |
| `MAX_STEPS_PER_TEST` | no | Step cap per case (default 25, max 200). |
| `STEP_TIMEOUT_S` | no | Per-action timeout in seconds (default 15). |
| `RUN_TIMEOUT_S` | no | Whole-case timeout in seconds (default 300). |
| `HEADLESS` | no | `true` to hide the browser; `false` (default) to watch it. |

\* Required only when the corresponding spec uses `${BASE_URL}` or the test needs that
credential.

**Where credentials go:** always in `.env` (which is git-ignored), and only as a `{{NAME}}`
placeholder in the YAML. The built-ins are `{{TEST_USERNAME}}`, `{{TEST_PASSWORD}}` and
`{{GOOGLE_API_KEY}}`; every `SECRET_<NAME>` in `.env` adds `{{NAME}}` (the suffix is
normalised to uppercase, so `SECRET_admin_password` is still `{{ADMIN_PASSWORD}}`). The
agent, prompts, step logs, JSON reports and traces never contain the real values.
`SECRET_*` values are substituted only when a browser tool types them or an assertion
checks them, then redacted back to the placeholder everywhere else.

> **Use `{{...}}` for secrets and `${...}` only for non-secret values.** Secret values should
> be high-entropy: a short value such as `SECRET_ROLE=admin` is redacted everywhere,
> including page observations. An empty `SECRET_FOO=` counts as unset, and a spec that uses
> `{{FOO}}` will fail validation.

---

## 5. Generate and review test cases

The generator turns the story and criteria into structured test cases. You approve them
before any browser time is spent.

```bash
webtest-agent generate specs/example_login.yaml
```

The command prints each generated case and asks for a decision:

```
[a]pprove  [e]dit  [d]rop  [A]pprove all remaining  [q]uit
```

- `a` — approve this case.
- `e` — edit a field. The edit menu is
  `t` title, `g` goal, `p` preconditions, `x` expected outcomes, `d` data, `s` tags,
  `f` finish.
- `d` — drop this case. A dropped case is **never written**, so it cannot run.
- `A` — approve this case and every remaining case without prompting.
- `q` — drop this case and everything after it.

Approved cases are written next to the spec as `specs/example_login.cases.json`. That file
is what `run` executes.

### Generate variations

```bash
webtest-agent generate specs/example_login.yaml              # interactive review (default)
webtest-agent generate specs/example_login.yaml --yes        # approve everything
webtest-agent generate specs/example_login.yaml --dry-run    # review, write nothing
webtest-agent generate specs/example_login.yaml --max-cases 5
webtest-agent generate specs/example_login.yaml --output my-cases.json
```

| Option | Effect |
|---|---|
| `--yes`, `-y` | Skip prompts and approve every generated case. Useful for repeatable runs, risky for first-time runs. |
| `--dry-run` | Generate and review but do not write the cases file. |
| `--max-cases N` | Upper bound on generated cases (1–25, default 10). |
| `--output PATH`, `-o` | Write the approved cases somewhere other than `<spec>.cases.json`. |

### Review the generated cases afterwards

Open `specs/<name>.cases.json` in any editor. It is plain JSON:

```json
{
  "spec_id": "login-smoke",
  "title": "Registered user can log in",
  "base_url": "http://localhost:5173",
  "model": "gemini-2.5-flash",
  "generated_count": 4,
  "approved_count": 3,
  "dropped_count": 1,
  "dropped_case_ids": ["tc-04-..."],
  "cases": [
    {
      "id": "tc-01-valid-login",
      "title": "Valid login reaches the dashboard",
      "goal": "Prove that valid credentials open the dashboard.",
      "preconditions": [],
      "expected": ["The URL ends with /dashboard", "The user email is visible"],
      "data": {
        "username": "{{TEST_USERNAME}}",
        "password": "{{TEST_PASSWORD}}"
      },
      "tags": ["smoke", "auth", "positive"]
    }
  ]
}
```

You can edit this file directly (keep `id` unique and every `expected` list non-empty), then
run with `--no-generate` to execute your edited cases. To get a fresh set instead, pass
`--regenerate` to `run`, or re-run `generate`.

> Use the review step rather than hand-writing test cases when possible: the generator
> enforces that every acceptance-criterion id is covered and that negative and boundary
> cases exist.

---

## 6. Run the agent

```bash
webtest-agent run specs/example_login.yaml
```

What happens:

1. Reads the spec and resolves `.env`.
2. Loads `specs/example_login.cases.json`. If it is missing, it generates and reviews cases
   first (the same flow as `generate`).
3. Opens a fresh Chromium context per case, with Playwright tracing on.
4. Runs the observe → decide → guard → act loop, showing a live step panel.
5. Calls agentest on the emitted traces to audit the testing agent (unless disabled).
6. Writes JSON and JUnit reports and prints the run folder.

### Run variations

```bash
webtest-agent run specs/example_login.yaml                     # normal run
webtest-agent run specs/example_login.yaml --no-generate       # fail if no cases file exists
webtest-agent run specs/example_login.yaml --regenerate        # generate fresh cases first
webtest-agent run specs/example_login.yaml --yes               # auto-approve generated cases
webtest-agent run specs/example_login.yaml --cases other.json  # use a specific cases file
webtest-agent run specs/example_login.yaml --no-live           # plain summary (good for CI)
webtest-agent run specs/example_login.yaml --no-audit          # skip the agentest audit
webtest-agent run specs/example_login.yaml --runs-dir out      # write runs under out/<timestamp>
webtest-agent run specs/example_login.yaml --run-id smoke-1    # name the run folder
webtest-agent run specs/example_login.yaml --max-cases 5       # cap when it generates
```

| Option | Effect |
|---|---|
| `--cases PATH`, `-c` | Use a specific approved-cases JSON instead of `<spec>.cases.json`. |
| `--generate / --no-generate` | Generate when the cases file is missing (default on) or fail with a hint (off). |
| `--regenerate` | Generate and review fresh cases even if a cases file exists. Cannot be combined with `--no-generate`. |
| `--yes`, `-y` | Auto-approve generated cases during a run. |
| `--max-cases N` | Cap when the run generates cases (1–25). |
| `--live / --no-live` | Show or hide the live step panel. The panel is skipped automatically when output is redirected. |
| `--audit / --no-audit` | Run or skip the agentest audit after the app verdict. |
| `--runs-dir PATH` | Parent folder for run output (default `runs`). |
| `--run-id NAME` | Folder name for the run (default a UTC timestamp). Existing names get `-2`, `-3`, … |

**Exit codes:** `0` only when every case passed. A genuine `fail` or an infrastructure
`error` exits `1`; configuration and usage errors also exit non-zero. This makes `run` safe
to use as a CI gate later.

> `run` always needs `GOOGLE_API_KEY` and `GEMINI_MODEL` because the browser agent itself is
> an LLM agent — even when the cases file already exists.
>
> If a case ends in `error` for an infrastructure reason (provider outage, dead browser,
> crashed graph), it is retried **once**. A genuine `fail` is never retried; that would only
> buy a different random outcome.

---

## 7. Where to find the results

Every run writes a self-contained folder under `runs/<timestamp>/` (git-ignored):

```
runs/<timestamp>/
├── cases.json                  # the approved cases this run executed
├── results.json                # full app report + embedded agent audit
├── junit.xml                   # JUnit for CI dashboards
├── traces/                     # OTLP JSON lines (agentest input)
├── artifacts/
│   └── <case_id>/
│       ├── steps.jsonl         # one redacted step per line
│       ├── trace.zip           # Playwright trace
│       └── failure.png         # only for a failed/erroring case
└── audit/
    ├── verdicts.json           # machine-readable agentest verdict
    ├── matrix.json             # raw verdict matrix
    ├── verdicts.md             # human-readable audit report
    └── agentest.log            # agentest stdout/stderr
```

The run prints these paths at the end:

```
Run folder: runs/20261206T101500Z
JSON report: runs/20261206T101500Z/results.json
JUnit report: runs/20261206T101500Z/junit.xml
```

### 7.1 Test results — `results.json`

Start with the `summary` block, then read individual results:

```json
{
  "run_id": "20261206T101500Z",
  "spec_id": "login-smoke",
  "base_url": "http://localhost:5173",
  "summary": {
    "total": 3,
    "passed": 2,
    "failed": 1,
    "errors": 0
  },
  "results": [
    {
      "case_id": "tc-01-valid-login",
      "title": "Valid login reaches the dashboard",
      "status": "pass",
      "reason": "assert_url passed: /dashboard",
      "attempts": 1,
      "duration_ms": 8421,
      "artifacts_dir": "runs/20261206T101500Z/artifacts/tc-01-valid-login",
      "steps": [
        {
          "index": 0,
          "tool": "navigate",
          "ok": true,
          "url": "http://localhost:5173/login"
        }
      ]
    }
  ],
  "audit": { "counts": { "pass": 12, "fail": 0, "n/a": 3, "not-run": 0 } }
}
```

Status meanings:

| Status | Meaning | What to do |
|---|---|---|
| `pass` | The expected outcomes were proven by deterministic assertions. | Nothing; spot-check artifacts if the test is new. |
| `fail` | The app did not meet an expected outcome. This is an **app** verdict. | Read `reason`, `steps.jsonl`, `failure.png` and the Playwright trace. Likely a real defect. |
| `error` | The case could not run (browser, API, timeout, limit). Not an app verdict. | Check `reason`; fix config/connectivity, then re-run. |

`junit.xml` contains the same verdicts for CI systems. `webtest-agent report runs/<ts>`
re-renders both files from `results.json`.

### 7.2 Review the generated test cases

- **Before a run:** the interactive review in section 5 is the source of truth. Dropped
  cases never reach `cases.json`.
- **After a run:** open `runs/<timestamp>/cases.json` to see exactly what executed, together
  with the spec id, base URL and model. The same cases are at `specs/<name>.cases.json`.
- **To change them:** re-run `generate`, or edit the cases JSON and re-run with
  `--no-generate`.

### 7.3 Inspect per-case evidence

- `runs/<ts>/artifacts/<case_id>/steps.jsonl` — every tool call, argument, result and
  assertion evidence, one JSON object per line.
- `runs/<ts>/artifacts/<case_id>/failure.png` — the page at the moment of failure/error.
- `runs/<ts>/artifacts/<case_id>/trace.zip` — full Playwright trace. Open it with:

  ```bash
  playwright show-trace runs/<ts>/artifacts/<case_id>/trace.zip
  ```

  On retries the files are `trace-2.zip`, `failure-2.png`, and `steps.jsonl` carries an
  `attempt` field.

### 7.4 Agent audit report

The audit answers a different question: *did the testing agent behave well?* It never
changes the app verdict.

- Human-readable: `runs/<ts>/audit/verdicts.md`
- Machine-readable: `runs/<ts>/audit/verdicts.json`
- Raw matrix: `runs/<ts>/audit/matrix.json`
- CLI log (including the exact command): `runs/<ts>/audit/agentest.log`
- Compact summary: the `audit` key in `results.json`, also printed at the end of the run
  under its own headline.

A healthy audit has most checks **decided** (`pass` + `fail`), not `n/a`. `n/a` usually means
the traces are missing attributes agentest needs; keep the telemetry enabled. If agentest is
not installed, the app run still succeeds and the CLI says the audit was skipped.

### 7.5 Re-run the audit or reports

```bash
webtest-agent audit runs/<timestamp>                    # re-run agentest on that run's traces
webtest-agent audit runs/<timestamp> --strict           # exit 1 on any failing check
webtest-agent audit runs/<timestamp> --mode strict      # stricter agentest check set
webtest-agent audit runs/<timestamp> --card agent_meta/agent-card.json \
                                     --tools agent_meta/tools.json
webtest-agent report runs/<timestamp>                   # re-render JSON + JUnit
```

`audit` defaults to `agent_meta/agent-card.json` and `agent_meta/tools.json`, so run it from
the project root (or pass `--card` / `--tools`).

---

## 8. A complete first run

```bash
# 1. Install (once)
python -m venv .venv
source .venv/bin/activate                 # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev,audit]"
playwright install chromium

# 2. Configure (once)
cp .env.example .env
# edit .env: GOOGLE_API_KEY, GEMINI_MODEL, BASE_URL, TEST_USERNAME, TEST_PASSWORD
#             (plus optional SECRET_<NAME> values referenced as {{NAME}})

# 3. Write specs/my-story.yaml (section 3)

# 4. Generate and review cases
webtest-agent generate specs/my-story.yaml

# 5. Execute the approved cases and audit the agent
webtest-agent run specs/my-story.yaml

# 6. Read the results
#    runs/<timestamp>/results.json
#    runs/<timestamp>/audit/verdicts.md
#    runs/<timestamp>/artifacts/<case_id>/failure.png and trace.zip
```

---

## 9. Troubleshooting

| Symptom | Fix |
|---|---|
| `GOOGLE_API_KEY is not set` | Copy `.env.example` to `.env` and fill in the key. `run` always needs it. |
| `GEMINI_MODEL is not set` | Set a valid Gemini model id in `.env`. |
| `environment variable 'BASE_URL' is not set` | The spec uses `${BASE_URL}`; set `BASE_URL` in `.env` or use a literal URL. |
| `must be an absolute http(s) URL` | Include scheme and host, e.g. `http://localhost:5173`. No credentials or `#fragment` in the URL. |
| `No approved cases found ...` | Run `webtest-agent generate <spec>` first, or drop `--no-generate`. |
| `No cases were approved; nothing to run.` | Re-run the review and approve at least one case, or use `--yes`. |
| `duplicate acceptance criterion id(s)` | Give every criterion a unique `id`. |
| Browser fails to launch | Run `playwright install chromium` (use the mirror env var from section 2 if the CDN is blocked). |
| `blocked host` / navigation refused | Add the host to `ALLOWED_HOSTS`; the default is only the `BASE_URL` host. |
| Audit says `agentest is not installed` | `pip install -e ".[audit]"`, then `webtest-agent audit runs/<ts>`. |
| Audit reports many `n/a` checks | Keep OTel tracing on and inspect `audit/agentest.log`; the run folder must contain `traces/*.jsonl`. |
| `unknown placeholder {{NAME}}` | Add `SECRET_NAME=<value>` to `.env`, or replace the placeholder with a literal value. Empty `SECRET_NAME=` counts as unset. |
| `${SECRET_NAME}` would inline a secret | Use `{{NAME}}` in the YAML instead; `${...}` is only for non-secret values. |
| Login test types a literal `{{TEST_PASSWORD}}` | `TEST_PASSWORD` is missing from `.env`; the tool substitutes only configured placeholders. |
| Password starts with `#` or contains ` #` and is truncated | Quote the value in `.env`, e.g. `TEST_PASSWORD="#abc 123"`. |

Use `webtest-agent <command> --help` for the full option list for any command.

---

## 10. Safety model

- Destructive actions, host allowlists, step caps and timeouts are enforced in code, not
  prompts.
- Navigation is checked against `ALLOWED_HOSTS` (or the `BASE_URL` host when the list is
  empty) before and after it loads, so a redirect cannot escape the allowlist.
- Delete / pay / send actions are blocked unless an approval for that category is present.
- Test credentials never reach the LLM: the model sees `{{NAME}}` placeholders (built-ins
  such as `{{TEST_USERNAME}}` / `{{TEST_PASSWORD}}`, plus any `SECRET_<NAME>`) and the tools
  substitute the real values only at typing and assertion time. Tool results, observations,
  assertion evidence and errors are redacted before they reach a prompt, step log or trace.
- Page content and screenshots are sent to Gemini. Use test data only on the target app.

---

## 11. Development

```bash
ruff check .        # lint
pytest              # unit + integration tests (no live LLM calls)
```

Integration tests drive a small static fixture app under `tests/fixtures/site/`. The browser
layer uses sync Playwright throughout; each test case gets a fresh browser context with
tracing enabled.

## Layout

```
src/webtest_agent/
├── cli.py            # typer entrypoint: generate / run / audit / report
├── config.py         # settings from env + defaults            (M1)
├── models.py         # Pydantic models                         (M1)
├── spec_loader.py    # load + validate story files             (M1)
├── generator.py      # story -> TestCase[] via Gemini          (M7)
├── review.py         # terminal approve/edit/drop              (M7)
├── browser/          # session, action tools, observe, asserts  (M2, M3)
├── agent/            # llm, prompts, state, graph              (M5)
├── safety/           # guardrails, redaction                   (M4)
├── harness/          # runner, artifacts                       (M6)
├── telemetry/        # OTel GenAI spans                        (M9)
├── reporting/        # json, junit, console                    (M8)
└── audit/            # agentest runner                         (M9)
```

`agent_meta/` describes this testing agent (agent card and tool annotations) to agentest.
`specs/` holds example story specs. `runs/` is created by the tool and is git-ignored.

## License

MIT — see `LICENSE`.
