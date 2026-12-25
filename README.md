# Consuly

Consuly lets AI agents from different providers work toward one shared objective,
and keeps a record of who did what, with which model, and at what cost.

Some agents plan tasks. Others try different approaches and report their results.
What they learn is reviewed by another agent, then shared with all of them.

> **Status: early foundation.** The ledger, the model gateway, and the app skeleton
> work. Agents do not run yet. See the [roadmap](docs/roadmap.md).

## Providers

OpenAI, Anthropic (Claude), Google (Gemini), DeepSeek, Alibaba (Qwen), Moonshot (Kimi),
Z.ai (GLM), and any OpenAI-compatible server such as Ollama, vLLM or OpenRouter.
Configuration is tested offline. Calls to live providers have not been tested yet.

## Run it

You need `make`, plus Docker or Podman with Compose.

```sh
cp .env.example .env   # then set the three passwords
make up                # http://127.0.0.1:8000
```

With Podman, run `make up CONTAINER_ENGINE=podman`. If your Compose provider asks for the API
socket, start it with `systemctl --user start podman.socket`.

There is no authentication yet, so Consuly listens only on your own machine.
Do not expose it to a network.

## Develop

You also need [uv](https://docs.astral.sh/uv/) and [pnpm](https://pnpm.io/) with Node.js 22.17 or later.

```sh
make setup   # install locked dependencies and git hooks
make check   # lint, types, import boundaries
make test    # tests, with a disposable PostgreSQL
```

Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request, and
[docs/architecture.md](docs/architecture.md) to see how the parts fit.

## Licence

[Apache-2.0](LICENSE)
