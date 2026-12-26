"""The `packages` module: chooses Python packages for the `code` tool. See docs/adr/0013.

A use gives a list with the SHA-256 of every archive. The list is stored and never changes, and
`code` gets exactly those archives. This process never opens them.
"""

import asyncio
import hashlib
import re
from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated
from uuid import UUID

import httpx
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from consuly.adapters.tools.config import Mode, PackagesModule, package_name
from consuly.application.ports import PACKAGES, ToolOutput
from consuly.domain.redaction import Json

MAX_REQUESTED = 20
MAX_ARCHIVES = 100
MAX_BYTES = 100_000_000
"""For the archives of one list."""
PACKAGE = r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,98}[A-Za-z0-9])?==[A-Za-z0-9][A-Za-z0-9.!+_-]{0,48}$"
ARCHIVE = r"^[A-Za-z0-9_][A-Za-z0-9._+!-]{0,190}\.whl$"
SHA256 = r"^[0-9a-f]{64}$"
LIST = "packages.txt"
"""The stored file, with one line for each archive, in the form of sha256sum."""
_LINE = re.compile(rf"({SHA256[1:-1]})  ({ARCHIVE[1:-1]})")


class DownloadFailed(Exception):
    """The message is written for the agent."""


@dataclass(frozen=True, slots=True)
class Wanted:
    """Arguments of the packages tool."""

    packages: Annotated[
        list[str],
        Field(
            min_length=1,
            max_length=MAX_REQUESTED,
            description="Each with its exact version, such as requests==2.32.5",
        ),
    ]


class _Archive(BaseModel):
    sha256: Annotated[str, Field(pattern=SHA256)]
    file: Annotated[str, Field(pattern=ARCHIVE)]


_WANTED = TypeAdapter(Wanted)
_FOUND = TypeAdapter(list[_Archive])


@dataclass(frozen=True)
class Downloads:
    """The downloader, a container of its own. See consuly/adapters/downloads."""

    socket: Path

    async def resolve(self, packages: list[str]) -> str:
        """The list to store."""
        async with self._client() as client:
            response = await _post(client, "/resolve", {"packages": packages})
        try:
            found = _FOUND.validate_json(response.content)
        except ValidationError:
            raise DownloadFailed("the downloader gave no valid answer") from None
        return "".join(f"{item.sha256}  {item.file}\n" for item in found)

    async def archives(self, stored: str) -> list[tuple[str, bytes]]:
        """The name and content of every archive on the list, unchanged since it was made."""
        lines = [_LINE.fullmatch(line) for line in stored.splitlines()]
        if not lines or len(lines) > MAX_ARCHIVES:
            raise DownloadFailed("the list of packages is not valid")
        found, size = [], 0
        async with self._client() as client:
            for line in lines:
                if line is None:
                    raise DownloadFailed("the list of packages is not valid")
                sha256, name = line.groups()
                content = (
                    await _post(client, "/archive", {"sha256": sha256, "file": name})
                ).content
                if hashlib.sha256(content).hexdigest() != sha256:
                    raise DownloadFailed(f"{name} was changed")
                size += len(content)
                if size > MAX_BYTES:
                    raise DownloadFailed("the packages are too large")
                found.append((name, content))
        return found

    def _client(self) -> httpx.AsyncClient:
        transport = httpx.AsyncHTTPTransport(uds=str(self.socket))
        return httpx.AsyncClient(
            transport=transport, base_url="http://downloader", trust_env=False, timeout=150
        )


async def _post(client: httpx.AsyncClient, path: str, body: Json) -> httpx.Response:
    try:
        response = await client.post(path, json=body)
    except httpx.ConnectError:
        raise DownloadFailed("the downloader is not available") from None
    except httpx.HTTPError as error:
        raise DownloadFailed(f"the downloader was lost: {type(error).__name__}") from None
    if response.status_code == httpx.codes.OK:
        return response
    try:
        reason = str(response.json()["error"])
    except (ValueError, KeyError, TypeError):
        reason = f"the downloader answered {response.status_code}"
    raise DownloadFailed(reason[:5000])


@dataclass(frozen=True)
class Packages:
    limits: PackagesModule
    downloads: Downloads
    name: str = field(default=PACKAGES, init=False)
    arguments: type = field(default=Wanted, init=False)
    max_seconds: int = field(default=150, init=False)
    repeatable: bool = field(default=True, init=False)
    _places: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(2), init=False, repr=False
    )

    @property
    def description(self) -> str:
        only = f" Only these: {', '.join(self.limits.names)}." if self.limits.names else ""
        wait = " A person decides about each use before it runs." if self.needs_approval else ""
        return (
            "Choose Python packages from PyPI for the code tool, with everything they need. The "
            "list is stored, and 'package_list' shows its identifier. Every use of code that needs "
            "them takes it in 'packages', also by another agent. Ask for all packages at once. "
            "Releases of the last seven days and packages without a ready-made "
            f"wheel are not available. A wrong version shows which ones exist.{only}{wait}"
        )

    @property
    def needs_approval(self) -> bool:
        return self.limits.mode is Mode.APPROVAL

    @property
    def max_uses(self) -> int:
        return self.limits.max_uses

    @property
    def policy(self) -> str:
        return self.limits.policy

    def check(self, arguments: Mapping[str, Json]) -> str | None:
        wanted = _WANTED.validate_python(arguments).packages
        for package in wanted:
            if not re.fullmatch(PACKAGE, package):
                return "each package needs its exact version and nothing else: requests==2.32.5"
            name = package_name(package.partition("==")[0])
            if self.limits.names and name not in self.limits.names:
                return f"{name} is not on the list of allowed packages"
        return None

    def slot(self, arguments: Mapping[str, Json]) -> AbstractAsyncContextManager[None]:
        return self._places

    async def run(self, arguments: Mapping[str, Json], call_id: UUID) -> ToolOutput:
        try:
            stored = await self.downloads.resolve(_WANTED.validate_python(arguments).packages)
        except DownloadFailed as error:
            return ToolOutput(False, str(error))
        text = (
            f"Chosen, with everything they need:\n{stored}\nTo use them, set 'packages' to "
            f"{call_id} in each use of code. They are installed before the command starts."
        )
        return ToolOutput(True, text, {LIST: stored})
