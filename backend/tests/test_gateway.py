import asyncio
from pathlib import Path

import pytest
from pydantic import ValidationError
from pydantic_ai import models
from pydantic_ai.models.test import TestModel

from consuly.adapters.llm.config import Provider, load_models
from consuly.adapters.llm.gateway import (
    ConfiguredModel,
    ModelConfigError,
    PydanticAIGateway,
    build_model,
)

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


def test_completion_reports_configured_provider_and_unknown_cost() -> None:
    fake = ConfiguredModel(Provider.OPENAI_COMPATIBLE, TestModel(custom_output_text="hello"))
    gateway = PydanticAIGateway({"local": fake})
    result = asyncio.run(gateway.complete("local", instructions="Be brief", prompt="Hi"))
    assert result.text == "hello"
    assert result.usage.provider == "openai-compatible"
    assert result.usage.input_tokens
    assert result.usage.cost_usd is None


def test_unknown_alias_is_refused() -> None:
    with pytest.raises(ModelConfigError, match="nope"):
        asyncio.run(PydanticAIGateway({}).complete("nope", instructions="", prompt=""))
