# Threat model

## What we protect

Provider keys, the integrity of the ledger, the operator's money, and any system that agents
can reach through tools.

## Threats

| Threat | Defence now | Still missing |
|---|---|---|
| Prompt injection spreads between agents through findings | Another agent must review each finding. Prompts mark what other agents wrote as data, which lowers the risk but does not remove it. Text never grants a permission | |
| An agent misuses a tool | Tools are off by default. The admin's file, the agent's registration and the gate must all allow each use, and only the stored request runs ([0009](adr/0009-tools.md)). The admin can require a person's approval for each use ([0010](adr/0010-approval-and-email.md)) | |
| Agent code attacks our computer or network | It runs in a VM with its own kernel, without a network, shared folders or secrets, and with limits. The app only reaches a runner whose settings a caller cannot change ([0011](adr/0011-sandbox.md)) | A separate host: a flaw in KVM, QEMU or Kata would reach the computer of the app |
| An agent hides something in files that another agent uses | They only run in a VM without a network. They are never changed, and a person can read them before approving a use ([0012](adr/0012-stored-files.md)) | Nobody has to read them with `automatic` |
| A malicious package attacks us through agent code | Releases must be seven days old. pip and npm run without a network, secrets or a database, never build or install, and reach only PyPI and npm. No install script runs. Packages run only in the VM, unchanged since a person or rule accepted them ([0013](adr/0013-packages.md)) | They can falsify the results of the code that uses them |
| A page that an agent built attacks us, or misleads the model that looks at it | The browser runs in a VM without a network. The app reads only the header of the picture. Text in it never grants a permission ([0014](adr/0014-screenshots.md)) | Secrets that can be seen in a picture are not removed |
| A tool reaches our own network | Every address, also after a redirect, must be public, and the connection uses the address that was checked | |
| A page tricks an agent into sending an email | A list of recipients, approval, and a limit for each objective | With `automatic`, listed people can get unwanted text |
| Data leaves through a tool, for example inside a URL | A list of allowed domains. Known secrets are removed from requests | With `"*"`, nothing prevents it. Do not combine it with confidential data |
| Someone rewrites history | Append-only database role, hash chain | Storing chain heads outside the database |
| A key leaks into the ledger | Known values and common key formats are redacted | Encoded or split keys are not recognised |
| Prompts are sent to the wrong server | Endpoints are always explicit; ambient variables are ignored | An allow-list of hosts |
| Runaway cost or endless loops | The maximum use of each model call is reserved before it is sent. Rounds, workers per task and tries are limited, and a run without progress ends | A price for `openai-compatible` servers: only tokens and time limit them |
| A malicious dependency | Lockfiles, seven-day cooldown, pinned actions, dependency review | A stolen release older than seven days still gets through |
| Unauthenticated access | One password guards everything except health checks; Compose listens on localhost | Separate accounts and permissions, needed before any long-lived or public deployment |
| Another website uses a signed-in browser | Changes sent from another origin are refused | |

## Conditions for the next features

- **Before the first endpoint that serves data:** an accepted authentication ADR. Done: [0006](adr/0006-access.md).
- **Before the first tool:** an accepted ADR on permissions, approval and isolation. Done:
  [0009](adr/0009-tools.md), and [0011](adr/0011-sandbox.md) for tools that run code.
- **Before agents run unattended:** enforced budgets and a way to stop everything. Done:
  [0007](adr/0007-orchestration-and-control.md).

## Not covered

A malicious database owner or host administrator can read keys and rewrite the entire ledger.
Providers see every prompt sent to them. Use a local model for data that must not leave.
