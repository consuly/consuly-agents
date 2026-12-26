# 0009: Tools as modules that the admin switches on

Status: accepted, 2026-12-25

## Context

Agents could only exchange text. They need to reach the outside world, and the admin must decide which
tools exist and how far each one goes. The [threat model](../threat-model.md) asks for this decision
before the first tool.

## Decision

**Modules.** Each tool is an adapter in `adapters/tools`, in this repository. A separate project would need a
public plugin interface, and would run foreign code next to the provider keys. Third-party tools can come
later through MCP.

**Permission.** `config/tools.toml` switches a tool on and sets its limits. Without the file there are no tools.
An agent uses a tool only if the file switches it on, the agent was registered with it, and the target is within
the limits. Only workers have tools. The API cannot go beyond the file, because everyone shares one password.

**One use.** A model never runs anything. It asks, and then:

1. The request is stored, with known secrets removed.
2. A rule decides: it compares the request with the file. The decision is stored with the hash of the settings.
3. The gate of [0007](0007-orchestration-and-control.md) starts the action only for that stored, approved request.
4. Our code runs exactly what was stored. The result is stored, and models get it as untrusted data.

The ledger holds identifiers and hashes of these records, never their text.

**Repeating.** 0007 repeats an action after a crash. That is wrong for an action that cannot be undone. Such a
tool is marked as not repeatable: its action has a fixed identifier, so it starts once. If its end was not
recorded, the agent learns that the outcome is unknown.

**Web requests.** `ping` and `fetch` only read. Agents and pages are not trusted, so these rules are fixed:

- `http` and `https`, on ports 80 and 443, without cookies, credentials or proxy variables.
- Every address of a name must be public, and the connection uses the address that was checked. Redirects are
  checked again.
- Size, time, redirects and requests at the same time per site are limited. Size counts after unpacking.
- `ping` is an HTTP request, because the container has no right to send ICMP.

**Dependency.** `httpx` (BSD-3-Clause) is now a direct dependency. The AI SDKs already installed it. The standard
library cannot connect to a checked address and verify the certificate for the name without custom socket code.

## Consequences

- Reading can also leak: a URL can carry data to its site. A list of trusted domains limits this, `"*"` does not.
- Sites inside the operator's network cannot be reached. That would need a new decision.
- The limit per site counts for the site that was asked for, not for where it redirects to.
- An attempt has at most 20 uses. Each one is another model call, with all earlier results in its prompt.
