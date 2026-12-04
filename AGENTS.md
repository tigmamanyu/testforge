# AGENTS.md

Notes for coding agents working in this repository. 

## Development companion

1. You're working on a project that builds a AI agentic testing tool with terminal-based UI and `agentest` for audit the agentic testing tool.
2. The implementation will be done module-wise strictly according to `PLAN.md`. Any other new additional module can be planned and executed after human approval. 
3. Make sure to use smaller agents for small tasks and bigger agents for tasks like planning or architectural designs.

## Reference docs

- Before any work on M9 (`telemetry/`, `audit/`, `agent_meta/`), read
  `docs/agentest/USER-GUIDE.md` and `docs/agentest/semconv.yaml`.
- Use only span attributes and CLI flags documented there or confirmed by
  `agentest --help`. If something is missing or conflicts with `PLAN.md`,
  stop and ask the human.