"""A tool for tests, which records every use."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from uuid import UUID

from consuly.application.ports import ToolOutput
from consuly.domain.redaction import Json


@dataclass(frozen=True)
class Note:
    text: str


async def echo(text: str) -> ToolOutput:
    return ToolOutput(True, f"noted {text}")


@dataclass
class FakeTool:
    name: str = "note"
    act: Callable[[str], Awaitable[ToolOutput]] = echo
    max_uses: int = 200
    max_seconds: int = 5
    repeatable: bool = True
    needs_approval: bool = False
    shows_images: bool = False
    description: str = "Take a note."
    policy: str = "0" * 64
    arguments: type = Note
    forbidden: str = "forbidden"
    ran: list[str] = field(default_factory=list)
    places: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(1000))

    def check(self, arguments: Mapping[str, Json]) -> str | None:
        return "this is not on the list" if self.forbidden in str(arguments["text"]) else None

    def slot(self, arguments: Mapping[str, Json]) -> AbstractAsyncContextManager[None]:
        return self.places

    async def run(self, arguments: Mapping[str, Json], call_id: UUID) -> ToolOutput:
        text = str(arguments["text"])
        self.ran.append(text)
        return await self.act(text)
