# Agentic Web Testing Tool: Build Plan

Status: draft for review. Scope: a small, local, terminal-driven AI agent that functionally tests a **web application** from a user story and acceptance criteria, then audits its own behaviour with [agentest](https://github.com/srpadmanabhuni/agentest).

Working name: `webtest-agent`

---

## 1. Goals and non-goals

**Goals**
- Input: user story + acceptance criteria + base URL + test data (a local file).
- The LLM generates test cases; a human approves them; an agent loop executes them in a real browser.
- Output: pass / fail / error per test case, with screenshots, Playwright traces, step logs (JSON + JUnit).
- Every run emits OpenTelemetry GenAI traces; agentest audits them automatically after the run.
- Everything runs locally except the Gemini API calls.

**Non-goals (v1)**
- Mobile, desktop, or API testing. Web only.
- Parallel execution, a web UI, websockets, a hosted service.
- Self-healing locators and LLM-free replay (listed as a later milestone).
- Testing against production or real customer data.

## 2. Architecture

```
 story.yaml ──► [Generator] ──► test cases ──► [Human review (CLI)]
                                                     │ approved
                                                     ▼
                 ┌──────────────── Harness / Runner ────────────────┐
                 │  setup → LangGraph loop → teardown               │
                 │                                                  │
                 │  observe ──► decide (Gemini) ──► guard ──► act   │
                 │     ▲                                     │      │
                 │     └──────────── assert ◄────────────────┘      │
                 │  limits: max steps, step timeout, run timeout    │
                 └───────────────┬──────────────────────────────────┘
                                 │ results + artifacts + OTel traces
                                 ▼
                 [Reporter: JSON, JUnit] ──► [agentest audit] ──► audit report
```

Two separate verdicts, never merged:
1. **App verdict**: did the application meet the acceptance criteria?
2. **Agent audit verdict**: did the testing agent behave well (agentest)?

### Layers

| Layer | Responsibility |
|---|---|
| Browser tools | Thin Playwright wrapper: `navigate`, `click`, `fill`, `select`, `press_key`, `wait_for`, `read_state`, `screenshot`. |
| Observation | Compact page view for the LLM: URL, title, ARIA snapshot of the page, visible errors/toasts, recent console/network errors. Screenshot only on request or on failure. |
| Assertion tools | Deterministic checks the LLM must call to conclude: `assert_url`, `assert_visible`, `assert_not_visible`, `assert_text`, `assert_count`, `assert_checked`. The LLM can never mark a test passed without these. |
| Agent brain | LangGraph graph with Gemini function calling. Picks the next tool call from the goal and current observation. |
| Guardrails | Deterministic code, not prompts: domain allowlist, blocked action patterns (delete / pay / send without approval), step cap, timeouts, secret redaction. |
| Harness | Test lifecycle, retries, fresh browser context per test, artifact capture. |
| Generator | Turns story + criteria into structured test cases (Pydantic-validated). |
| Reporting | Per-test results to JSON and JUnit XML, plus a console summary. |
| Observability | OTel GenAI spans for each LLM call and tool call, exported as OTLP JSON lines. |
| Audit | Calls the agentest CLI on the traces and merges its output into the report folder. |

## 3. Technology

| Area | Choice | Notes |
|---|---|---|
| Language | Python 3.11+ | agentest also requires 3.11+ |
| Browser | `playwright` (Python) | Use `locator.aria_snapshot()` for observations. Chromium only in v1. |
| Orchestration | `langgraph`, `langchain-core` | Explicit loop, step limits, streaming |
| LLM | `langchain-google-genai` | Model name in env var `GEMINI_MODEL`, never hardcoded |
| Models/validation | `pydantic` v2, `pyyaml` | Specs, results, config |
| Terminal UI | `rich`, `typer` | Live step stream, approval prompts |
| Tracing | `opentelemetry-sdk` + OTLP file exporter | GenAI semantic conventions (see agentest `semconv.yaml`) |
| Audit | `agentest` (pinned git tag) | Verify the exact tag and trace attributes in its User Guide before M9 |
| Quality | `pytest`, `ruff`, `mypy` (optional) | |

## 4. Folder structure

```
webtest-agent/
├── README.md
├── PLAN.md                      # this file
├── LICENSE
├── pyproject.toml
├── .gitignore
├── .env.example                 # GOOGLE_API_KEY, GEMINI_MODEL, BASE_URL, test creds
├── .github/workflows/ci.yml     # ruff + pytest (no live LLM calls)
├── specs/
│   └── example_login.yaml       # sample story + acceptance criteria
├── agent_meta/                  # described to agentest as "the agent under audit"
│   ├── agent-card.json
│   └── tools.json
├── src/webtest_agent/
│   ├── __init__.py
│   ├── cli.py                   # typer entrypoint: generate / run / audit / report
│   ├── config.py                # settings from env + defaults
│   ├── models.py                # Pydantic: Story, TestCase, Step, StepResult, TestResult, RunReport
│   ├── spec_loader.py           # load + validate story files
│   ├── generator.py             # story -> TestCase[] via Gemini (structured output)
│   ├── review.py                # terminal approve/edit/drop of generated cases
│   ├── browser/
│   │   ├── session.py           # Playwright lifecycle, context, tracing
│   │   ├── tools.py             # action tools (navigate, click, fill, ...)
│   │   ├── assertions.py        # deterministic assert_* tools
│   │   └── observe.py           # builds compact observation (ARIA snapshot etc.)
│   ├── agent/
│   │   ├── llm.py               # Gemini client factory
│   │   ├── prompts.py           # system prompt + tool-use rules
│   │   ├── state.py             # LangGraph state schema
│   │   └── graph.py             # observe -> decide -> guard -> act -> assert -> finish
│   ├── safety/
│   │   ├── guardrails.py        # allowlist, blocked patterns, limits
│   │   └── redact.py            # secret masking for logs/prompts
│   ├── harness/
│   │   ├── runner.py            # per-test lifecycle, retries, timeouts
│   │   └── artifacts.py         # screenshots, traces, step logs on disk
│   ├── telemetry/
│   │   └── otel.py              # OTel GenAI spans -> OTLP JSONL
│   ├── reporting/
│   │   ├── json_report.py
│   │   ├── junit_report.py
│   │   └── console.py           # rich live stream + summary
│   └── audit/
│       └── agentest_runner.py   # shells out to agentest, parses/merges verdicts
├── tests/
│   ├── unit/                    # models, guardrails, redaction, reporters, spec loader
│   ├── integration/             # browser tools against a local static fixture page
│   └── fixtures/
│       └── site/                # tiny local HTML app used only for tests
└── runs/                        # git-ignored output: runs/<timestamp>/...
    └── <timestamp>/
        ├── cases.json
        ├── results.json
        ├── junit.xml
        ├── traces/              # OTLP jsonl (agentest input)
        ├── artifacts/<case_id>/ # screenshots, playwright trace.zip, steps.jsonl
        └── audit/               # agentest output
```

## 5. Project setup (do this first)

```bash
# 1. Create repo
mkdir webtest-agent && cd webtest-agent
git init -b main

# 2. Virtualenv (Python 3.11+)
python3.11 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

# 3. Dependencies
pip install --upgrade pip
pip install playwright langgraph langchain-core langchain-google-genai \
            pydantic pyyaml rich typer \
            opentelemetry-sdk opentelemetry-exporter-otlp-proto-http \
            pytest ruff
playwright install chromium

# 4. agentest (pin a tag; confirm the latest tag on the repo before pinning)
pip install "agentest @ git+https://github.com/srpadmanabhuni/agentest.git@v3.3.0"
agentest version

# 5. Skeleton
mkdir -p src/webtest_agent/{browser,agent,safety,harness,telemetry,reporting,audit} \
         tests/{unit,integration,fixtures/site} specs agent_meta .github/workflows
touch src/webtest_agent/__init__.py

# 6. Config files (contents below)
cp .env.example .env               # then fill in values; .env is git-ignored
```

**`.gitignore`** (minimum): `.venv/`, `.env`, `runs/`, `__pycache__/`, `*.pyc`, `.pytest_cache/`, `.ruff_cache/`

**`.env.example`**
```
GOOGLE_API_KEY=
GEMINI_MODEL=
BASE_URL=
TEST_USERNAME=
TEST_PASSWORD=
ALLOWED_HOSTS=            # comma-separated, e.g. staging.example.com
MAX_STEPS_PER_TEST=25
STEP_TIMEOUT_S=15
RUN_TIMEOUT_S=300
HEADLESS=false
```

**`pyproject.toml`**: declare the package under `src/`, the same dependencies as above, and a console script `webtest-agent = webtest_agent.cli:app`. Then `pip install -e ".[dev]"`.

**First commit and review flow**
```bash
git add . && git commit -m "chore: project skeleton"
# create an empty remote repo, then:
git remote add origin <your-repo-url>
git push -u origin main
```
Work on short-lived branches (`m1-models`, `m2-browser-tools`, ...) and open one PR per milestone so reviewers can read small diffs.

## 6. Implementation milestones

Each milestone is small, has a clear "done when", and is mergeable on its own. Early milestones need no LLM.

### M1: Models, config, spec loader
- **Files:** `models.py`, `config.py`, `spec_loader.py`, `specs/example_login.yaml`
- **Build:** Pydantic models for `Story`, `TestCase` (id, title, goal, preconditions, expected, data, tags), `StepResult`, `TestResult`, `RunReport`. Loader validates a story file and fails with readable errors.
- **Done when:** unit tests load the sample spec and reject malformed ones.

### M2: Browser session and action tools
- **Files:** `browser/session.py`, `browser/tools.py`
- **Build:** async-or-sync Playwright wrapper (pick one and stay consistent). Fresh context per test, Playwright tracing on, tools return a short structured result (ok, error, new URL).
- **Done when:** integration tests drive the local fixture page (fill form, click, navigate) with no LLM.

### M3: Observation and assertions
- **Files:** `browser/observe.py`, `browser/assertions.py`
- **Build:** compact observation (URL, title, ARIA snapshot truncated to a size budget, visible alerts, recent console/network errors). Deterministic `assert_*` tools returning pass/fail with evidence.
- **Done when:** observation size stays under budget on the fixture pages and assertions pass/fail correctly in tests.

### M4: Guardrails and redaction
- **Files:** `safety/guardrails.py`, `safety/redact.py`
- **Build:** host allowlist check on every navigation, blocked action patterns, step/time limit enforcement, secret masking (credentials never appear in prompts, logs, or traces; the LLM refers to `{{TEST_PASSWORD}}` placeholders that tools substitute).
- **Done when:** unit tests prove a disallowed host, a blocked action, and a leaked secret are each caught.

### M5: Agent graph (single test case)
- **Files:** `agent/llm.py`, `agent/prompts.py`, `agent/state.py`, `agent/graph.py`
- **Build:** LangGraph loop: observe → decide (Gemini function calling) → guard → act → back to observe, ending only through an assertion-backed `finish(verdict, reason)` tool or a limit. Verdict `pass` is rejected unless at least one passing assertion exists for each expected outcome.
- **Done when:** one hand-written test case runs end to end against the target app, with the step stream printed.

### M6: Harness and artifacts
- **Files:** `harness/runner.py`, `harness/artifacts.py`
- **Build:** run a list of cases sequentially; per-case timeout, one retry on infrastructure errors only (never retry a genuine assertion failure to "get a pass"), classify results as pass / fail / error. Save screenshots, trace.zip, and `steps.jsonl` per case.
- **Done when:** a run folder under `runs/` contains everything listed in section 4.

### M7: Test case generator and review step
- **Files:** `generator.py`, `review.py`
- **Build:** Gemini structured output from story + criteria to `TestCase[]`, including negative and boundary cases. Terminal review lets you approve, edit, or drop each case before execution.
- **Done when:** the sample story produces valid cases and rejecting one removes it from the run.

### M8: CLI, live streaming, reports
- **Files:** `cli.py`, `reporting/console.py`, `reporting/json_report.py`, `reporting/junit_report.py`
- **Build:** commands `generate`, `run`, `audit`, `report`. `rich` live panel shows the current step, tool call, and result as LangGraph events arrive. JSON and JUnit written at the end.
- **Done when:** `webtest-agent run specs/example_login.yaml` goes from story to report in one command.

### M9: Telemetry and agentest audit
- **Files:** `telemetry/otel.py`, `audit/agentest_runner.py`, `agent_meta/*`
- **Build:** emit OTel GenAI spans for each LLM and tool call to `runs/<ts>/traces/*.jsonl`. Write `agent-card.json` and `tools.json` for the testing agent (annotate tools with `readOnlyHint` / `destructiveHint`). After each run, call `agentest std run --otlp ... --card ... --tools ...` and store the output in `audit/`.
- **Before starting:** read agentest's User Guide for the exact span attributes it needs, since many checks report n/a without them.
- **Done when:** a run produces an audit report with a non-trivial share of checks decided (not n/a), shown separately from the app verdict.

### Approved add-on: human-in-the-loop guardrail approvals (HITL)
- **Plan:** `docs/plans/hitl-approval.md` (approved before implementation; extends M4, M8 and M9).
- **Build:** when a destructive `delete`/`pay`/`send` action is blocked, a human may approve it
  once, for the case, or for the run, deny it, or abort the run. Fail closed without a TTY or with
  `--non-interactive`; pre-approval only via `--approve`; each decision is recorded in
  `steps.jsonl` and as an `agentest.approval` span.

### M10: Hardening and CI
- **Build:** GitHub Actions running ruff and the unit + integration tests (no live LLM calls; the LLM is faked in tests). README with quickstart. A small set of seeded-bug scenarios to measure whether the agent catches known defects.
- **Done when:** CI is green on a fresh clone and a reviewer can follow the README to a first run.

### Later (not in v1)
Record-and-replay of successful action sequences (LLM only on replay failure), failure triage categories (app bug / flaky locator / script issue / environment), multi-browser, parallel runs, and a web dashboard.

## 7. Key design decisions to review

1. **Assertions are tools, not LLM opinions.** The model cannot declare success without deterministic evidence.
2. **Safety lives in code.** Allowlist, destructive-action blocking, and limits are enforced outside the prompt.
3. **Human approval of generated cases** before any browser time is spent.
4. **Two independent verdicts**: app result and agent audit.
5. **Secrets never reach the LLM.** Placeholders only.
6. **Page content and screenshots are sent to Gemini.** Use test data only on the target app.

## 8. Risks and mitigations

| Risk | Mitigation |
|---|---|
| False passes | Assertion-gated `finish`; require evidence per expected outcome |
| Flaky or stuck runs | Step and time caps, explicit waits, clean context per test |
| Oversized observations | ARIA snapshot truncation, screenshot only on demand |
| LLM non-determinism | Low temperature, structured tool schemas, seeded-bug evaluation |
| Agentest checks reporting n/a | Emit required span attributes; treat audit as a second opinion |
| Cost and latency | Flash-tier model by default, short goals, later replay mode |

## 9. Open items for the reviewers

- Confirm the target app, its allowed host, and the test accounts.
- Confirm async vs sync Playwright (plan assumes whichever we pick in M2 is used everywhere).
- Confirm the Gemini model choice and spend limit.
- Confirm the latest agentest tag and its required trace attributes before M9.