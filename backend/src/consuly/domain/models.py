"""The vocabulary of a collaboration. See docs/architecture.md."""

from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum
from uuid import UUID


class DomainError(Exception):
    """A rule of the collaboration was broken."""


class Unknown(DomainError):
    """No such record."""


class Role(StrEnum):
    PLANNER = "planner"
    WORKER = "worker"
    REVIEWER = "reviewer"


class FindingStatus(StrEnum):
    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    REFUTED = "refuted"


class ReportKind(StrEnum):
    PROGRESS = "progress"
    RESULT = "result"
    FAILURE = "failure"

    @property
    def is_final(self) -> bool:
        return self is not ReportKind.PROGRESS


@dataclass(frozen=True, slots=True)
class Budget:
    """Hard limits for one objective."""

    max_cost_usd: Decimal
    max_tokens: int
    max_seconds: int

    def __post_init__(self) -> None:
        if self.max_cost_usd < 0 or self.max_tokens <= 0 or self.max_seconds <= 0:
            raise DomainError("budget limits must be positive (cost may be zero)")


@dataclass(frozen=True, slots=True)
class Objective:
    id: UUID
    goal: str
    success_criteria: tuple[str, ...]
    budget: Budget
    constraints: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.success_criteria:
            raise DomainError("an objective needs at least one success criterion")


@dataclass(frozen=True, slots=True)
class Agent:
    id: UUID
    name: str
    role: Role
    model: str
    """Alias from the models file, never a provider-specific name."""
    allowed_tools: frozenset[str] = frozenset()
    """Tools are denied unless listed here."""

    def may_use(self, tool: str) -> bool:
        return tool in self.allowed_tools

    def require(self, role: Role) -> None:
        if self.role is not role:
            raise DomainError(f"only a {role} may do this, not a {self.role}")


@dataclass(frozen=True, slots=True)
class Task:
    id: UUID
    objective_id: UUID
    created_by: UUID
    title: str
    instructions: str
    depends_on: frozenset[UUID] = frozenset()

    def __post_init__(self) -> None:
        if self.id in self.depends_on:
            raise DomainError("a task cannot depend on itself")


@dataclass(frozen=True, slots=True)
class Attempt:
    """One agent's try at a task. Several may exist, using different approaches."""

    id: UUID
    task_id: UUID
    agent_id: UUID
    approach: str


@dataclass(frozen=True, slots=True)
class Report:
    id: UUID
    attempt_id: UUID
    kind: ReportKind
    summary: str


class ToolOutcome(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REFUSED = "refused"
    UNKNOWN = "unknown"
    """It started, but nobody knows whether it took effect. It is not repeated."""


@dataclass(frozen=True, slots=True)
class ToolCall:
    """What an agent asked a tool to do. Exactly this is approved, and exactly this runs."""

    id: UUID
    attempt_id: UUID
    tool: str
    arguments: str
    """JSON, with secrets removed."""


@dataclass(frozen=True, slots=True)
class ToolDecision:
    """Whether a tool call may run. There is only one for each call."""

    id: UUID
    call_id: UUID
    approved: bool
    decided_by: str
    reason: str


@dataclass(frozen=True, slots=True)
class ToolResult:
    """What a tool returned. The text often comes from strangers, so it is untrusted."""

    id: UUID
    call_id: UUID
    outcome: ToolOutcome
    text: str


@dataclass(frozen=True, slots=True)
class StoredFiles:
    """The text files that one tool call left behind. Later calls can start from them."""

    id: UUID
    call_id: UUID
    paths: tuple[str, ...]
    files: str
    """JSON: the text of each path, with secrets removed."""


@dataclass(frozen=True, slots=True)
class StoredImage:
    """The picture that one tool call made. Untrusted, like the text of a result."""

    id: UUID
    call_id: UUID
    width: int
    height: int
    png: str
    """In base64. Secrets that can be seen in it are not removed."""


@dataclass(frozen=True, slots=True)
class Review:
    """A reviewer's comparison of the results with the success criteria."""

    id: UUID
    objective_id: UUID
    reviewer_id: UUID
    criteria_met: bool
    feedback: str


@dataclass(frozen=True, slots=True)
class Finding:
    """A shared lesson. It is untrusted input and never grants permissions."""

    id: UUID
    objective_id: UUID
    author_id: UUID
    statement: str
    evidence: tuple[str, ...]
    status: FindingStatus = field(default=FindingStatus.PROPOSED)
    reviewed_by: UUID | None = None

    def review(self, reviewer: Agent, *, confirmed: bool) -> "Finding":
        if self.status is not FindingStatus.PROPOSED:
            raise DomainError("this finding was already reviewed")
        if reviewer.id == self.author_id:
            raise DomainError("an agent cannot review its own finding")
        if confirmed and not self.evidence:
            raise DomainError("a finding without evidence cannot be confirmed")
        status = FindingStatus.CONFIRMED if confirmed else FindingStatus.REFUTED
        return replace(self, status=status, reviewed_by=reviewer.id)
