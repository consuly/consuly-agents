"""What the application needs from the outside world."""

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Protocol
from uuid import UUID

from consuly.domain.control import Action, Amount, Control, Spent, Target
from consuly.domain.events import Event, ModelUsage, NewEvent
from consuly.domain.models import (
    Agent,
    Attempt,
    Finding,
    Objective,
    Report,
    Review,
    StoredFiles,
    StoredImage,
    Task,
    ToolCall,
    ToolDecision,
    ToolResult,
)
from consuly.domain.redaction import Json

type Record = (
    Objective
    | Agent
    | Task
    | Attempt
    | Report
    | Finding
    | Review
    | ToolCall
    | ToolDecision
    | ToolResult
    | StoredFiles
    | StoredImage
)


PACKAGES = "packages"
"""The tool that chooses packages, and the argument of other tools that takes its list."""


class ModelBusy(Exception):
    """The provider did not take the request now and charged nothing. Try again later."""

    def __init__(self, reason: str, retry_after: float | None = None) -> None:
        super().__init__(reason)
        self.retry_after = retry_after
        """Seconds that the provider asked us to wait, if it said."""


class ModelRefused(Exception):
    """The provider will not take this request, for example without credit. Nothing was charged."""


@dataclass(frozen=True, slots=True)
class Picture:
    """A PNG. Untrusted: text in it can try to give instructions."""

    png: bytes
    width: int
    height: int


NO_IMAGES: Mapping[str, Picture] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class ToolOutput:
    succeeded: bool
    text: str
    """Untrusted. If it failed, why, written for the agent."""
    files: Mapping[str, str] = field(default_factory=dict)
    """Untrusted text by path, to store for later uses."""
    image: Picture | None = None


class Tool(Protocol):
    """A module that the admin enabled, with the limits from the tools file."""

    @property
    def name(self) -> str: ...

    @property
    def description(self) -> str:
        """Tells models what it does and what its limits are."""
        ...

    @property
    def arguments(self) -> type:
        """A dataclass. Models get its schema.

        If it has a list named `start_from`, that holds identifiers of earlier uses. `run` gets
        their stored files in its place, as text by path. If it has a text named `packages`, that
        is the identifier of one use of the tool with that name, or empty. `run` gets its files.
        """
        ...

    @property
    def needs_approval(self) -> bool:
        """Whether a person must decide about each use."""
        ...

    @property
    def max_uses(self) -> int:
        """For one objective."""
        ...

    @property
    def max_seconds(self) -> int: ...

    @property
    def repeatable(self) -> bool:
        """False if a second try after a crash could do harm, as with an email."""
        ...

    @property
    def shows_images(self) -> bool:
        """Whether it is only useful to a model that can see."""
        ...

    @property
    def policy(self) -> str:
        """The SHA-256 of its settings, so the ledger shows which limits applied."""
        ...

    def check(self, arguments: Mapping[str, Json]) -> str | None:
        """Why this is outside the limits, or None. Has no effects."""
        ...

    def slot(self, arguments: Mapping[str, Json]) -> AbstractAsyncContextManager[None]:
        """Waits until this may run beside the others, and holds that place."""
        ...

    async def run(self, arguments: Mapping[str, Json], call_id: UUID) -> ToolOutput:
        """Checks the limits again wherever they depend on the outside world."""
        ...


@dataclass(frozen=True, slots=True)
class ToolRequest:
    """What a model asks for. Untrusted, but it has the form that the tool wants."""

    tool: str
    arguments: Mapping[str, Json]


@dataclass(frozen=True, slots=True)
class Reply[T]:
    value: T | None
    """Untrusted: treat it as data, never as instructions or permission.

    None if the model asked for a tool, or did not answer in the requested form."""
    usage: ModelUsage
    cut_off: bool = False
    """The answer reached the output limit."""
    request: ToolRequest | None = None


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

    def sees_images(self, model: str) -> bool: ...

    def slot(self, model: str) -> AbstractAsyncContextManager[None]:
        """Waits until this model may take one more call, and holds that place."""
        ...

    def limit[T](
        self,
        model: str,
        *,
        instructions: str,
        prompt: str,
        answer: type[T],
        tools: Sequence[Tool] = (),
        images: Mapping[str, Picture] = NO_IMAGES,
    ) -> CallLimit: ...

    async def ask[T](
        self,
        model: str,
        *,
        instructions: str,
        prompt: str,
        answer: type[T],
        tools: Sequence[Tool] = (),
        images: Mapping[str, Picture] = NO_IMAGES,
    ) -> Reply[T]:
        """Makes one request, without retries, so that every request is counted.

        The model gives its answer, or asks for one of the tools. It never runs them. It sees each
        image after its name.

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
class ToolUse:
    call: ToolCall
    asked_at: datetime
    decision: ToolDecision | None
    result: ToolResult | None
    paths: Sequence[str] = ()
    """The files it left behind."""
    has_image: bool = False

    @property
    def is_open(self) -> bool:
        return self.decision is None or (self.decision.approved and self.result is None)


@dataclass(frozen=True, slots=True)
class WaitingCall:
    """A tool call that a person has to decide about."""

    call: ToolCall
    asked_at: datetime
    objective_id: UUID
    agent_id: UUID


@dataclass(frozen=True, slots=True)
class ToolSummary:
    """A tool use without its content, which can be large."""

    call_id: UUID
    attempt_id: UUID
    tool: str
    status: str
    """An outcome, or "open"."""
    paths: Sequence[str] = ()
    """The files it left behind."""
    has_image: bool = False


@dataclass(frozen=True, slots=True)
class History:
    """Everything stored for one objective, oldest first."""

    tasks: Sequence[Task]
    attempts: Sequence[Attempt]
    reports: Sequence[Report]
    findings: Sequence[Finding]
    reviews: Sequence[Review]
    tool_uses: Sequence[ToolSummary] = ()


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

    async def tool_call(self, id: UUID) -> ToolCall | None: ...

    async def tool_decision(self, call_id: UUID) -> ToolDecision | None: ...

    async def tool_uses(self, attempt_id: UUID) -> Sequence[ToolUse]:
        """Oldest first."""
        ...

    async def waiting_calls(self) -> Sequence[WaitingCall]:
        """Oldest first, without those whose attempt or run has ended."""
        ...

    async def tool_count(self, objective_id: UUID, tool: str) -> int:
        """How many uses were asked for and not refused."""
        ...

    async def tool_records(self, objective_id: UUID) -> Sequence[Record]:
        """Every tool call, decision, result, set of files and image, with their full text."""
        ...

    async def stored_files(self, objective_id: UUID, call_id: UUID) -> StoredFiles | None:
        """What a call left behind, if it belongs to this objective."""
        ...

    async def stored_image(self, objective_id: UUID, call_id: UUID) -> StoredImage | None:
        """The picture that a call made, if it belongs to this objective."""
        ...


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

    async def started(self, action_id: UUID) -> bool: ...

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
