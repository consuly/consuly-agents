"""Reads the tools file. See config/tools.example.toml and docs/adr/0009-tools.md."""

import hashlib
import re
import tomllib
from collections.abc import Iterable
from enum import StrEnum
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


class Mode(StrEnum):
    OFF = "off"
    AUTOMATIC = "automatic"


_NAME = re.compile(r"(\*\.)?([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)*[a-z0-9]([a-z0-9-]*[a-z0-9])?")


def _domain(value: str) -> str:
    value = value.lower()
    if value != "*" and not _NAME.fullmatch(value):
        raise ValueError(
            "a domain looks like example.com, *.example.com or *. Leave out https:// and paths, "
            "and write other alphabets in their xn-- form"
        )
    return value


Domain = Annotated[str, AfterValidator(_domain)]


def matches(host: str, domains: Iterable[str]) -> bool:
    """`example.com` is only itself. `*.example.com` is every name below it. `*` is all."""
    host = host.lower().removesuffix(".")
    return any(
        domain in ("*", host) or (domain.startswith("*.") and host.endswith(domain[1:]))
        for domain in domains
    )


class Module(BaseModel):
    # Unknown keys are refused, so that a misspelled limit is not ignored.
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    mode: Mode = Mode.OFF
    max_uses: int = Field(default=200, ge=1)
    """For one objective, by all its agents together."""

    @property
    def policy(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class WebModule(Module):
    domains: tuple[Domain, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> "WebModule":
        if self.mode is not Mode.OFF and not self.domains:
            raise ValueError('list the domains, or use ["*"] for every public site')
        return self


class FetchModule(WebModule):
    max_bytes: int = Field(default=1_000_000, ge=1, le=10_000_000)


class ToolsFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    ping: WebModule = WebModule()
    fetch: FetchModule = FetchModule()


def load_tools(path: Path) -> ToolsFile:
    return ToolsFile.model_validate(tomllib.loads(path.read_text("utf-8")))
