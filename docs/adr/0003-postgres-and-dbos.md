# 0003: PostgreSQL for everything, DBOS for durable runs

Status: accepted, 2026-12-25. DBOS is not installed until agents run.

## Context

Agent work is long, costs money and must survive a restart without paying twice. Operators should
not need several servers.

## Decision

PostgreSQL is the only required service. When orchestration starts, use DBOS (MIT), a library that
stores workflow progress in PostgreSQL. Use only the open source library, not its `enterprise`
extra or its hosted products.

Use `psycopg` as the only driver, because DBOS already requires it.

Rejected: Temporal needs its own server. Redis-based queues add a service and are not durable enough
on their own. SQLite would be a second database to test and limits concurrent agents.

## Consequences

- One system to back up, secure and monitor.
- A step that calls a model may run again after a crash at the wrong moment, so steps must
  tolerate being repeated.
