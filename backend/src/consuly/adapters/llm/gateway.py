"""ModelGateway built on Pydantic AI."""

import asyncio
import json
from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from pydantic import TypeAdapter
from pydantic_ai.direct import model_request
from pydantic_ai.exceptions import (
    ModelConnectionError,
    ModelQuotaExceededError,
    ModelRateLimitError,
    ModelRequestRejectedError,
    ModelUnavailableError,
)
from pydantic_ai.messages import (
    BinaryContent,
    ModelRequest,
    ModelResponse,
    UserContent,
    UserPromptPart,
)
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.deepseek import DeepSeekChatModel
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.models.zai import ZaiModel
from pydantic_ai.providers.alibaba import AlibabaProvider
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.deepseek import DeepSeekProvider
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.providers.moonshotai import MoonshotAIProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.zai import ZaiProvider
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import RequestUsage

from consuly.adapters.llm.config import ModelSpec, Provider
from consuly.application.ports import (
    NO_IMAGES,
    CallLimit,
    ModelBusy,
    ModelRefused,
    Picture,
    Reply,
    Tool,
    ToolRequest,
)
from consuly.domain.events import ModelUsage

# Always set explicitly. Otherwise the SDKs read variables such as OPENAI_BASE_URL,
# and an unrelated setting on the host could send prompts to another server.
DEFAULT_BASE_URLS = {
    Provider.ANTHROPIC: "https://api.anthropic.com",
    Provider.OPENAI: "https://api.openai.com/v1",
    Provider.GOOGLE: "https://generativelanguage.googleapis.com",
    Provider.DEEPSEEK: "https://api.deepseek.com",
    Provider.ALIBABA: "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    Provider.MOONSHOTAI: "https://api.moonshot.ai/v1",
    Provider.ZAI: "https://api.z.ai/api/paas/v4",
}

_ANSWER = "answer"


class ModelConfigError(Exception):
    """The models file and the environment do not match."""


def build_model(alias: str, spec: ModelSpec, env: Mapping[str, str]) -> Model:
    key = env.get(spec.api_key_env, "") if spec.api_key_env else "not-needed"
    if not key:
        raise ModelConfigError(f"model '{alias}' needs the variable {spec.api_key_env}")
    url = spec.base_url or DEFAULT_BASE_URLS[spec.provider]
    match spec.provider:
        case Provider.ANTHROPIC:
            return AnthropicModel(spec.model, provider=AnthropicProvider(api_key=key, base_url=url))
        case Provider.GOOGLE:
            return GoogleModel(spec.model, provider=GoogleProvider(api_key=key, base_url=url))
        case Provider.DEEPSEEK:
            deepseek = DeepSeekProvider(api_key=key, base_url=url)
            return DeepSeekChatModel(spec.model, provider=deepseek)
        case Provider.ALIBABA:
            return OpenAIChatModel(spec.model, provider=AlibabaProvider(api_key=key, base_url=url))
        case Provider.MOONSHOTAI:
            moonshot = MoonshotAIProvider(api_key=key, base_url=url)
            return OpenAIChatModel(spec.model, provider=moonshot)
        case Provider.ZAI:
            return ZaiModel(spec.model, provider=ZaiProvider(api_key=key, base_url=url))
        case Provider.OPENAI | Provider.OPENAI_COMPATIBLE:
            return OpenAIChatModel(spec.model, provider=OpenAIProvider(api_key=key, base_url=url))


@dataclass(frozen=True, slots=True)
class ConfiguredModel:
    provider: Provider
    model: Model
    extra_body: Mapping[str, Any] = field(default_factory=dict)
    max_parallel: int = 50
    max_output_tokens: int = 4096
    max_seconds: int = 120
    images: bool = False


class PydanticAIGateway:
    def __init__(self, models: Mapping[str, ConfiguredModel]) -> None:
        self._models = models
        self._slots = {a: asyncio.Semaphore(m.max_parallel) for a, m in models.items()}

    @classmethod
    def from_specs(
        cls, specs: Mapping[str, ModelSpec], env: Mapping[str, str]
    ) -> "PydanticAIGateway":
        return cls(
            {
                alias: ConfiguredModel(
                    spec.provider,
                    build_model(alias, spec, env),
                    spec.extra_body,
                    spec.max_parallel,
                    spec.max_output_tokens,
                    spec.max_seconds,
                    spec.images,
                )
                for alias, spec in specs.items()
            }
        )

    @property
    def aliases(self) -> Sequence[str]:
        return sorted(self._models)

    def sees_images(self, model: str) -> bool:
        return self._target(model).images

    def slot(self, model: str) -> AbstractAsyncContextManager[None]:
        self._target(model)
        return self._slots[model]

    def limit[T](
        self,
        model: str,
        *,
        instructions: str,
        prompt: str,
        answer: type[T],
        tools: Sequence[Tool] = (),
        images: Mapping[str, Picture] = NO_IMAGES,
    ) -> CallLimit:
        target = self._target(model)
        # A token is at least one byte, so this can only be too high. The margin
        # covers what a provider adds around each tool.
        offered = _definitions(answer, tools)
        text = instructions + prompt
        for tool in offered:
            text += tool.name + (tool.description or "") + json.dumps(tool.parameters_json_schema)
        input_tokens = len(text.encode()) + 1000 * len(offered)
        input_tokens += sum(map(_image_tokens, images.values()))
        priced = ModelResponse(
            parts=[],
            usage=RequestUsage(input_tokens=input_tokens, output_tokens=target.max_output_tokens),
            model_name=target.model.model_name,
            provider_name=target.model.system,
            provider_url=target.model.base_url,
        )
        return CallLimit(
            input_tokens + target.max_output_tokens,
            _cost(target.provider, priced),
            target.max_seconds,
        )

    async def ask[T](
        self,
        model: str,
        *,
        instructions: str,
        prompt: str,
        answer: type[T],
        tools: Sequence[Tool] = (),
        images: Mapping[str, Picture] = NO_IMAGES,
    ) -> Reply[T]:
        target = self._target(model)
        settings = ModelSettings(max_tokens=target.max_output_tokens, max_retries=0)
        if target.extra_body:
            settings["extra_body"] = dict(target.extra_body)
        content: list[UserContent] = []
        for name, image in images.items():
            content += [f"{name}:", BinaryContent(image.png, media_type="image/png")]
        question = UserPromptPart([*content, prompt] if images else prompt)
        # Only the type of an error goes on: its text can contain the prompt.
        try:
            response = await model_request(
                target.model,
                [ModelRequest(parts=[question], instructions=instructions)],
                model_settings=settings,
                model_request_parameters=ModelRequestParameters(
                    output_mode="tool",
                    output_tools=_definitions(answer, tools),
                    allow_text_output=False,
                ),
            )
        except (ModelRateLimitError, ModelUnavailableError) as error:
            raise ModelBusy(type(error).__name__, error.retry_after) from None
        except (ModelQuotaExceededError, ModelRequestRejectedError) as error:
            raise ModelRefused(type(error).__name__) from None
        except ModelConnectionError as error:
            if error.phase in ("pool", "connect"):  # The request was never sent.
                raise ModelBusy(type(error).__name__) from None
            raise
        value = None
        request = None
        forms = {_ANSWER: answer, **{tool.name: tool.arguments for tool in tools}}
        # Only the first counts: we ask for one step at a time.
        for call in response.tool_calls:
            if call.tool_name in forms:
                adapter: TypeAdapter[Any] = TypeAdapter(forms[call.tool_name])
                with suppress(ValueError):
                    given = adapter.validate_json(call.args_as_json_str())
                    if call.tool_name == _ANSWER:
                        value = given
                    else:
                        arguments = adapter.dump_python(given, mode="json")
                        request = ToolRequest(call.tool_name, arguments)
                break
        measured = not response.usage.unmeasured_requests
        return Reply(
            value=value,
            usage=ModelUsage(
                # The configured provider, not the SDK's: every OpenAI-compatible
                # server would otherwise be recorded as OpenAI.
                provider=target.provider.value,
                model=response.model_name or target.model.model_name,
                input_tokens=response.usage.input_tokens if measured else None,
                output_tokens=response.usage.output_tokens if measured else None,
                cost_usd=_cost(target.provider, response),
            ),
            cut_off=response.finish_reason == "length",
            request=request,
        )

    def _target(self, model: str) -> ConfiguredModel:
        try:
            return self._models[model]
        except KeyError:
            raise ModelConfigError(f"unknown model alias '{model}'") from None


def _image_tokens(image: Picture) -> int:
    """More than any provider's published rule gives for one image.

    Claude takes at most 4,784 tokens and one for 28 x 28 pixels. OpenAI's small models take up to
    2.46 for 32 x 32 pixels, and Gemini at most 2,240 for any size.
    """
    return 2500 + image.width * image.height // 400


def _definitions(answer: type, tools: Sequence[Tool]) -> list[ToolDefinition]:
    """The answer and the tools look alike to a model: most providers support this form."""
    forms = [(_ANSWER, "Give your answer.", answer)]
    forms += [(tool.name, tool.description, tool.arguments) for tool in tools]
    return [
        ToolDefinition(
            name=name,
            description=description,
            parameters_json_schema=TypeAdapter(form).json_schema(),
            kind="output",
        )
        for name, description, form in forms
    ]


def _cost(provider: Provider, response: ModelResponse) -> Decimal | None:
    """An estimate from public prices, or None when the price is unknown."""
    if provider is Provider.OPENAI_COMPATIBLE:
        return None  # We cannot know what this server charges.
    try:
        return response.cost().total_price
    except (LookupError, ValueError):
        return None
