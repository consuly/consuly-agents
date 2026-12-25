# 0001: One application with enforced layers

Status: accepted, 2026-12-25

## Context

Consuly must run anywhere and be maintained by one person. Providers and libraries will change.

## Decision

Build one FastAPI application that also serves the static Svelte build, shipped as one image.
Keep domain rules free of frameworks, and put databases and providers behind ports.
`import-linter` enforces this in CI.

The frontend is prerendered, so production needs no Node.js server. Its API client is generated
from the OpenAPI schema, and CI fails if it is out of date.

## Consequences

- Deployment needs one image and PostgreSQL.
- A provider library can be replaced without touching the rules of collaboration.
- Parts cannot scale separately. Splitting later is possible along the ports.
