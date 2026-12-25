# Architecture

Consuly is one Python application that serves an API and a Svelte interface, with one
PostgreSQL database. Items marked *planned* are designed but not built.

```mermaid
flowchart LR
  UI[Svelte UI] --> API[api]
  API --> APP[application]
  APP --> DOM[domain]
  DB[adapters/db] -. implements ports .-> APP
  LLM[adapters/llm] -. implements ports .-> APP
  WF[adapters/workflows] --> APP
  WF --> PG
  DB --> PG[(PostgreSQL)]
  LLM --> P[LLM providers]
```

| Layer | Holds | May import |
|---|---|---|
| `domain` | Types and rules | Standard library only |
| `application` | Use cases and ports | `domain` |
| `adapters` | PostgreSQL, LLM providers, durable workflows | `application`, `domain` |
| `api` | HTTP routes and wiring | Everything |

`make check` fails when an import breaks this direction.

## Concepts

| Concept | Meaning |
|---|---|
| Objective | A goal with success criteria, constraints and a budget |
| Agent | A role (planner, worker or reviewer), a model alias, and its allowed tools |
| Task | Work created by a planner. It may depend on other tasks |
| Attempt | One agent's try at a task, with a stated approach. A task can have several |
| Report | Progress, a result or a failure from an attempt |
| Finding | A lesson with evidence: proposed, then confirmed or refuted |
| Event | A permanent ledger record of an action |

## How agents work together

1. A person defines an objective, its success criteria and its budget.
2. A planner reads the objective and the confirmed findings, then creates tasks.
3. Workers attempt tasks. Several may try the same task using different models or approaches.
4. Workers report progress and propose findings, with evidence.
5. A reviewer compares the attempts with the success criteria, and confirms or refutes findings.
6. The planner uses the results to adjust the tasks. This repeats until the criteria are met,
   the budget is spent, or a person stops it.

Failures are reported too, so other agents do not repeat them.

`application/run.py` holds these steps, and `adapters/workflows` runs them durably with DBOS. There is no
API to start a run yet, so only tests do. The first version has these limits:

- One worker tries each task. If it fails, the next worker in the crew tries with its own model.
- An objective runs once, for at most 10 rounds of at most 10 tasks.
- Agents only exchange text. They have no tools.
- A model call gets three tries, and each one counts against the budget. It has 120 seconds and 4,096
  output tokens. The reservation assumes one token per byte of prompt, so a small budget may be
  refused although the real call would fit.

After a crash or restart, a run continues from its last finished step. A model call that was cut off is
made again, and both calls appear in the ledger.

## What is stored

`application/collaboration.py` stores each concept above. Each change saves the record and its event in one transaction.

- **Records** hold the text, with known secrets removed. The app can add them but not rewrite them,
  except for the review of a finding.
- **Events** hold identifiers and the SHA-256 of the record, never its text. The ledger cannot forget,
  and a report may contain personal data. The database owner can erase a record and leave the chain
  valid. A changed record no longer matches its event.
- **DBOS** keeps its progress in the `dbos` schema of the same database. It stores what steps return and
  the errors they raise without redaction, so steps return only identifiers and outcomes, and errors
  are reduced to their type.
- Prompts are not stored. They are built from the records, by `_context` in `application/run.py`.
- Events that belong to no objective, such as registering an agent, use one reserved chain.

## How actions are controlled

`application/gate.py` is the only way for an agent to act, and `application/controls.py` is how a person
pauses, resumes or stops work. There is no API for controls yet.

- An action starts only if the agent may do it, nothing covering it is paused or stopped, and the
  budget covers its maximum. Its reservation and its "started" event are saved together.
- Real use replaces the reservation when the action ends. Unknown use keeps counting in full.
- The time budget counts the time that actions take, added together. A paused objective uses none.
- After a pause is saved, no action starts. Running actions may finish and are recorded.
- A stop is final. Stopping everything stops each existing objective; new objectives can still run.
- The reason for a pause or stop is stored in the permanent ledger. Do not put personal data in it.
- Controls need their own database connections, so that a pause does not queue behind busy agents.

## Rules

1. **Agents collaborate only through stored records.** There are no private messages, so the
   whole collaboration can be audited.
2. **Every state change writes an event in the same transaction.**
3. **An agent cannot review its own finding.** Prefer a reviewer on a different model.
4. **Model output and findings are untrusted.** They are passed to other agents as data and
   never grant a permission.
5. **Tools are denied by default**, and every action follows *propose, approve, execute, reverse*.
   The model proposes an action. A rule or a person approves it. Tested code executes it, not the
   model. The ledger records how to undo it, or that it cannot be undone. (*Planned*)
6. **Code enforces budgets**, not prompts.
7. **Secrets are named, not stored.** Config holds the name of an environment variable.

Today, code enforces rules 2 and 3 for stored records, the default denial in rule 5, and rule 6 for
every action that passes the gate.
The rest must be enforced as orchestration is built.

## Decisions

See the [ADRs](adr/).
