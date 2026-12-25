# Roadmap

Order matters more than dates. Each milestone needs its safety conditions from the
[threat model](threat-model.md).

1. **Foundation** (done): contribution rules, ledger, model gateway, health page.
2. **First collaboration:** store objectives, tasks, attempts, reports and findings. Run a
   planner, workers and a reviewer durably with DBOS. Enforce budgets, pause and stop. Access by password
   is done.
   The first scenario reconciles customer records from three systems, using synthetic data.
3. **Visibility:** live objective view, cost per model, ledger export and verification.
4. **Tools:** agents write, run and share code in isolated sandboxes, then use MCP tools. Permissions
   come from a config file. Each action is proposed by a model, approved
   by a rule or a person, executed by tested code, and reversible where possible.
5. **Shared knowledge:** search over confirmed findings. PostgreSQL full-text first, then
   `pgvector` if measurements show that it helps.
6. **Openness:** outside agents through A2A, OpenTelemetry traces, a Helm chart if needed.
