# 0007: One gate for every agent action, with pause and stop

Status: accepted, 2026-12-25. Not built yet.

## Context

[ADR 0003](0003-postgres-and-dbos.md) chose DBOS. Before agents run, operators need to limit them, pause
one action or all of them, and retrace what happened during and after a run.

## Decision

**Where it runs.** DBOS (MIT) runs inside the Consuly process. Workflow code lives in `adapters` and only
calls use cases in `application`, so the rules can be tested without DBOS.

**One gate.** Every model call, and later every tool, passes the same steps in this order:

1. The agent is allowed to do it.
2. Nothing that covers it is paused or stopped.
3. The remaining budget covers its maximum cost, which is reserved.
4. A "started" event is written. Steps 1 to 4 are one transaction.
5. The action runs, outside any transaction.
6. The result, the real usage and a "finished" event are written in one transaction.

**Pause and stop.** Both apply to everything, one objective, one agent, one task or one tool.

- *Pause* refuses new actions until someone resumes. The gate locks the control rows it reads, so no
  action can start after a pause is saved.
- *Stop* is final and cancels the workflow.
- A model call that was already sent cannot be recalled. Its result is recorded, and nothing follows it.
- A pause of everything belongs to no objective. It is recorded in one reserved chain of the ledger.

**Budget.** A reservation counts as spent until the real usage replaces it. If the cost is unknown, it
stays null and the token limit still applies.

**Database rights.** The `migrate` job creates the DBOS tables with the owner role. The app runs with
DBOS migrations switched off and gets no right to change any schema.

## Consequences

- DBOS stores step results without redaction. Steps must therefore return identifiers, never prompts,
  model output or secrets.
- A crash between steps 4 and 6 repeats the action. Both tries appear in the ledger, and both count
  against the budget.
- DBOS adds `croniter` (MIT), `click` (BSD), `python-dateutil` (Apache-2.0 or BSD) and `PyYAML` (MIT). The
  standard library has no durable workflows.
