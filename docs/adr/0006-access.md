# 0006: One shared password for short-lived deployments

Status: accepted, 2026-12-25

## Context

An admin or developer team deploys Consuly in a supervised environment, usually to test it, and then
removes it. Accounts and roles would be work to set up and to secure, for little benefit. Outsiders
must still be kept out, and secrets must not leak.

## Decision

- `CONSULY_PASSWORD` opens the whole application, UI and API, through HTTP Basic. Browsers and `curl`
  support it already, so there is no login page, session or new dependency.
- Only `/healthz` and `/readyz` are open. They reveal nothing but a status.
- The check runs before any route or file, so a new endpoint is protected without extra work.
- The app does not start if the password has fewer than 32 characters. A generated password of that
  length cannot be guessed, so there is no lockout to build or to abuse.
- Requests that change something are refused when their `Origin` is another site, because browsers
  send a saved Basic password by themselves.
- Compose publishes the port on `127.0.0.1` only. Remote access goes through an SSH tunnel, a VPN or a
  TLS proxy that keeps the `Host` header.

## Limits

- Basic sends the password with every request. Over plain HTTP on a network, anyone on the path can
  read it.
- The name typed at login is recorded as the person who acted. Everyone shares the password, so it is
  a claim and not proof.
- Everyone who has the password can do everything. To remove someone's access, change the password
  and run `make up` again.
- A long-lived or public deployment needs real accounts, and a new ADR.
