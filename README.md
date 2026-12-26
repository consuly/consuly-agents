# Consuly Agents: auditable AI agents that work together

Consuly Agents is an open source platform where AI agents from different providers work toward
one shared objective. Some plan, others try different approaches, and they share what they learn,
with a record of who did what, with which model, and at what cost.

Built by [Consuly](https://consuly.ai), an applied AI lab in Singapore that helps businesses
consolidate, transform and reshape their data. **Need it deployed or adapted? [Work with us](#work-with-us).**

> **Status: early.** Agents can plan, work and review through the API, with budgets, pause and stop. They
> can read web pages and send email if you allow it, and there is no interface yet. Tested with simulated models only.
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
we are building toward. Only the first has an [example](examples/customers/README.md) so far:

- **Consolidate:** reconcile the same customers across several systems, and flag conflicts for a person.
- **Transform:** turn contracts or invoices into structured records that cite their source page.
- **Manipulate:** normalise dates, currencies and addresses without losing values silently.

## Providers

OpenAI, Anthropic (Claude), Google (Gemini), DeepSeek, Alibaba (Qwen), Moonshot (Kimi),
Z.ai (GLM), and any OpenAI-compatible server such as Ollama, vLLM or OpenRouter.
Tested live through OpenRouter only, with DeepSeek and Claude Haiku. The other configurations are
tested offline.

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

Choose the models and add their keys, then run `make up` again. With one OpenRouter key:

```sh
cp config/models.openrouter.example.toml config/models.toml
cp .env.providers.example .env.providers && chmod 600 .env.providers   # then add the key
```

For direct providers, start from `config/models.example.toml` instead and keep the models you use. The
commands below use the alias `haiku`.

```sh
api() { curl -sS -u "your-name:$CONSULY_PASSWORD" -H 'Content-Type: application/json' "$@"; }
url=http://127.0.0.1:8000/api

api $url/agents -d '{"name": "Planner", "role": "planner", "model": "haiku"}'
api $url/agents -d '{"name": "Worker", "role": "worker", "model": "haiku"}'
api $url/agents -d '{"name": "Reviewer", "role": "reviewer", "model": "haiku"}'
api $url/objectives -d '{"goal": "...", "success_criteria": ["..."],
  "budget": {"max_cost_usd": "2", "max_tokens": 300000, "max_seconds": 1800}}'

# Use the identifiers returned above.
api $url/objectives/OBJECTIVE/run -d '{"planner": "...", "workers": ["..."], "reviewer": "..."}'
api $url/objectives/OBJECTIVE/events

# Pause everything at once. "resume" continues, and "stop" is final.
api $url/controls -d '{"action": "pause", "scope": "all", "reason": "checking"}'
```

Agents have no tools until you switch them on. To let workers read web pages or send email, copy
`config/tools.example.toml` to `config/tools.toml`. Set each tool to `approval` or `automatic`, list the domains
and recipients, run `make up` again, and register workers with `"tools": ["fetch", "email"]`. With `approval`, a use
waits until you answer:

```sh
api $url/approvals                                       # shows exactly what would run
api $url/approvals/CALL -d '{"approve": false, "reason": "Too long"}'
```

Workers can also run code, each time in a new VM without a network. That needs a Linux computer with KVM and an
installation: see [the sandbox](deploy/sandbox/README.md). Before you approve a request with `start_from`, read the
stored files that it names:

```sh
api $url/objectives/OBJECTIVE/files/IDENTIFIER
```

A list in `packages` can be read in the same way. With `screenshot`, workers can look at the pages they build, and so can you:

```sh
api $url/objectives/OBJECTIVE/images/IDENTIFIER > page.png
```

[ADR 0009](docs/adr/0009-tools.md) and [ADR 0010](docs/adr/0010-approval-and-email.md) say what this protects against and
what it does not.

To see a complete run, try the [customer example](examples/customers/README.md).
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
