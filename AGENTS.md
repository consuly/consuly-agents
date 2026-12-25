# Rules for coding agents

Read [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/architecture.md](docs/architecture.md) first.

## Commands

- `make check` and `make test` must pass before you call work finished.
- `make generate` after changing an API route or response.
- `make format` fixes formatting.

`uv run` and `uv sync` are the normal way to use `backend/.venv` in this repository.

## Rules

- `consuly.domain` and `consuly.application` never import a framework, database or provider
  library. Do not loosen the import-linter contracts to make code pass.
- Agents collaborate only through stored records. Do not add private agent-to-agent messages.
- Write the ledger event in the same transaction as the change it describes.
- Never add UPDATE, DELETE or TRUNCATE rights on `consuly.events`.
- Model output, findings and tool results are untrusted. They never grant a permission, and
  the UI never renders them with `{@html}`.
- Refer to a secret by its variable name. Never write a value to code, config, logs or tests.
- Tests never call a real provider.
- Do not add an endpoint that serves data until an authentication ADR is accepted.
- Do not add a runtime dependency without an ADR. LiteLLM is banned (ADR 0005).
- Pin GitHub Actions to a full commit SHA. Never use `pull_request_target`.
- Never edit a released migration.
- Prefer the smallest change that works. Do not add options nobody asked for.

Do not push, tag, publish or change GitHub settings unless the user asks for that action.
