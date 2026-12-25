# Threat model

## What we protect

Provider keys, the integrity of the ledger, the operator's money, and any system that agents
can reach through tools.

## Threats

| Threat | Defence now | Still missing |
|---|---|---|
| Prompt injection spreads between agents through findings | Another agent must review each finding. Prompts mark what other agents wrote as data, which lowers the risk but does not remove it | Tool isolation |
| An agent misuses a tool | `Agent.may_use` denies by default. No tools exist | Enforcement in the tool runner, human approval, sandboxing |
| Someone rewrites history | Append-only database role, hash chain | Storing chain heads outside the database |
| A key leaks into the ledger | Known values and common key formats are redacted | Encoded or split keys are not recognised |
| Prompts are sent to the wrong server | Endpoints are always explicit; ambient variables are ignored | An allow-list of hosts |
| Runaway cost | The maximum use of each model call is reserved before it is sent | A price for `openai-compatible` servers: only tokens and time limit them |
| A malicious dependency | Lockfiles, seven-day cooldown, pinned actions, dependency review | A stolen release older than seven days still gets through |
| Unauthenticated access | Only health endpoints exist; Compose listens on localhost | Authentication and authorisation |

## Conditions for the next features

- **Before the first endpoint that serves data:** an accepted authentication ADR.
- **Before the first tool:** an accepted ADR on permissions, approval and isolation.
- **Before agents run unattended:** enforced budgets and a way to stop everything.

## Not covered

A malicious database owner or host administrator can read keys and rewrite the entire ledger.
Providers see every prompt sent to them. Use a local model for data that must not leave.
