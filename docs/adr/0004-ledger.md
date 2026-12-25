# 0004: An append-only, hash-chained ledger

Status: accepted, 2026-12-25

## Context

Accountability needs a record that agents cannot change and operators can check.

## Decision

- `consuly.events` stores who acted, what happened, the model used, its tokens and its cost.
- The app connects as `consuly_app`, which may only SELECT and INSERT. Migrations use a separate
  `consuly_owner` role that the running app never receives.
- Each objective has its own SHA-256 chain. An event's hash covers its content and the previous hash.
- A PostgreSQL advisory lock orders writers within one objective. Objectives do not block each other.
- `Ledger.append` joins the caller's transaction, so a change and its event succeed or fail together.
- Text is redacted before hashing and storage. Floats are refused because they may not survive
  storage unchanged.

## Limits

- This detects tampering. It does not prevent it.
- Someone with owner access can rewrite a whole chain so that it verifies. Removing the newest events
  also leaves a valid chain. Both are detectable only by comparing with a hash kept elsewhere, which
  `verify_chain(expected_head=...)` supports. Exporting those hashes is planned.
- Events cannot be deleted by the app, so do not store personal data that you may have to erase.
- A long transaction blocks other writers to the same objective. Never call a model inside one.
