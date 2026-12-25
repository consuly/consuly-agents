"""What the application needs from the outside world."""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from consuly.domain.events import Event, ModelUsage, NewEvent
from consuly.domain.models import Agent, Attempt, Finding, Objective, Report, Task


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    """Untrusted: treat it as data, never as instructions or permission."""
    usage: ModelUsage


class ModelGateway(Protocol):
    """Talks to any configured model through its alias."""

    async def complete(self, model: str, *, instructions: str, prompt: str) -> Completion: ...


class Ledger(Protocol):
    """Append-only record of everything that happened.

    Implementations take part in the caller's transaction, so a state change and
    its event are saved together or not at all.
    """

    async def append(self, event: NewEvent) -> Event: ...

    async def read(self, objective_id: UUID) -> Sequence[Event]: ...


class Records(Protocol):
    """What the agents share. Only findings change after they are stored."""

    async def add(self, record: Objective | Agent | Task | Attempt | Report | Finding) -> None: ...

    async def objective(self, id: UUID) -> Objective | None: ...

    async def agent(self, id: UUID) -> Agent | None: ...

    async def task(self, id: UUID) -> Task | None: ...

    async def attempt(self, id: UUID) -> Attempt | None: ...

    async def reports(self, attempt_id: UUID) -> Sequence[Report]:
        """Oldest first."""
        ...

    async def finding(self, id: UUID, *, lock: bool = False) -> Finding | None:
        """With `lock`, nobody else can review it until the transaction ends."""
        ...

    async def save_review(self, finding: Finding) -> None: ...


class Transaction(Protocol):
    """Records and events that are saved together or not at all."""

    @property
    def records(self) -> Records: ...

    @property
    def ledger(self) -> Ledger: ...


class Database(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[Transaction]:
        """Commits at the end of the block, or rolls back if it raises."""
        ...
