"""The `code` module: runs agent code in a VM of its own, without a network. See docs/adr/0011.

This process never runs that code. It hands it to the runner in deploy/sandbox, over a socket.
"""

from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from functools import cached_property
from typing import Annotated
from uuid import UUID

from pydantic import Field, TypeAdapter

from consuly.adapters.tools.config import CodeModule, Mode
from consuly.adapters.tools.packages import LIST, DownloadFailed, Downloads
from consuly.adapters.tools.sandbox import File, Result, Sandbox, cut, problem_with
from consuly.application.ports import ToolOutput
from consuly.domain.redaction import Json

MAX_FILES_BYTES = 500_000
"""For the files that an agent sends with one use."""
MAX_STORED_FILES = 200
MAX_STORED_BYTES = 1_000_000
"""For the files that one use leaves behind. The sandbox keeps to the same limits."""
_MARGIN_SECONDS = 120
"""For the packages, for the VM to start, about eight seconds, and to be removed."""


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


_PROGRAM = TypeAdapter(Program)


@dataclass(frozen=True)
class Code:
    limits: CodeModule
    downloads: Downloads | None = None
    name: str = field(default="code", init=False)
    arguments: type = field(default=Program, init=False)
    # Nothing leaves the VM except its output, so a second try does no harm.
    repeatable: bool = field(default=True, init=False)
    shows_images: bool = field(default=False, init=False)

    @cached_property
    def sandbox(self) -> Sandbox:
        return Sandbox(self.limits.socket)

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
        return problem_with(program.files, MAX_FILES_BYTES)

    def slot(self, arguments: Mapping[str, Json]) -> AbstractAsyncContextManager[None]:
        return self.sandbox.places

    async def run(self, arguments: Mapping[str, Json], call_id: UUID) -> ToolOutput:
        program = _PROGRAM.validate_python({**arguments, "start_from": [], "packages": ""})
        earlier = arguments.get("start_from")
        texts = dict(earlier) if isinstance(earlier, Mapping) else {}
        texts |= {file.path: file.text for file in program.files}
        files = [File(path, str(text)) for path, text in texts.items()]
        if problem := problem_with(files):
            return ToolOutput(False, f"it did not run: with the stored files, {problem}")
        chosen = arguments.get("packages")
        archives: list[tuple[str, bytes]] = []
        if isinstance(chosen, Mapping) and self.downloads:
            try:
                archives = await self.downloads.archives(str(chosen.get(LIST, "")))
            except DownloadFailed as error:
                return ToolOutput(False, f"it did not run: {error}")
        # Otherwise '; echo' or '| tail' after a failed test would make this a success.
        command = f"set -eo pipefail\n{program.command}"
        result = await self.sandbox.run(
            command, files, self.limits.timeout_seconds, archives, timeout=self.max_seconds
        )
        if isinstance(result, str):
            return ToolOutput(False, result)
        return self._shown(result)

    def _shown(self, result: Result) -> ToolOutput:
        if result.exit_code is None:
            head = f"Stopped after {self.limits.timeout_seconds} seconds, before it ended."
        else:
            head = f"Exit code {result.exit_code}"
        # Each may use what the other leaves free.
        limit = self.limits.max_output_bytes
        errors = cut(result.stderr, max(limit // 2, limit - len(result.stdout.encode())))
        output = cut(result.stdout, max(limit // 2, limit - len(result.stderr.encode())))
        parts = [head]
        if output:
            parts.append(f"stdout:\n{output}")
        if errors:
            parts.append(f"stderr:\n{errors}")
        files = {file.path: file.text for file in result.files}
        # Agent code can forge these too.
        if len(files) > MAX_STORED_FILES or problem_with(result.files, MAX_STORED_BYTES):
            files = {}
            parts.append("The files were not stored: they are too many, too large or not valid.")
        elif result.left_out:
            parts.append(f"{result.left_out} files were not stored: too large, too many or no text")
        return ToolOutput(result.exit_code == 0, "\n\n".join(parts), files)
