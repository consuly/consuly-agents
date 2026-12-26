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
    APPROVAL = "approval"
    """A person decides about each use."""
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


_PERSON = re.compile(r"[a-z0-9.!#$%&'+/=?^_`{|}~-]+")


def _recipient(value: str) -> str:
    value = value.lower()
    person, at, domain = value.rpartition("@")
    if value == "*":
        return value
    if not at or domain == "*" or not (person == "*" or _PERSON.fullmatch(person)):
        raise ValueError("a recipient looks like ana@example.com or *@example.com")
    _domain(domain)
    return value


Recipient = Annotated[str, AfterValidator(_recipient)]


def is_address(value: str) -> bool:
    """One plain address, without a name, a comment or a wildcard."""
    person, _, domain = value.lower().rpartition("@")
    plain = domain != "*" and not domain.startswith("*.") and _NAME.fullmatch(domain)
    return bool(len(value) <= 254 and _PERSON.fullmatch(person) and plain)


def may_receive(address: str, recipients: Iterable[str]) -> bool:
    address = address.lower()
    domain = address.rpartition("@")[2]
    return any(
        allowed in ("*", address)
        or (allowed.startswith("*@") and matches(domain, [allowed.removeprefix("*@")]))
        for allowed in recipients
    )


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


class EmailModule(Module):
    max_uses: int = Field(default=20, ge=1)
    recipients: tuple[Recipient, ...] = ()
    sender: str = Field(default="", alias="from")
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    """465 uses TLS from the start. Every other port must offer STARTTLS."""
    username: str | None = None
    password_env: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]*$")

    @model_validator(mode="after")
    def _check(self) -> "EmailModule":
        if (self.username is None) != (self.password_env is None):
            raise ValueError("username and password_env belong together")
        if self.mode is Mode.OFF:
            return self
        if not self.recipients or not self.smtp_host or not is_address(self.sender):
            raise ValueError("email needs recipients, smtp_host and an address in from")
        if self.mode is Mode.AUTOMATIC and "*" in self.recipients:
            raise ValueError('recipients = ["*"] is only possible with mode = "approval"')
        return self


def package_name(value: str) -> str:
    """The form in which PyPI compares names."""
    return re.sub(r"[-_.]+", "-", value).lower()


def _package(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?", value):
        raise ValueError("a package is only a name, such as requests")
    return package_name(value)


def _node_package(value: str) -> str:
    if not re.fullmatch(
        r"(@[A-Za-z0-9~_-][A-Za-z0-9~._-]*/)?[A-Za-z0-9~_-][A-Za-z0-9~._-]*", value
    ):
        raise ValueError("a package is only a name, such as express or @types/node")
    return value


class PackagesModule(Module):
    socket: Path = Path("/run/consuly-packages/downloader.sock")
    names: tuple[Annotated[str, AfterValidator(_package)], ...] = ()
    """What agents may ask for from PyPI. What those need comes along. Empty means any package with
    `approval`, and none with `automatic`."""
    node_names: tuple[Annotated[str, AfterValidator(_node_package)], ...] = ()
    """The same for npm."""

    @model_validator(mode="after")
    def _check(self) -> "PackagesModule":
        if self.mode is Mode.AUTOMATIC and not (self.names or self.node_names):
            raise ValueError('list the names, or use mode = "approval"')
        return self


class CodeModule(Module):
    socket: Path = Path("/run/consuly-sandbox/runner.sock")
    timeout_seconds: int = Field(default=60, ge=1, le=300)
    max_output_bytes: int = Field(default=20_000, ge=100, le=40_000)
    """Of each use, stdout and stderr together. Models get it in their prompt."""


class ScreenshotModule(Module):
    """Uses the sandbox of `code`, and does not exist without it."""

    max_uses: int = Field(default=50, ge=1)


class ToolsFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    ping: WebModule = WebModule()
    fetch: FetchModule = FetchModule()
    email: EmailModule = EmailModule()
    code: CodeModule = CodeModule()
    packages: PackagesModule = PackagesModule()
    screenshot: ScreenshotModule = ScreenshotModule()

    @property
    def secrets(self) -> list[str]:
        """Names of the variables that hold a secret."""
        return [self.email.password_env] if self.email.password_env else []


def load_tools(path: Path) -> ToolsFile:
    return ToolsFile.model_validate(tomllib.loads(path.read_text("utf-8")))
