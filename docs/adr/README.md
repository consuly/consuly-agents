# Architecture decision records

An ADR explains one decision so that nobody has to guess later. Copy the format of an
existing one, take the next number, and open it as part of your pull request. Do not rewrite
an accepted ADR: add a new one that replaces it, and update the old status.

- [0001](0001-modular-monolith.md): One application with enforced layers
- [0002](0002-model-providers.md): Reach model providers through Pydantic AI
- [0003](0003-postgres-and-dbos.md): PostgreSQL for everything, DBOS for durable runs
- [0004](0004-ledger.md): An append-only, hash-chained ledger
- [0005](0005-dependencies-and-licences.md): Dependency and licence policy
- [0006](0006-access.md): One shared password for short-lived deployments
- [0007](0007-orchestration-and-control.md): One gate for every agent action, with pause and stop
- [0008](0008-large-crews.md): Large crews on one objective
- [0009](0009-tools.md): Tools as modules that the admin switches on
- [0010](0010-approval-and-email.md): A person can approve each tool use, and agents can send email
- [0011](0011-sandbox.md): Agents run code in Kata VMs without a network
- [0012](0012-stored-files.md): Files that agents pass on are records
- [0013](0013-packages.md): Packages for agent code are downloaded outside the VM
- [0014](0014-screenshots.md): Agents look at their pages with a browser in the VM
