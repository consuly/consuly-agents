"""Reads the models file. See config/models.example.toml."""

import tomllib
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Provider(StrEnum):
    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    GOOGLE = "google"
    DEEPSEEK = "deepseek"
    ALIBABA = "alibaba"
    MOONSHOTAI = "moonshotai"
    ZAI = "zai"
    OPENAI_COMPATIBLE = "openai-compatible"


# Consuly sets these itself. Changing them would bypass the budget or the typed answer.
RESERVED_FIELDS = frozenset(
    {
        "max_completion_tokens",
        "max_tokens",
        "messages",
        "model",
        "models",
        "n",
        "stream",
        "tool_choice",
        "tools",
    }
)


class ModelSpec(BaseModel):
    # Unknown keys are refused, so a pasted `api_key` fails. Input values are hidden
    # because the error would otherwise print that key.
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    provider: Provider
    model: str = Field(min_length=1)
    api_key_env: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]*$")
    base_url: str | None = Field(default=None, pattern=r"^https?://")

    max_parallel: int = Field(default=50, ge=1)
    """Calls at the same time, for all agents that use this alias."""
    max_output_tokens: int = Field(default=4096, ge=1)
    max_seconds: int = Field(default=120, ge=1)
    images: bool = False
    """Whether the model can see. Only then its agents get tools that show pictures."""

    extra_body: dict[str, Any] = Field(default_factory=dict)
    """Fields that an openai-compatible server understands and others do not."""

    @model_validator(mode="after")
    def _check(self) -> "ModelSpec":
        if self.provider is Provider.OPENAI_COMPATIBLE:
            if self.base_url is None:
                raise ValueError("openai-compatible models need a base_url")
        elif self.api_key_env is None:
            raise ValueError(f"{self.provider} models need api_key_env")
        elif self.extra_body:
            raise ValueError("only openai-compatible models can have an extra_body")
        if reserved := RESERVED_FIELDS & self.extra_body.keys():
            raise ValueError(f"extra_body cannot set {', '.join(sorted(reserved))}")
        return self


class ModelsFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    models: dict[str, ModelSpec]


def load_models(path: Path) -> dict[str, ModelSpec]:
    return ModelsFile.model_validate(tomllib.loads(path.read_text("utf-8"))).models
