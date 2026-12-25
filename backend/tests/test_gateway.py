import asyncio
from dataclasses import dataclass
from pathlib import Path

import pytest
from pydantic import ValidationError
from pydantic_ai import models
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RequestUsage

from consuly.adapters.llm.config import ModelSpec, Provider, load_models
from consuly.adapters.llm.gateway import (
    ConfiguredModel,
    ModelConfigError,
    PydanticAIGateway,
    build_model,
)
from consuly.application.ports import Reply

models.ALLOW_MODEL_REQUESTS = False  # no test may reach a real provider

EXAMPLE = Path(__file__).parents[2] / "config" / "models.example.toml"
HOSTS = {
    "claude": "https://api.anthropic.com",
    "gpt": "https://api.openai.com/v1",
    "gemini": "https://generativelanguage.googleapis.com",
    "deepseek": "https://api.deepseek.com",
    "qwen": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    "kimi": "https://api.moonshot.ai/v1",
    "glm": "https://api.z.ai/api/paas/v4",
    "local": "http://localhost:11434/v1",
}


@pytest.mark.parametrize("alias", HOSTS)
def test_example_models_use_their_own_endpoint(alias: str, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OPENAI", "ANTHROPIC", "MOONSHOTAI", "GOOGLE_GEMINI"):
        monkeypatch.setenv(f"{name}_BASE_URL", "https://attacker.example")
    spec = load_models(EXAMPLE)[alias]
    env = {spec.api_key_env: "test-key"} if spec.api_key_env else {}
    model = build_model(alias, spec, env)
    assert model.model_name == spec.model
    assert (model.base_url or "").rstrip("/") == HOSTS[alias]


def test_example_covers_every_provider() -> None:
    specs = load_models(EXAMPLE)
    assert set(specs) == set(HOSTS)
    assert {s.provider for s in specs.values()} == set(Provider)


def test_missing_key_names_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "ambient")  # must not be used silently
    with pytest.raises(ModelConfigError, match="OPENAI_API_KEY"):
        build_model("gpt", load_models(EXAMPLE)["gpt"], {})


@pytest.mark.parametrize("field", ["api_key", "api_key_env"])
def test_pasted_key_is_refused_without_being_printed(tmp_path: Path, field: str) -> None:
    file = tmp_path / "models.toml"
    file.write_text(f'[models.x]\nprovider = "openai"\nmodel = "m"\n{field} = "sk-pasted"\n')
    with pytest.raises(ValidationError) as error:
        load_models(file)
    assert "sk-pasted" not in str(error.value)


@dataclass(frozen=True)
class City:
    name: str
    population: int


def ask(gateway: PydanticAIGateway, model: str = "m") -> Reply[City]:
    return asyncio.run(
        gateway.ask(model, instructions="Be brief", prompt="Hi", answer=City, max_output_tokens=50)
    )


def gateway(provider: Provider, model: Model) -> PydanticAIGateway:
    return PydanticAIGateway({"m": ConfiguredModel(provider, model)})


def test_answer_is_typed_and_reports_provider_and_unknown_cost() -> None:
    fake = TestModel(custom_output_args={"name": "Singapore", "population": 6})
    reply = ask(gateway(Provider.OPENAI_COMPATIBLE, fake))
    assert reply.value == City("Singapore", 6)
    assert reply.usage.provider == "openai-compatible"
    assert reply.usage.input_tokens
    assert reply.usage.cost_usd is None
    settings = fake.last_model_request_parameters
    assert settings is not None
    assert not settings.allow_text_output


@pytest.mark.parametrize(
    "part",
    [
        TextPart("Singapore"),
        ToolCallPart("answer", {"name": "Singapore"}),
        ToolCallPart("answer", "{not json"),
        ToolCallPart("shell", {"name": "Singapore", "population": 6}),
    ],
)
def test_an_answer_in_the_wrong_form_is_no_answer_but_its_use_counts(
    part: TextPart | ToolCallPart,
) -> None:
    async def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        assert info.model_settings == {"max_tokens": 50, "max_retries": 0}
        return ModelResponse(parts=[part], usage=RequestUsage(input_tokens=5, output_tokens=7))

    result = ask(gateway(Provider.OPENAI, FunctionModel(reply)))
    assert result.value is None
    assert (result.usage.input_tokens, result.usage.output_tokens) == (5, 7)


def test_limit_is_never_below_the_text_and_knows_public_prices() -> None:
    env = {"ANTHROPIC_API_KEY": "test-key"}
    specs = {
        "m": ModelSpec(
            provider=Provider.ANTHROPIC, model="claude-sonnet-4-5", api_key_env="ANTHROPIC_API_KEY"
        )
    }
    known = PydanticAIGateway.from_specs(specs, env)
    prompt = "漢" * 500
    limit = known.limit("m", instructions="", prompt=prompt, answer=City, max_output_tokens=100)
    assert limit.tokens > len(prompt.encode()) + 100
    assert limit.cost_usd is not None
    assert limit.cost_usd > 0
    unknown = gateway(Provider.OPENAI_COMPATIBLE, TestModel())
    limit = unknown.limit("m", instructions="", prompt="x", answer=City, max_output_tokens=100)
    assert limit.cost_usd is None


def test_unknown_alias_is_refused() -> None:
    with pytest.raises(ModelConfigError, match="nope"):
        ask(PydanticAIGateway({}), "nope")
