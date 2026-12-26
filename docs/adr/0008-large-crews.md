# 0008: Large crews on one objective

Status: accepted, 2026-12-25

## Context

An objective ran at most 10 calls at once, whatever the providers allow. We want crews such as 50 Claude,
50 OpenAI and 50 DeepSeek agents on one objective, without endless loops or a wasted budget.

## Decision

- One objective can have 200 workers, and a plan 200 tasks. Each task still has one worker at a time.
- The models file sets, for each alias, how many calls may run at once, the output limit and the time limit.
  These depend on the provider account, so they do not belong in code.
- A call takes a place at its model first, and then passes the gate. A queued call therefore reserves no budget.
  A paused or waiting call gives its place back.
- The crew is stored with its models alternating, so that a few tasks use all of them and a second try
  normally goes to another model.
- Prompts are limited to about 300,000 characters of other agents' text. The longest texts are cut and marked.
  A worker sees the results its task depends on, and only a little about earlier rounds.

Rejected: several agents on the same task. It multiplies the cost and needs a way to choose the best result.

## Consequences

- The limits count for one Consuly process and one alias. Two aliases with the same key add up.
- A worker does not see other tasks of its round, so the planner must state what a task depends on.
- All tries of a turn end before the next turn starts. One slow call can hold up its group.
- With 150 workers on one development machine, all calls were running after about 5 seconds.
- Runs that were started by an earlier version do not resume. Finish or stop them before upgrading.
