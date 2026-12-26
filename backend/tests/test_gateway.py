import asyncio
import json
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from pydantic_ai import models
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    BinaryContent,
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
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
from consuly.adapters.tools.config import load_tools
from consuly.application.ports import ModelBusy, ModelRefused, Picture, Reply, ToolRequest
from tools import FakeTool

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
    return asyncio.run(gateway.ask(model, instructions="Be brief", prompt="Hi", answer=City))


def gateway(provider: Provider, model: Model) -> PydanticAIGateway:
    return PydanticAIGateway({"m": ConfiguredModel(provider, model, max_output_tokens=50)})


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


@pytest.mark.parametrize(
    ("parts", "value", "request_"),
    [
        ([ToolCallPart("note", {"text": "hi"})], None, ToolRequest("note", {"text": "hi"})),
        ([ToolCallPart("note", {"wrong": "hi"})], None, None),
        ([ToolCallPart("shell", {"text": "hi"})], None, None),
        (
            [
                ToolCallPart("note", {"text": "first"}),
                ToolCallPart("answer", {"name": "Singapore", "population": 6}),
            ],
            None,
            ToolRequest("note", {"text": "first"}),
        ),
        (
            [ToolCallPart("answer", {"name": "Singapore", "population": 6})],
            City("Singapore", 6),
            None,
        ),
    ],
)
def test_a_model_can_ask_for_an_offered_tool_but_nothing_runs(
    parts: list[ToolCallPart], value: City | None, request_: ToolRequest | None
) -> None:
    async def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        assert [t.name for t in info.output_tools] == ["answer", "note"]
        assert info.output_tools[1].description == "Take a note."
        return ModelResponse(parts=parts)

    tool = FakeTool()
    model = gateway(Provider.OPENAI, FunctionModel(reply))
    result = asyncio.run(model.ask("m", instructions="", prompt="", answer=City, tools=[tool]))
    assert (result.value, result.request) == (value, request_)
    assert tool.ran == []
    alone = model.limit("m", instructions="", prompt="", answer=City).tokens
    assert model.limit("m", instructions="", prompt="", answer=City, tools=[tool]).tokens > alone


def test_limit_is_never_below_the_text_and_knows_public_prices() -> None:
    env = {"ANTHROPIC_API_KEY": "test-key"}
    specs = {
        "m": ModelSpec(
            provider=Provider.ANTHROPIC, model="claude-sonnet-4-5", api_key_env="ANTHROPIC_API_KEY"
        )
    }
    known = PydanticAIGateway.from_specs(specs, env)
    prompt = "漢" * 500
    limit = known.limit("m", instructions="", prompt=prompt, answer=City)
    assert limit.tokens > len(prompt.encode()) + 4096
    assert limit.cost_usd is not None
    assert limit.cost_usd > 0
    unknown = gateway(Provider.OPENAI_COMPATIBLE, TestModel())
    limit = unknown.limit("m", instructions="", prompt="x", answer=City)
    assert limit.cost_usd is None


def test_images_come_before_the_prompt_and_are_reserved() -> None:
    async def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        [part] = messages[0].parts
        assert isinstance(part, UserPromptPart)
        assert part.content == ["picture-1:", BinaryContent(b"png", media_type="image/png"), "Hi"]
        return ModelResponse(parts=[ToolCallPart("answer", {"name": "Singapore", "population": 6})])

    model = gateway(Provider.OPENAI, FunctionModel(reply))
    images = {"picture-1": Picture(b"png", 1280, 3000)}
    result = asyncio.run(model.ask("m", instructions="", prompt="Hi", answer=City, images=images))
    assert result.value == City("Singapore", 6)
    alone = model.limit("m", instructions="", prompt="Hi", answer=City).tokens
    # OpenAI's highest published rate for this size: 40 x 94 patches, 2.46 tokens for each.
    seen = model.limit("m", instructions="", prompt="Hi", answer=City, images=images).tokens
    assert seen - alone >= 40 * 94 * 2.46


def test_a_model_sees_images_only_if_the_file_says_so() -> None:
    specs = load_models(EXAMPLE.with_name("models.openrouter.example.toml"))
    env = {"OPENROUTER_API_KEY": "test-key"}
    assert PydanticAIGateway.from_specs(specs, env).sees_images("haiku")
    assert not gateway(Provider.OPENAI, TestModel()).sees_images("m")


def test_openrouter_example_sends_its_extra_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, Any]] = []

    class Local(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            sent.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            sent[-1]["authorization"] = self.headers["Authorization"]
            call = {"name": "answer", "arguments": '{"name": "Singapore", "population": 6}'}
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "1", "type": "function", "function": call}],
            }
            body = json.dumps(
                {
                    "id": "1",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "m",
                    "choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    specs = load_models(EXAMPLE.with_name("models.openrouter.example.toml"))
    assert set(specs) == {"deepseek", "haiku"}
    assert {spec.base_url for spec in specs.values()} == {"https://openrouter.ai/api/v1"}
    with ThreadingHTTPServer(("127.0.0.1", 0), Local) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        # Only this machine is ever contacted: the address is replaced before a client exists.
        url = f"http://127.0.0.1:{server.server_port}/v1"
        local = {a: spec.model_copy(update={"base_url": url}) for a, spec in specs.items()}
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
        gateway = PydanticAIGateway.from_specs(local, {"OPENROUTER_API_KEY": "test-key"})
        for alias, spec in specs.items():
            assert ask(gateway, alias).value == City("Singapore", 6)
            request = sent.pop()
            assert request["authorization"] == "Bearer test-key"
            assert request["model"] == spec.model
            assert request["tool_choice"] == "required"
            assert request["reasoning"] == {"effort": "none"}
            assert request["provider"]["data_collection"] == "deny"
        server.shutdown()


@pytest.mark.parametrize(
    "lines",
    [
        'provider = "openai-compatible"\nbase_url = "http://x"\nextra_body = {max_tokens = 9}',
        'provider = "openai"\napi_key_env = "K"\nextra_body = {seed = 1}',
    ],
)
def test_extra_fields_cannot_bypass_limits_or_be_ignored(tmp_path: Path, lines: str) -> None:
    file = tmp_path / "models.toml"
    file.write_text(f'[models.x]\nmodel = "m"\n{lines}\n')
    with pytest.raises(ValidationError, match="extra_body"):
        load_models(file)


def test_the_keys_example_names_every_key_and_holds_none() -> None:
    lines = (EXAMPLE.parents[1] / ".env.providers.example").read_text().splitlines()
    names = {line for line in lines if line and not line.startswith("#")}
    files = (EXAMPLE, EXAMPLE.with_name("models.openrouter.example.toml"))
    used = {s.api_key_env for f in files for s in load_models(f).values() if s.api_key_env}
    used |= set(load_tools(EXAMPLE.with_name("tools.example.toml")).secrets)
    assert names == {f"{name}=" for name in used}


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (429, ModelBusy),
        (503, ModelBusy),
        (400, ModelRefused),
        (401, ModelRefused),
        (402, ModelRefused),
        (404, ModelRefused),
        (500, ModelHTTPError),  # It may have been charged.
        (None, ModelBusy),  # Nothing listens there.
    ],
)
def test_errors_say_whether_to_wait_and_hold_no_content(
    monkeypatch: pytest.MonkeyPatch, status: int | None, error: type[Exception]
) -> None:
    requests = 0

    class Failing(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            nonlocal requests
            requests += 1
            self.rfile.read(int(self.headers["Content-Length"]))
            body = b'{"error": {"message": "you sent: Hi"}}'
            self.send_response(status or 0)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Retry-After", "7")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    with ThreadingHTTPServer(("127.0.0.1", 0), Failing) as server:
        url = f"http://127.0.0.1:{server.server_port}/v1"
        if status:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        else:
            server.server_close()
        spec = ModelSpec(provider=Provider.OPENAI_COMPATIBLE, model="m", base_url=url)
        with pytest.raises(error) as raised:
            ask(PydanticAIGateway.from_specs({"m": spec}, {}))
        if status:
            server.shutdown()
    assert requests == (1 if status else 0)
    if isinstance(raised.value, ModelBusy | ModelRefused):
        assert "Hi" not in str(raised.value)
    if isinstance(raised.value, ModelBusy) and status:
        assert raised.value.retry_after == 7


def test_unknown_alias_is_refused() -> None:
    with pytest.raises(ModelConfigError, match="nope"):
        ask(PydanticAIGateway({}), "nope")
