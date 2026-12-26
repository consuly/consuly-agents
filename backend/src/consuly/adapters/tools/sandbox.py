"""Talks to the runner in deploy/sandbox, which starts a VM for each use. See docs/adr/0011."""

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Annotated

import httpx
from pydantic import BaseModel, Field, ValidationError

MAX_PARALLEL = 2
"""The runner refuses more."""


@dataclass(frozen=True, slots=True)
class File:
    path: Annotated[str, Field(max_length=200, description="Such as src/main.py")]
    text: str


class Result(BaseModel):
    """What a VM answered. Agent code can forge all of it."""

    exit_code: int | None
    stdout: str
    stderr: str
    # An older sandbox does not send these.
    files: list[File] = []
    left_out: int = 0


@dataclass(frozen=True)
class Sandbox:
    socket: Path
    places: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(MAX_PARALLEL), init=False, repr=False
    )
    """Shared by every tool that needs a VM."""

    async def run(
        self,
        command: str,
        files: Sequence[File],
        seconds: int,
        archives: Sequence[tuple[str, bytes]] = (),
        *,
        timeout: int,  # noqa: ASYNC109
    ) -> Result | str:
        """The result, or why there is none."""
        request = {
            "archives": [{"name": name, "bytes": len(data)} for name, data in archives],
            "files": [{"path": file.path, "text": file.text} for file in files],
            "command": command,
            "seconds": seconds,
        }
        # One line of JSON, then the archives.
        body = b"\n".join([json.dumps(request).encode(), b"".join(d for _, d in archives)])
        transport = httpx.AsyncHTTPTransport(uds=str(self.socket))
        # However this ends, the connection closes, and then the runner removes the VM.
        async with httpx.AsyncClient(
            transport=transport, trust_env=False, timeout=timeout
        ) as client:
            try:
                response = await client.post("http://sandbox/run", content=body)
            except httpx.ConnectError:
                return "it did not run: the sandbox is not available"
            except httpx.HTTPError as error:
                return f"the sandbox was lost: {type(error).__name__}"
        if response.status_code != httpx.codes.OK:
            return f"no result: {_reason(response)}"
        try:
            return Result.model_validate_json(response.content)
        except ValidationError:
            return "the sandbox gave no valid answer"


def problem_with(files: Sequence[File], max_bytes: int | None = None) -> str | None:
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


def cut(text: str, limit: int) -> str:
    """Leaves out the middle: a test run says what failed at its end."""
    data = text.encode("utf-8", "replace")
    if len(data) <= limit:
        return data.decode()
    half = limit // 2
    start, end = data[:half].decode("utf-8", "ignore"), data[-half:].decode("utf-8", "ignore")
    return f"{start}\n[{len(data) - 2 * half} bytes left out]\n{end}"


def _reason(response: httpx.Response) -> str:
    """The runner's own words. Agent code cannot write them."""
    try:
        return str(response.json()["error"])[:200]
    except (ValueError, KeyError, TypeError):
        return f"the sandbox answered {response.status_code}"
