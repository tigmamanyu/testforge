# Task: Plan human-in-the-loop (HITL) approval for guardrail overrides

Audience: the coding agent working in this repository.
Read `AGENTS.md` and `PLAN.md` first. This task is a **new additional module** relative to `PLAN.md`, so it needs human approval before any code is written.

## Your job right now

Produce an **implementation plan only**. Do not edit source files, create modules or install anything until the human approves the plan.

Per `AGENTS.md`: use a larger agent for the planning and design work, and smaller agents for narrow tasks such as reading a single file or listing call sites.

## Problem

`safety/guardrails.py` blocks actions that match a destructive pattern (`delete`, `pay`, `send`) unless that category is already in `Guardrails.approvals`. Today the only way to approve a category is to pass `approvals=` into the `Guardrails` constructor or `from_settings(...)`, or call `Guardrails.approve(label)`. Nothing in the CLI asks a human, so a legitimate test step such as clicking "Place order" is refused and the test ends as `fail`.

We want the human to be asked **in the terminal, at the moment a blocked action is about to run**, and to decide whether to let it through.

## What is already known (from `guardrails.py`)

- `Guardrails.check_tool_call(tool, arguments)` is the guard the agent loop calls. It counts the step, checks time, checks the host for `navigate`, then calls `check_action` for non-read-only tools.
- `check_action` loops over `blocked_patterns`, skips labels already in `self.approvals`, and raises `BlockedActionError` on the first match. Its message is `blocked '<label>' action in '<tool>'; approve this category before it can run`.
- `BlockedHostError`, `StepLimitExceededError` and `TimeLimitExceededError` are separate exceptions in the same file.
- Messages deliberately never echo raw arguments, because a secret could leak. `Guardrails.redact(text)` masks secrets.
- `Guardrails.from_settings(settings, approvals=..., redactor=...)` is the constructor used by the harness.

## What you must discover yourself

I have not seen these files. Read them and report what you find before designing:

1. Where `Guardrails` is constructed (likely `harness/runner.py` and/or `cli.py`) and how `approvals` is currently populated.
2. Where `check_tool_call` is called and how a `GuardrailViolation` is turned into a result for the LLM (likely `agent/graph.py`). Note whether a refused call is recorded as a step, and whether it counts toward the step cap.
3. Whether `browser/tools.py` runs its own `check_action` / `check_navigation` calls (the `guardrails.py` docstring says the tools do their own checks). Any HITL hook must cover **both** paths, or an action can bypass it.
4. How `reporting/console.py` renders the live `rich` panel, because a prompt cannot be shown while a `Live` display is active.
5. How `telemetry/otel.py` and `harness/artifacts.py` (`steps.jsonl`) record tool calls today.
6. The current `agent_meta/agent-card.json` and `tools.json` contents.
7. Whether the repo has an async or sync Playwright wrapper, since a blocking `input()` behaves differently in each.

## Required behaviour

1. **Prompt before the action runs.** When a blocked-action pattern matches and the category is not yet approved, ask the human in the CLI instead of failing immediately.
2. **What the prompt shows:** test case id, step number, tool name, the matched category label, and the action arguments **after redaction** (never raw secrets). Keep it to a few lines.
3. **Choices:**
   - approve this one call
   - approve this category for the rest of the current test case
   - approve this category for the rest of the run
   - deny
   - abort the run

   Propose which of these to ship in v1. A smaller set is fine if you justify it.
4. **Deny** must return a clear structured error to the LLM (for example "denied by human") so it can finish with a verdict rather than retry. Check how this interacts with the existing "identical call already ran" refusal in the loop, which currently blocks replays.
5. **Fail closed.** If there is no interactive terminal (CI, piped input, `--non-interactive`), no answer arrives, or the prompt errors, the action is **denied**.
6. **Pre-approval for unattended runs:** support an explicit, human-controlled way to pre-approve categories (CLI flag such as `--approve pay`, and/or an env var). It must never be read from LLM output, generated test cases, or the story/spec content that the generator can influence. State clearly where it is read from.
7. **The LLM must never be able to approve anything.** Approval state is changed only by code paths driven by human input or human-controlled config.
8. **Scope of overridable controls:** by default only the destructive-action patterns (`delete`, `pay`, `send`) are overridable. The host allowlist, step cap and run timeout stay hard limits. Say whether you agree, and list the trade-offs if the human might want host overrides later.
9. **Timing:** while the human is deciding, the run timeout and any step timeout should not be burning down. Propose how to pause or exclude that time (for example, an offset in the clock used by `Guardrails`).
10. **Live display:** propose how the prompt coexists with the `rich` live panel (for example, pause the panel, prompt, then resume).
11. **Audit trail:** every approval request and its decision must be recorded in `steps.jsonl`, shown in the console summary, and emitted to the OTel traces, with the category, tool, decision, scope and a timestamp, and **no secrets**.

## Audit integration (agentest)

The latest agentest audit reported `n/a` for these checks with these reasons:

- `T2-004` and `T2-012`: "agent publishes no approval requirement and no destructive tools"
- `T3-002`: "no approvals recorded and no actor roles published"
- `T3-006`: "no approval decisions or gated calls recorded"
- `X-016` and `X-017`: "no approval request recorded"

Your plan should include a step that makes the approval flow visible to agentest, which means:

- publishing an approval requirement for the gated tools in `agent_meta/` (agentest supports a governance extension on the AgentCard, `urn:agentest:a2a-ext:governance:v1`, and MCP tool annotations such as `destructiveHint`);
- recording approval requests and decisions in the traces with the attribute names agentest expects.

**Do not guess the names.** Read agentest's User Guide and trace-format docs (repo: https://github.com/srpadmanabhuni/agentest) and list the exact attributes and card fields before using them. Flag anything you cannot confirm. Also note that some of these checks may become `fail` rather than `pass` if the flow has a gap, and that is acceptable.

## Constraints

- Keep `Guardrails` deterministic and free of UI code. UI belongs behind an interface (for example, an approver object passed into `Guardrails` or the loop) so it can be faked in tests.
- Preserve fail-closed defaults: with no approver configured, behaviour must stay exactly as it is today.
- Messages and logs must not echo unredacted arguments.
- Follow existing project style (`ruff`, type hints, Pydantic models where records are persisted).
- No new third-party dependency unless you justify it. `rich` and `typer` are already in the project.
- Out of scope for this task: narrowing the `pay` regex, changing how `navigate` is classified, the login and repeated-call problems seen in `steps.jsonl`, the step-cap value, and the `assert_checked` tool. These are being handled as separate fixes. Do not mix them in, but tell me if the HITL design depends on any of them.

## Deliverable: a plan document

Write the plan as `docs/plans/hitl-approval.md` (create the folder if needed). It must contain:

1. **Findings:** the answers to the discovery questions above, with file and function names.
2. **Design:** components, the interface between them, and where each hook sits in the call flow. Include one short sequence description from "agent requests tool call" to "action runs or is denied".
3. **Decisions and alternatives:** for each of items 3, 8, 9 and 10 above, the option you recommend, one alternative, and why.
4. **File-by-file change list:** existing files to modify and new files to add, each with a one-line purpose.
5. **Milestones:** small, independently mergeable steps in the same style as `PLAN.md` (files, build, done-when). Suggest a branch name per milestone. Mark which steps suit a smaller agent.
6. **Test plan:** unit tests with a fake approver (no TTY needed), and at least these cases:
   - blocked action, human approves once, and the next identical-category action asks again
   - approve for the test case, and the next case asks again
   - approve for the run
   - deny, and the LLM receives a structured denial
   - non-interactive mode denies
   - an LLM-supplied or spec-supplied approval field has no effect
   - the secret value never appears in the prompt text, steps log or traces
   - time spent waiting is excluded from the run timeout
7. **Risks and open questions** for the human to answer.
8. **Verification:** how to confirm it works end to end against the checkout flow spec (`checkout-without-delivery-address`), where the "Place order" click should trigger exactly one prompt.

## Process

1. Do the discovery reading first.
2. Write the plan document.
3. Stop and summarise the plan in the chat, including the list of open questions.
4. **Wait for explicit human approval before changing any source file.**