# webtest-agent

> Working name. A local, terminal-driven AI agent that functionally tests a **web application**
> from a user story and acceptance criteria, then audits its own behaviour with
> [agentest](https://github.com/srpadmanabhuni/agentest).

Two verdicts are always reported separately and never merged:

1. **App verdict** — did the application meet the acceptance criteria?
2. **Agent audit verdict** — did the testing agent behave well?

Everything runs locally except the Gemini API calls.

## Status

M1–M8 are complete: Pydantic models, environment/dotenv settings and the story spec
loader; a sync Playwright session with tracing and browser action tools; compact,
budgeted page observations and deterministic assertion tools; a fail-closed host
allowlist, destructive-action blocking and placeholder-based secret redaction; the
LangGraph observe/decide/guard/act loop; the sequential harness with retries and run
artifacts; the Gemini test-case generator with a terminal approve/edit/drop review; and
the `generate` / `run` / `audit` / `report` CLI with a live step panel, JSON and JUnit
output, OTel GenAI traces and an agentest audit kept separate from the app verdict.
M10 (hardening) remains; see `PLAN.md` §6.

## Requirements

- Python 3.11+ (the venv in this repo is created with the local 3.13 interpreter)
- A Chromium download for Playwright (`playwright install chromium`)
- A Google AI Studio API key and a Gemini model name

## Quickstart

```bash
# 1. Create and activate a virtualenv
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

# 2. Install the package with dev + audit extras
pip install --upgrade pip
pip install -e ".[dev,audit]"

# 3. Install the browser
playwright install chromium
# If cdn.playwright.dev is unreachable (TLS inspection / firewall), use the mirror:
#   PowerShell: $env:PLAYWRIGHT_DOWNLOAD_HOST="https://cdn.npmmirror.com/binaries/playwright"
#   bash:       export PLAYWRIGHT_DOWNLOAD_HOST="https://cdn.npmmirror.com/binaries/playwright"

# 4. Configure
cp .env.example .env               # then fill in values

# 5. Check the CLI is wired up
webtest-agent --help
```

## CLI

```bash
webtest-agent generate specs/example_login.yaml            # story -> cases -> review
webtest-agent generate specs/example_login.yaml --yes      # approve every case
webtest-agent generate specs/example_login.yaml --dry-run  # review without writing
webtest-agent run specs/example_login.yaml                 # execute approved cases
webtest-agent run specs/example_login.yaml --no-generate   # require an existing cases file
webtest-agent run specs/example_login.yaml --no-live       # plain summary for CI
webtest-agent run specs/example_login.yaml --no-audit      # skip the agent audit
webtest-agent audit runs/<timestamp>                       # re-run the agentest audit
webtest-agent audit runs/<timestamp> --strict              # exit 1 on any failing check
webtest-agent report runs/<timestamp>                      # re-render JSON + JUnit
```

`generate` writes only the approved cases to `<spec>.cases.json` next to the spec
(override with `--output`). In the review prompt, `a` approves, `e` edits a field,
`d` drops, `A` approves everything remaining and `q` quits. A dropped case never
appears in the output file, so it cannot reach the run.

`run` uses that file when it exists. If it is missing, the command generates and
reviews cases first (pass `--no-generate` to make that an error instead). The run
exit code is `0` only when every case passed; a genuine `fail` or an infrastructure
`error` exits `1`, while configuration and usage errors also exit non-zero. The live
panel is skipped automatically when output is redirected, so CI logs stay readable.

After the report is written, `run` calls agentest on the emitted traces to audit the
testing agent itself. That verdict is stored separately in `results.json` under
`audit` and printed under its own headline, so an app failure never hides an agent
problem and vice versa. If agentest is not installed the app run still succeeds and
prints that the audit was skipped; `audit` is the command to re-run it later.

## Run output

Each run writes to `runs/<timestamp>/` (git-ignored):

```
runs/<timestamp>/
├── cases.json
├── results.json
├── junit.xml
├── traces/              # OTLP JSON lines (agentest input)
├── artifacts/<case_id>/ # screenshots, playwright trace.zip, steps.jsonl
└── audit/               # agentest output
```

## Development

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

## Safety

- Destructive actions, host allowlists, step caps and timeouts are enforced in code, not prompts.
- Navigation is checked against `ALLOWED_HOSTS` (or the `BASE_URL` host when the list is
  empty) before and after it loads, so a redirect cannot escape the allowlist.
- Delete / pay / send actions are blocked unless an approval for that category is present.
- Test credentials never reach the LLM: the model sees `{{TEST_USERNAME}}` / `{{TEST_PASSWORD}}`
  placeholders and the tools substitute the real values. Tool results, observations, assertion
  evidence and errors are redacted before they reach a prompt, step log or trace.
- Page content and screenshots are sent to Gemini. Use test data only on the target app.

## License

MIT — see `LICENSE`.
