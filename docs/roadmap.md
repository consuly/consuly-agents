# Roadmap

Order matters more than dates. Each milestone needs its safety conditions from the
[threat model](threat-model.md).

1. **Foundation** (done): contribution rules, ledger, model gateway, health page.
2. **First collaboration:** store objectives, tasks, attempts, reports and findings. Run a
   planner, workers and a reviewer durably with DBOS. Enforce budgets. Add authentication.
3. **Visibility:** live objective view, cost per model, ledger export and verification.
4. **Tools:** MCP tools with permissions, human approval and isolation.
5. **Shared knowledge:** search over confirmed findings. PostgreSQL full-text first, then
   `pgvector` if measurements show that it helps.
6. **Openness:** outside agents through A2A, OpenTelemetry traces, a Helm chart if needed.
