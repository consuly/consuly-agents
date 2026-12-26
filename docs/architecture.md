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
  T[adapters/tools] -. implements ports .-> APP
  WF[adapters/workflows] --> APP
  WF --> PG
  DB --> PG[(PostgreSQL)]
  LLM --> P[LLM providers]
  T --> W[Public sites, mail server]
  T -->|socket| S[Sandbox runner] --> VM[A Kata VM for each use]
```

| Layer | Holds | May import |
|---|---|---|
| `domain` | Types and rules | Standard library only |
| `application` | Use cases and ports | `domain` |
| `adapters` | PostgreSQL, LLM providers, tools, durable workflows | `application`, `domain` |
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

`application/run.py` holds these steps, and `adapters/workflows` runs them durably with DBOS. The first
version has these limits:

- One worker tries each task. If it fails, another one tries with its own model, up to three in total.
  Stopped workers are skipped.
- An objective runs once, for at most 10 rounds of at most 200 tasks, with at most 200 workers.
- Only workers have tools, and each attempt can use them 20 times.
- A run ends with `no_progress` after two rounds in a row without a new success. A task that succeeded
  before, with the same title and instructions, is not new.
- A model call gets three tries, and each one counts against the budget. If our rules refuse an answer,
  the next try says why. The reservation assumes one token per byte of prompt, so a small budget may
  be refused although the real call would fit.
- By default a call has 120 seconds and 4,096 output tokens, and each model runs 50 calls at once. The
  models file can change this.
- A provider that is busy or limits the rate is asked up to eight times, after the wait it asks for but
  at most about a minute. These calls were not charged, so they use no budget. A request that a provider
  refuses, for example without credit, is not repeated.

## Tools

The admin sets each tool to `off`, `approval` or `automatic` in `config/tools.toml`, with its limits
([ADR 0009](adr/0009-tools.md), [ADR 0010](adr/0010-approval-and-email.md)).

| Tool | Does | Limits in the file |
|---|---|---|
| `ping` | Checks whether a web address answers | `domains`, `max_uses` |
| `fetch` | Reads a page as text | `domains`, `max_uses`, `max_bytes` |
| `email` | Sends plain text | `recipients`, `max_uses`, the sender and its mail server |
| `code` | Runs files and a command in a new VM without a network | `timeout_seconds`, `max_output_bytes`, `max_uses` |
| `packages` | Chooses packages from PyPI and npm for `code` | `names`, `node_names`, `max_uses` |
| `screenshot` | Shows a worker how a stored page looks | `max_uses` |

A worker's model either answers or asks for one tool. `Run._work_with_tools` stores the request, a rule
or a person decides, the gate starts it, and the model is asked again with the result. All of it is
stored, so a restart goes on from there. Waiting for a person takes at most a day, holds no place at a
model and uses no budget. The planner sees which tools workers have. The reviewer sees which tools a
worker really used, from our records and not from its report.

`code` needs the [sandbox](../deploy/sandbox/README.md) on the same computer. The app sends the files and the
command to a small root service, the runner, which starts one VM for each use and removes it afterwards
([ADR 0011](adr/0011-sandbox.md)). Two run at a time. The text files that a use
leaves behind are stored, and later uses in the same objective, also by other workers, can start from them
([ADR 0012](adr/0012-stored-files.md)).

`packages` makes a list of archives that `code` can take into its VM. Two containers of their own fetch them: the
downloader runs pip and npm without a network, and the exit connects it to PyPI and npm and nothing else
([ADR 0013](adr/0013-packages.md)).

`screenshot` opens a stored page with a browser in such a VM. The picture is stored, and the worker's model gets it
with the next question. The reviewer gets the last picture of each of the newest reports. Only models with `images = true` in the models file get this tool
([ADR 0014](adr/0014-screenshots.md)).

All tools of a crew should be given to all its workers: any of them may get a task that needs one.

## After a crash

After a crash or restart, a run continues from its last finished step. A model call that was cut off is
made again, and both calls appear in the ledger. A tool that must not run twice is not repeated.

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
- Prompts are not stored. They are built from the records, by `_context` and `_task_context` in
  `application/run.py`. A worker sees the results its task depends on, and a little about earlier rounds.
  Long texts are cut and marked.
- Events that belong to no objective, such as registering an agent, use one reserved chain.

## How actions are controlled

`application/gate.py` is the only way for an agent to act, and `application/controls.py` is how a person
pauses, resumes or stops work.

- An action starts only if the agent may do it, nothing covering it is paused or stopped, and the
  budget covers its maximum. Its reservation and its "started" event are saved together.
- Real use replaces the reservation when the action ends. Unknown use keeps counting in full. If a price
  is unknown, `cost_is_complete` is false and only tokens and time limit the action.
- If only running actions stand in the way, an action waits for them instead of being refused. An action
  whose process died is not waited for once its time limit and 30 seconds have passed.
- The time budget counts the time that actions take, added together. A paused objective uses none.
- After a pause is saved, no action starts. Running actions may finish and are recorded.
- A stop is final. Stopping everything stops each existing objective; new objectives can still run.
- The reason for a pause or stop is stored in the permanent ledger. Do not put personal data in it.
- Controls and the rest of the API have their own database connections, so that a pause does not queue
  behind busy agents.

## The API

Every route under `/api` needs the password. The full list is in `frontend/openapi.json`.

| To | Use |
|---|---|
| Set up | `GET /api/models`, `GET /api/tools`, `POST /api/agents`, `POST /api/objectives` |
| Start | `POST /api/objectives/{id}/run` |
| Follow | `GET /api/objectives/{id}`, and `GET /api/objectives/{id}/events?after=SEQ` for what is new |
| See tool uses | `GET /api/attempts/{id}/tools`, with the requests, decisions and results |
| Approve or refuse | `GET /api/approvals`, then `POST /api/approvals/{id}` |
| Pause, resume, stop | `POST /api/controls`. `GET /api/controls` lists what is held |
| Check afterwards | `GET /api/objectives/{id}/verification` |

Verification recomputes the ledger chain, then compares each record with the fingerprint in its newest
event. It names records that were changed, erased or added behind the application. Keep the `head` it
returns somewhere else, and pass it back as `expected_head` to find out whether events are missing.
An earlier head no longer matches once new events were added.

Agents that belong to no objective, and controls of an agent, a tool or everything, are recorded under
`/api/system/events`.

## Rules

1. **Agents collaborate only through stored records.** There are no private messages, so the
   whole collaboration can be audited.
2. **Every state change writes an event in the same transaction.**
3. **An agent cannot review its own finding.** Prefer a reviewer on a different model.
4. **Model output and findings are untrusted.** They are passed to other agents as data and
   never grant a permission.
5. **Tools are denied by default**, and every action follows *propose, approve, execute, reverse*.
   The model proposes an action. A rule or a person approves it. Tested code executes it, not the
   model. Code that an agent wrote runs only in a sandbox. The ledger records how to undo it, or that
   it cannot be undone. (*The last part is planned*)
6. **Code enforces budgets**, not prompts.
7. **Secrets are named, not stored.** Config holds the name of an environment variable.

Today, code enforces rules 2 and 3 for stored records, rule 5 except for undoing, and rule 6 for
every action that passes the gate.
The rest must be enforced as orchestration is built.

## Decisions

See the [ADRs](adr/).
