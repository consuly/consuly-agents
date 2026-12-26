"""What the application needs from the outside world."""

from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from consuly.domain.control import Action, Amount, Control, Spent, Target
from consuly.domain.events import Event, ModelUsage, NewEvent
from consuly.domain.models import Agent, Attempt, Finding, Objective, Report, Review, Task

type Record = Objective | Agent | Task | Attempt | Report | Finding | Review


class ModelBusy(Exception):
    """The provider did not take the request now and charged nothing. Try again later."""

    def __init__(self, reason: str, retry_after: float | None = None) -> None:
        super().__init__(reason)
        self.retry_after = retry_after
        """Seconds that the provider asked us to wait, if it said."""


class ModelRefused(Exception):
    """The provider will not take this request, for example without credit. Nothing was charged."""


@dataclass(frozen=True, slots=True)
class Reply[T]:
    value: T | None
    """Untrusted: treat it as data, never as instructions or permission.

    None if the model did not answer in the requested form."""
    usage: ModelUsage
    cut_off: bool = False
    """The answer reached the output limit."""


@dataclass(frozen=True, slots=True)
class CallLimit:
    """The most that a call can use."""

    tokens: int
    cost_usd: Decimal | None
    seconds: int


class ModelGateway(Protocol):
    """Talks to any configured model through its alias. `answer` is a dataclass."""

    @property
    def aliases(self) -> Sequence[str]: ...

    def slot(self, model: str) -> AbstractAsyncContextManager[None]:
        """Waits until this model may take one more call, and holds that place."""
        ...

    def limit[T](
        self, model: str, *, instructions: str, prompt: str, answer: type[T]
    ) -> CallLimit: ...

    async def ask[T](
        self, model: str, *, instructions: str, prompt: str, answer: type[T]
    ) -> Reply[T]:
        """Makes one request, without retries, so that every request is counted.

        Raises ModelBusy or ModelRefused, with a reason that holds no content, only if
        nothing was charged. After any other error, assume that it was.
        """
        ...


class Ledger(Protocol):
    """Append-only record of everything that happened.

    Implementations take part in the caller's transaction, so a state change and
    its event are saved together or not at all.
    """

    async def append(self, event: NewEvent) -> Event: ...

    async def lock(self, objective_id: UUID) -> None:
        """Nobody else can append to this chain until the transaction ends."""
        ...

    async def read(
        self, objective_id: UUID, *, after: int = 0, limit: int | None = None
    ) -> Sequence[Event]: ...

    async def first(self, objective_id: UUID, type: str) -> Event | None: ...

    async def read_runs(self) -> Sequence[Event]:
        """When runs started and ended, for all objectives."""
        ...


@dataclass(frozen=True, slots=True)
class History:
    """Everything stored for one objective, oldest first."""

    tasks: Sequence[Task]
    attempts: Sequence[Attempt]
    reports: Sequence[Report]
    findings: Sequence[Finding]
    reviews: Sequence[Review]


class Records(Protocol):
    """What the agents share. Only findings change after they are stored."""

    async def add(self, record: Record) -> None: ...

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

    async def agents(self) -> Sequence[Agent]: ...

    async def objectives(self) -> Sequence[Objective]:
        """Newest first."""
        ...

    async def history(self, objective_id: UUID) -> History: ...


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

    async def held(self) -> Sequence[Control]:
        """Everything paused or stopped."""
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


@asynccontextmanager
async def joined(database: Database, tx: Transaction | None) -> AsyncIterator[Transaction]:
    """Take part in the caller's transaction, or open a new one."""
    if tx is not None:
        yield tx
    else:
        async with database.transaction() as new:
            yield new
