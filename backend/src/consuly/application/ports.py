"""What the application needs from the outside world."""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from consuly.domain.control import Action, Amount, Control, Spent, Target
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


class ControlStore(Protocol):
    async def lock_for_action(self) -> None:
        """Shared: many actions can start together, but no control can change meanwhile."""
        ...

    async def lock_for_change(self) -> None:
        """Exclusive: waits for actions that are starting, and holds back new ones."""
        ...

    async def read(self, targets: Sequence[Target]) -> Sequence[Control]:
        """Targets that were never controlled are left out."""
        ...

    async def save(self, control: Control) -> None: ...

    async def objectives_not_stopped(self) -> Sequence[UUID]: ...


class BudgetStore(Protocol):
    async def spent(self, objective_id: UUID) -> Spent:
        """Also makes other reservations for this objective wait until the transaction ends."""
        ...

    async def reserve(self, action: Action) -> None: ...

    async def settle(self, action_id: UUID, used: Amount) -> bool:
        """False if the action never started or was settled already."""
        ...


class Transaction(Protocol):
    """Records and events that are saved together or not at all."""

    @property
    def records(self) -> Records: ...

    @property
    def ledger(self) -> Ledger: ...

    @property
    def controls(self) -> ControlStore: ...

    @property
    def budget(self) -> BudgetStore: ...


class Database(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[Transaction]:
        """Commits at the end of the block, or rolls back if it raises."""
        ...
