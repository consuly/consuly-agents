# 0010: A person can approve each tool use, and agents can send email

Status: accepted, 2026-12-25

## Context

Some actions cannot be undone. The admin wants to choose, for each tool, whether agents may use it alone,
only with a person's consent, or not at all. Email is the first such tool.

## Decision

**Three modes.** Each tool in `config/tools.toml` is `off`, `approval` or `automatic`. This extends
[0009](0009-tools.md): the file's limits are checked first in every mode, so a person is never asked about
something that the file forbids, and cannot allow it either.

**Approval.** `GET /api/approvals` shows the stored request. `POST /api/approvals/{id}` accepts or refuses it. What
runs is what was shown, because the app cannot change a stored request. The first answer is final, and the
agent sees the reason. An agent can never decide.

**Waiting.** A waiting worker holds no place at a model and reserves no budget. It ends with an answer, a stop, or
after a day, which counts as a refusal. It survives a restart. The worker looks for the answer in the database
every second. We did not use messages between DBOS workflows, because the decision must be a record anyway.

**Email.** Python's `smtplib` sends plain text without attachments:

- only to listed addresses or domains. `"*"` is possible only with `approval`;
- only over TLS with a valid certificate, also when the server is internal;
- never twice. If the connection breaks after the text was handed over, the result is `unknown`.

## Consequences

- With `automatic`, a web page can trick an agent into writing to a listed person. Prefer `approval` when agents
  also read pages.
- Everyone who has the shared password can approve ([0006](0006-access.md)). The name is a claim, not proof.
- Approvals have no page yet, only the API. Whoever builds one must show requests as plain text.
- `unknown` needs a person: the mail server's log has the `Message-ID`, which starts with the call's identifier.
