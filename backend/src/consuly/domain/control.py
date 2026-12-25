"""Rules that decide whether an agent's action may start. See docs/adr/0007."""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from consuly.domain.models import Budget, DomainError


class ActionRefused(DomainError):
    """The action did not start."""


class NotAllowed(ActionRefused):
    """The agent has no permission for this tool."""


class BudgetExceeded(ActionRefused):
    """The action could cost more than what is left."""


class BudgetBusy(ActionRefused):
    """It does not fit now, but may once running actions end. Try again later."""


class Scope(StrEnum):
    ALL = "all"
    OBJECTIVE = "objective"
    AGENT = "agent"
    TASK = "task"
    TOOL = "tool"


class Paused(ActionRefused):
    """Try again after someone resumes."""


class Stopped(ActionRefused):
    """Never try again."""

    def __init__(self, message: str, scope: Scope) -> None:
        super().__init__(message)
        self.scope = scope


class ControlState(StrEnum):
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class Target:
    scope: Scope
    id: str = ""
    """An identifier or a tool name. Empty only for everything."""

    def __post_init__(self) -> None:
        if (self.scope is Scope.ALL) != (self.id == ""):
            raise DomainError("name what to control, except for everything")


EVERYTHING = Target(Scope.ALL)


@dataclass(frozen=True, slots=True)
class Control:
    target: Target
    state: ControlState
    changed_by: str
    reason: str


def check_controls(controls: Iterable[Control]) -> None:
    """Raise if any of them forbids a new action. A stop outranks a pause, then the widest wins."""
    held = [c for c in controls if c.state is not ControlState.RUNNING]
    widest = list(Scope).index
    for control in sorted(
        held, key=lambda c: (c.state is not ControlState.STOPPED, widest(c.target.scope))
    ):
        what = f"{control.target.scope} {control.target.id}".strip()
        if control.state is ControlState.STOPPED:
            raise Stopped(f"{what} is stopped", control.target.scope)
        raise Paused(f"{what} is paused")


@dataclass(frozen=True, slots=True)
class Amount:
    """What an action may use at most, or did use. None means unknown."""

    tokens: int | None
    cost_usd: Decimal | None
    seconds: int | None


@dataclass(frozen=True, slots=True)
class Action:
    """One try at a model call or a tool call. A repeated try gets a new identifier."""

    id: UUID
    objective_id: UUID
    agent_id: UUID
    max_tokens: int
    max_seconds: int
    max_cost_usd: Decimal | None = None
    """None when the price is unknown. The token limit still applies."""
    attempt_id: UUID | None = None
    tool: str | None = None
    """None for a model call."""
    call_id: UUID | None = None
    """The stored and approved request that a tool action carries out."""

    def __post_init__(self) -> None:
        if self.max_tokens < 0 or self.max_seconds <= 0 or (self.max_cost_usd or 0) < 0:
            raise DomainError("an action needs a time limit, and limits cannot be negative")
        if self.tool is None and self.max_tokens == 0:
            raise DomainError("a model call needs a token limit")
        if self.tool == "":
            raise DomainError("a tool needs a name")
        if (self.tool is None) != (self.call_id is None):
            raise DomainError("a tool action needs the call that it carries out")


@dataclass(frozen=True, slots=True)
class Spent:
    """Actual use, plus the full reservation of everything unfinished or unknown."""

    tokens: int
    cost_usd: Decimal
    seconds: int
    cost_is_complete: bool
    """False if the price of any action is unknown, so the real cost is higher."""
    running_tokens: int = 0
    running_cost_usd: Decimal = Decimal(0)
    running_seconds: int = 0
    """The part reserved by actions that run now. Some of it may become free again."""


def check_budget(budget: Budget, spent: Spent, action: Action) -> None:
    busy = None
    for name, limit, used, running, wanted in (
        ("tokens", budget.max_tokens, spent.tokens, spent.running_tokens, action.max_tokens),
        (
            "money",
            budget.max_cost_usd,
            spent.cost_usd,
            spent.running_cost_usd,
            action.max_cost_usd or 0,
        ),
        ("time", budget.max_seconds, spent.seconds, spent.running_seconds, action.max_seconds),
    ):
        if used - running + wanted > limit:
            raise BudgetExceeded(f"not enough {name} left")
        if used + wanted > limit:
            busy = name
    if busy:
        raise BudgetBusy(f"running actions hold the {busy} that is left")
