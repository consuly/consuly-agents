# Consuly Agents: auditable AI agents that work together

Consuly Agents is an open source platform where AI agents from different providers work toward
one shared objective. Some plan, others try different approaches, and they share what they learn,
with a record of who did what, with which model, and at what cost.

Built by [Consuly](https://consuly.ai), an applied AI lab in Singapore that helps businesses
consolidate, transform and reshape their data. **Need it deployed or adapted? [Work with us](#work-with-us).**

> **Status: early.** Agents can plan, work and review through the API, with budgets, pause and stop. They
> only exchange text: they have no tools and no interface yet. Tested with simulated models only.
> See the [roadmap](docs/roadmap.md).

## Why auditable

When several models work on something that matters, you need to be able to show what happened.
The foundation is built around that:

- **Every event names its actor.** Model calls can also record the model, its tokens and its
  estimated cost.
- **Tampering is detectable.** Events are hash-chained, and the app has no permission to change or
  delete them. The [limits](docs/adr/0004-ledger.md#limits) are documented.
- **No agent approves its own finding.** Another agent has to review it, and a finding without
  evidence cannot be confirmed.
- **Secrets stay out of the record.** Known keys and common key formats are removed before storage.

## What it is for

You define each objective, its success criteria and its budget. These examples show the data work
we are building toward. They do not run yet:

- **Consolidate:** reconcile the same customers across several systems, and flag conflicts for a person.
- **Transform:** turn contracts or invoices into structured records that cite their source page.
- **Manipulate:** normalise dates, currencies and addresses without losing values silently.

## Providers

OpenAI, Anthropic (Claude), Google (Gemini), DeepSeek, Alibaba (Qwen), Moonshot (Kimi),
Z.ai (GLM), and any OpenAI-compatible server such as Ollama, vLLM or OpenRouter.
Configuration is tested offline. Calls to live providers have not been tested yet.

## Run it

You need `make`, plus Docker or Podman with Compose.

```sh
cp .env.example .env   # then set the four passwords
make up                # http://127.0.0.1:8000
```

With Podman, run `make up CONTAINER_ENGINE=podman`. If your Compose provider asks for the API
socket, start it with `systemctl --user start podman.socket`.

Sign in with your name and the `CONSULY_PASSWORD` from `.env`. In a script, use
`curl -u "your-name" http://127.0.0.1:8000/` and enter the password when asked.

Consuly is meant for supervised, short-lived deployments and listens only on its own machine. To use
it from another one, open a tunnel with `ssh -L 8000:127.0.0.1:8000 your-server`. Do not expose the
port to a network: see [ADR 0006](docs/adr/0006-access.md).

### Give agents an objective

Copy `config/models.example.toml` to `config/models.toml` and keep the models you use. Put their keys in
`.env.providers`, for example `ANTHROPIC_API_KEY=...`, then run `make up` again.

```sh
api() { curl -sS -u "your-name:$CONSULY_PASSWORD" -H 'Content-Type: application/json' "$@"; }
url=http://127.0.0.1:8000/api

api $url/agents -d '{"name": "Planner", "role": "planner", "model": "claude"}'
api $url/agents -d '{"name": "Worker", "role": "worker", "model": "claude"}'
api $url/agents -d '{"name": "Reviewer", "role": "reviewer", "model": "claude"}'
api $url/objectives -d '{"goal": "...", "success_criteria": ["..."],
  "budget": {"max_cost_usd": "2", "max_tokens": 300000, "max_seconds": 1800}}'

# Use the identifiers returned above.
api $url/objectives/OBJECTIVE/run -d '{"planner": "...", "workers": ["..."], "reviewer": "..."}'
api $url/objectives/OBJECTIVE/events

# Pause everything at once. "resume" continues, and "stop" is final.
api $url/controls -d '{"action": "pause", "scope": "all", "reason": "checking"}'
```

The full API is described in [docs/architecture.md](docs/architecture.md#the-api).

### Remove it

This permanently deletes the database, including the ledger. Back it up first if you need the record.

```sh
docker compose down --volumes   # or: podman compose down --volumes
rm .env .env.providers
```

Then revoke the provider keys you created for the test.

## Develop

You also need [uv](https://docs.astral.sh/uv/) and [pnpm](https://pnpm.io/) with Node.js 22.17 or later.

```sh
make setup   # install locked dependencies and git hooks
make check   # lint, types, import boundaries
make test    # tests, with a disposable PostgreSQL
```

Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request, and
[docs/architecture.md](docs/architecture.md) to see how the parts fit.

## Work with us

The software is free to use, including commercially. If you would like experts to help, Consuly offers:

- **Deployment** on your own infrastructure, with the models you choose;
- **Custom features** and integrations with your systems;
- **Data projects:** consolidation, transformation and manipulation that you can audit.

Tell us what you want your agents to accomplish: **[sales@consuly.ai](mailto:sales@consuly.ai)**.
For anything else, write to [info@consuly.ai](mailto:info@consuly.ai) or visit [consuly.ai](https://consuly.ai).

Community help is described in [SUPPORT.md](SUPPORT.md).

## Licence

[Apache-2.0](LICENSE). Copyright 2026 Consuly Pte. Ltd. and contributors. The licence covers the code,
not the Consuly name or logo.
