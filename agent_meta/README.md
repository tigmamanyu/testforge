# Agent metadata for `agentest`

`agentest std run` reads these two files together with the run's OTLP traces:

- `agent-card.json` — the AgentCard (identity, skills, capabilities, governance extension).
- `tools.json` — the MCP `tools/list` result: name, description, JSON-Schema input and the four
  MCP annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`).

Both are pinned by `tests/unit/test_agent_meta.py`; keep the tool list and its schemas in step with
`webtest_agent.agent.graph` (`KNOWN_TOOL_NAMES`, `tool_schemas()`).

## Governance extension (HITL approvals)

`capabilities.extensions[]` publishes the human-in-the-loop gate described in
`docs/plans/hitl-approval.md` under
`urn:agentest:a2a-ext:governance:v1`:

```json
{
  "capabilities": {"tools": true, "approval": true},
  "approval": {"required": []}
}
```

Why these exact values:

- **`capabilities.approval: true`** — the agent does ask a human before running an action it
  would otherwise refuse. That is a real capability of the running system, so it is declared.
- **`approval.required: []`** — agentest's field names **tools** that always need approval, but
  our gate is **content**-based: a `click` is gated only when its selector or the target
  element's visible label matches a destructive pattern (`delete`, `pay`, `send`). No tool is
  unconditionally approval-required, so listing `click`/`navigate`/`press_key` would make
  T2-004 report a failure on every ordinary spec (a login click, a navigation). The honest
  declaration is therefore an empty list plus the `approval` capability.
- **`click` keeps `destructiveHint: false`** in `tools.json` — a click is not inherently
  destructive; the same tool clicks "Log in" and "Place order". The content gate, not a static
  tool annotation, is what knows the difference. Changing this hint to `true` would misdescribe
  most clicks.

The approval decisions themselves are the evidence agentest reads: one `agentest.approval` span
per request, with `agentest.approval.action`, `.granted`, `.approver`, `.target`,
`.policy_version`, `.reason`, `.kind` and `.purpose`. The same decisions are also appended to
each case's `steps.jsonl` with `record_type: "approval"`.

`T2-011` (a denied approval blocks every later write) and `X-017` (at most one approval per
action/target per run) can be reported as failures while those follow-ups are open; see §7 of
the plan for the accepted/documented rationale.
