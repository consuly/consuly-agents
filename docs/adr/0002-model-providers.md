# 0002: Reach model providers through Pydantic AI

Status: accepted, 2026-12-25

## Context

We need commercial and open-weight models behind one interface, without a commercial licence.

## Decision

Use `pydantic-ai-slim` (MIT) inside `adapters/llm`, behind our own `ModelGateway` port. It has
dedicated support for OpenAI, Anthropic, Google, DeepSeek, Alibaba, Moonshot and Z.ai. Everything
else uses the `openai-compatible` provider.

Agents name a model by alias, defined in a TOML file. We always pass the key and the endpoint
explicitly, because the SDKs otherwise read ambient variables such as `OPENAI_BASE_URL`.

Rejected: **LiteLLM**. Malicious versions reached PyPI in March 2026 (1.82.7 and 1.82.8) and again
in October 2026 (1.107.0). A library that handles every provider key needs a better record.

## Consequences

- Cost is an estimate from public prices, and unknown for `openai-compatible` servers. Unknown is
  stored as null, never as zero.
- Providers differ in tool calling and structured output. Later work must test each one.
- If we must leave Pydantic AI, `any-llm-sdk` (Apache-2.0, Mozilla) is the first candidate.
