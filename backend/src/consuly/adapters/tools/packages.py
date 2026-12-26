"""The `packages` module: chooses Python and Node packages for the `code` tool. See docs/adr/0013.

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
MAX_ARCHIVES = 400
MAX_BYTES = 100_000_000
"""For the archives of one list."""
PACKAGE = r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,98}[A-Za-z0-9])?==[A-Za-z0-9][A-Za-z0-9.!+_-]{0,48}$"
_NODE_NAME = r"(@[A-Za-z0-9~_-][A-Za-z0-9~._-]{0,99}/)?[A-Za-z0-9~_-][A-Za-z0-9~._-]{0,99}"
NODE_PACKAGE = rf"^{_NODE_NAME}@[0-9]+\.[0-9]+\.[0-9]+([+-][A-Za-z0-9.+-]{{1,50}})?$"
ARCHIVE = r"^[A-Za-z0-9_][A-Za-z0-9._+!-]{0,190}\.whl$"
NODE_FOLDER = rf"^(node_modules/{_NODE_NAME}/){{0,9}}node_modules/{_NODE_NAME}$"
SHA256 = r"^[0-9a-f]{64}$"
LIST = "packages.txt"
"""The stored file, with one line for each archive: its SHA-256 and its name. For Node, the name is
the folder that it belongs in, and the package follows."""
_LINE = re.compile(
    rf"(?P<sha256>{SHA256[1:-1]})  "
    rf"((?P<wheel>{ARCHIVE[1:-1]})"
    rf"|(?P<folder>{NODE_FOLDER[1:-1]})  (?P<package>{NODE_PACKAGE[1:-1]}))"
)


class DownloadFailed(Exception):
    """The message is written for the agent."""


@dataclass(frozen=True, slots=True)
class Wanted:
    """Arguments of the packages tool."""

    packages: Annotated[
        list[str],
        Field(
            max_length=MAX_REQUESTED,
            description="From PyPI, each with its exact version, such as requests==2.32.5",
        ),
    ] = field(default_factory=list)
    node: Annotated[
        list[str],
        Field(
            max_length=MAX_REQUESTED,
            description="From npm, each with its exact version, such as express@5.1.0",
        ),
    ] = field(default_factory=list)


class Archive(BaseModel):
    sha256: Annotated[str, Field(pattern=SHA256)]
    file: Annotated[str, Field(pattern=f"{ARCHIVE}|{NODE_FOLDER}")]
    package: Annotated[str, Field(pattern=f"^$|{NODE_PACKAGE}")] = ""
    """Only for Node, because the folder does not name the version."""

    def __str__(self) -> str:
        return "  ".join(filter(None, (self.sha256, self.file, self.package)))


_WANTED = TypeAdapter(Wanted)
_FOUND = TypeAdapter(list[Archive])


@dataclass(frozen=True)
class Downloads:
    """The downloader, a container of its own. See consuly/adapters/downloads."""

    socket: Path

    async def resolve(self, packages: list[str], node: list[str]) -> str:
        """The list to store."""
        async with self._client() as client:
            response = await _post(client, "/resolve", {"packages": packages, "node": node})
        try:
            found = _FOUND.validate_json(response.content)
        except ValidationError:
            raise DownloadFailed("the downloader gave no valid answer") from None
        return "".join(f"{archive}\n" for archive in found)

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
                sha256, name = line["sha256"], line["wheel"] or line["folder"]
                wanted = {"sha256": sha256, "file": name, "package": line["package"] or ""}
                content = (await _post(client, "/archive", wanted)).content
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
    shows_images: bool = field(default=False, init=False)
    _places: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(2), init=False, repr=False
    )

    @property
    def description(self) -> str:
        only = ""
        for kind, names in (("PyPI", self.limits.names), ("npm", self.limits.node_names)):
            if names or not self.needs_approval:
                only += f" From {kind} only these: {', '.join(names) or 'none'}."
        wait = " A person decides about each use before it runs." if self.needs_approval else ""
        return (
            "Choose packages from PyPI and npm for the code tool, with everything they need. The "
            "list is stored, and 'package_list' shows its identifier. Every use of code that needs "
            "them takes it in 'packages', also by another agent. Ask for all packages at once. "
            "Releases of the last seven days and Python packages without a "
            "ready-made wheel are not available. Install scripts of npm packages do not run. "
            f"A wrong version shows which ones exist.{only}{wait}"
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
        wanted = _WANTED.validate_python(arguments)
        if not all(re.fullmatch(PACKAGE, package) for package in wanted.packages):
            return "each package needs its exact version and nothing else: requests==2.32.5"
        if not all(re.fullmatch(NODE_PACKAGE, package) for package in wanted.node):
            return "each Node package needs its exact version and nothing else: express@5.1.0"
        python = [package_name(package.partition("==")[0]) for package in wanted.packages]
        node = [package.rpartition("@")[0] for package in wanted.node]
        if not python and not node:
            return "name at least one package"
        if len(set(node)) < len(node):
            return "each Node package can be there only once"
        for names, allowed in ((python, self.limits.names), (node, self.limits.node_names)):
            for name in names:
                if name not in allowed and (allowed or not self.needs_approval):
                    return f"{name} is not on the list of allowed packages"
        return None

    def slot(self, arguments: Mapping[str, Json]) -> AbstractAsyncContextManager[None]:
        return self._places

    async def run(self, arguments: Mapping[str, Json], call_id: UUID) -> ToolOutput:
        try:
            wanted = _WANTED.validate_python(arguments)
            stored = await self.downloads.resolve(wanted.packages, wanted.node)
        except DownloadFailed as error:
            return ToolOutput(False, str(error))
        text = (
            f"Chosen, with everything they need:\n{stored}\nTo use them, set 'packages' to "
            f"{call_id} in each use of code. They are installed before the command starts."
        )
        return ToolOutput(True, text, {LIST: stored})
