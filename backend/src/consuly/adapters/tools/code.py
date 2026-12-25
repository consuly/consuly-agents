"""The `code` module: runs agent code in a VM of its own, without a network. See docs/adr/0011.

This process never runs that code. It hands it to the runner in deploy/sandbox, over a socket.
"""

import asyncio
import json
from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Annotated
from uuid import UUID

import httpx
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from consuly.adapters.tools.config import CodeModule, Mode
from consuly.adapters.tools.packages import LIST, DownloadFailed, Downloads
from consuly.application.ports import ToolOutput
from consuly.domain.redaction import Json

MAX_FILES_BYTES = 500_000
"""For the files that an agent sends with one use."""
MAX_STORED_FILES = 200
MAX_STORED_BYTES = 1_000_000
"""For the files that one use leaves behind. The sandbox keeps to the same limits."""
MAX_PARALLEL = 2
"""The runner refuses more."""
_MARGIN_SECONDS = 120
"""For the packages, for the VM to start, about eight seconds, and to be removed."""


@dataclass(frozen=True, slots=True)
class File:
    path: Annotated[str, Field(max_length=200, description="Such as src/main.py")]
    text: str


@dataclass(frozen=True, slots=True)
class Program:
    """Arguments of the code tool."""

    command: Annotated[
        str, Field(min_length=1, max_length=5000, description="For bash, such as pytest -q")
    ]
    files: Annotated[
        list[File], Field(max_length=50, description="Written to the working folder first")
    ]
    start_from: Annotated[
        list[str],
        Field(
            max_length=5,
            description="Identifiers from 'stored_files'. Their files are written before 'files'",
        ),
    ] = field(default_factory=list)
    packages: Annotated[str, Field(description="The identifier from 'package_list', or empty")] = ""


class _Result(BaseModel):
    exit_code: int | None
    stdout: str
    stderr: str
    # An older sandbox does not send these.
    files: list[File] = []
    left_out: int = 0


_PROGRAM = TypeAdapter(Program)


@dataclass(frozen=True)
class Code:
    limits: CodeModule
    downloads: Downloads | None = None
    name: str = field(default="code", init=False)
    arguments: type = field(default=Program, init=False)
    # Nothing leaves the VM except its output, so a second try does no harm.
    repeatable: bool = field(default=True, init=False)
    _places: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(MAX_PARALLEL), init=False, repr=False
    )

    @property
    def description(self) -> str:
        packages = (
            "Other packages: first use the tool 'packages'. Node finds them "
            "in node_modules, and their commands are on the PATH. "
            if self.downloads
            else "Nothing can be installed. "
        )
        wait = " A person decides about each use before it runs." if self.needs_approval else ""
        return (
            "Write files and run a bash command in a new, empty Linux VM. Gives the exit code and "
            "the output. It has Python with pandas, pytest and ruff, Node with TypeScript, and "
            f"git. It has no network. {packages}The small text files in the working "
            " folder are stored afterwards, without .git and caches. 'stored_files' shows "
            "their names under an identifier. To go on from them, also if another agent made "
            "them, put that identifier in 'start_from' and send only what changes. Everything "
            "else is lost. A command has "
            f"{self.limits.timeout_seconds} seconds and stops at its first failure, also inside a "
            f"pipe. Add '|| true' where a failure does not matter.{wait}"
        )

    @property
    def needs_approval(self) -> bool:
        return self.limits.mode is Mode.APPROVAL

    @property
    def max_uses(self) -> int:
        return self.limits.max_uses

    @property
    def max_seconds(self) -> int:
        return self.limits.timeout_seconds + _MARGIN_SECONDS

    @property
    def policy(self) -> str:
        return self.limits.policy

    def check(self, arguments: Mapping[str, Json]) -> str | None:
        program = _PROGRAM.validate_python(arguments)
        try:
            program.command.encode()
        except UnicodeEncodeError:
            return "the command must be valid text"
        if program.packages and not self.downloads:
            return "packages are switched off"
        return _problem(program.files, MAX_FILES_BYTES)

    def slot(self, arguments: Mapping[str, Json]) -> AbstractAsyncContextManager[None]:
        return self._places

    async def run(self, arguments: Mapping[str, Json], call_id: UUID) -> ToolOutput:
        program = _PROGRAM.validate_python({**arguments, "start_from": [], "packages": ""})
        earlier = arguments.get("start_from")
        texts = dict(earlier) if isinstance(earlier, Mapping) else {}
        texts |= {file.path: file.text for file in program.files}
        files = [File(path, str(text)) for path, text in texts.items()]
        if problem := _problem(files):
            return ToolOutput(False, f"it did not run: with the stored files, {problem}")
        chosen = arguments.get("packages")
        archives: list[tuple[str, bytes]] = []
        if isinstance(chosen, Mapping) and self.downloads:
            try:
                archives = await self.downloads.archives(str(chosen.get(LIST, "")))
            except DownloadFailed as error:
                return ToolOutput(False, f"it did not run: {error}")
        request = {
            "archives": [{"name": name, "bytes": len(data)} for name, data in archives],
            "files": [{"path": file.path, "text": file.text} for file in files],
            # Otherwise '; echo' or '| tail' after a failed test would make this a success.
            "command": f"set -eo pipefail\n{program.command}",
            "seconds": self.limits.timeout_seconds,
        }
        # One line of JSON, then the archives.
        body = b"\n".join([json.dumps(request).encode(), b"".join(d for _, d in archives)])
        transport = httpx.AsyncHTTPTransport(uds=str(self.limits.socket))
        # However this ends, the connection closes, and then the runner removes the VM.
        async with httpx.AsyncClient(
            transport=transport, trust_env=False, timeout=self.max_seconds
        ) as client:
            try:
                response = await client.post("http://sandbox/run", content=body)
            except httpx.ConnectError:
                return ToolOutput(False, "it did not run: the sandbox is not available")
            except httpx.HTTPError as error:
                return ToolOutput(False, f"the sandbox was lost: {type(error).__name__}")
        if response.status_code != httpx.codes.OK:
            return ToolOutput(False, f"no result: {_reason(response)}")
        try:
            result = _Result.model_validate_json(response.content)
        except ValidationError:
            return ToolOutput(False, "the sandbox gave no valid answer")
        return self._shown(result)

    def _shown(self, result: _Result) -> ToolOutput:
        if result.exit_code is None:
            head = f"Stopped after {self.limits.timeout_seconds} seconds, before it ended."
        else:
            head = f"Exit code {result.exit_code}"
        # Each may use what the other leaves free.
        limit = self.limits.max_output_bytes
        errors = _cut(result.stderr, max(limit // 2, limit - len(result.stdout.encode())))
        output = _cut(result.stdout, max(limit // 2, limit - len(result.stderr.encode())))
        parts = [head]
        if output:
            parts.append(f"stdout:\n{output}")
        if errors:
            parts.append(f"stderr:\n{errors}")
        files = {file.path: file.text for file in result.files}
        # Agent code can forge these too.
        if len(files) > MAX_STORED_FILES or _problem(result.files, MAX_STORED_BYTES):
            files = {}
            parts.append("The files were not stored: they are too many, too large or not valid.")
        elif result.left_out:
            parts.append(f"{result.left_out} files were not stored: too large, too many or no text")
        return ToolOutput(result.exit_code == 0, "\n\n".join(parts), files)


def _problem(files: Sequence[File], max_bytes: int | None = None) -> str | None:
    paths = [PurePosixPath(file.path) for file in files]
    for file, path in zip(files, paths, strict=True):
        plain = str(path) == file.path and file.path.isprintable() and path.name
        if not plain or path.is_absolute() or ".." in path.parts:
            return "each path must be plain and inside the working folder, such as src/main.py"
    known = set(paths)
    if len(known) < len(paths):
        return "two files have the same path"
    if any(parent in known for path in paths for parent in path.parents):
        return "a path cannot be both a file and a folder"
    try:
        size = sum(len(file.text.encode()) for file in files)
    except UnicodeEncodeError:
        return "the files must be valid text"
    if max_bytes is not None and size > max_bytes:
        return f"the files can have at most {max_bytes} bytes together"
    return None


def _reason(response: httpx.Response) -> str:
    """The runner's own words. Agent code cannot write them."""
    try:
        return str(response.json()["error"])[:200]
    except (ValueError, KeyError, TypeError):
        return f"the sandbox answered {response.status_code}"


def _cut(text: str, limit: int) -> str:
    """Leaves out the middle: a test run says what failed at its end."""
    data = text.encode("utf-8", "replace")
    if len(data) <= limit:
        return data.decode()
    half = limit // 2
    start, end = data[:half].decode("utf-8", "ignore"), data[-half:].decode("utf-8", "ignore")
    return f"{start}\n[{len(data) - 2 * half} bytes left out]\n{end}"
