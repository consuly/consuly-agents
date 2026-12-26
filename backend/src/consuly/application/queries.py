"""What people can look up while agents work, and afterwards."""

import base64
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from consuly.application.ports import Database, History, Record, ToolUse, WaitingCall
from consuly.domain.control import EVERYTHING, Control, ControlState, Scope, Spent, Target
from consuly.domain.events import SYSTEM_CHAIN, Event, verify_chain
from consuly.domain.models import Agent, DomainError, Objective, Unknown
from consuly.domain.records import fingerprint


class Status(StrEnum):
    NOT_STARTED = "not_started"
    RUNNING = "running"
    PAUSED = "paused"
    CRITERIA_MET = "criteria_met"
    CRITERIA_NOT_MET = "criteria_not_met"
    BUDGET_SPENT = "budget_spent"
    NO_PROGRESS = "no_progress"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ObjectiveSummary:
    objective: Objective
    status: Status


@dataclass(frozen=True, slots=True)
class ObjectiveDetails:
    objective: Objective
    status: Status
    spent: Spent
    history: History


@dataclass(frozen=True, slots=True)
class Verification:
    valid: bool
    events: int
    head: str | None
    """Keep it outside this database. Passing it back later also detects removed events."""
    problems: Sequence[str]


class Queries:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def agents(self) -> Sequence[Agent]:
        async with self._database.transaction() as tx:
            return await tx.records.agents()

    async def controls(self) -> Sequence[Control]:
        """Everything paused or stopped now."""
        async with self._database.transaction() as tx:
            return await tx.controls.held()

    async def objectives(self) -> Sequence[ObjectiveSummary]:
        async with self._database.transaction() as tx:
            objectives = await tx.records.objectives()
            runs = await tx.ledger.read_runs()
            held = await tx.controls.held()
        return [
            ObjectiveSummary(o, _status(o.id, [e for e in runs if e.objective_id == o.id], held))
            for o in objectives
        ]

    async def objective(self, id: UUID) -> ObjectiveDetails:
        async with self._database.transaction() as tx:
            objective = await tx.records.objective(id)
            if objective is None:
                raise Unknown("unknown objective")
            events = await tx.ledger.read(id)
            return ObjectiveDetails(
                objective,
                _status(id, events, await tx.controls.held()),
                await tx.budget.spent(id),
                await tx.records.history(id),
            )

    async def tool_uses(self, attempt_id: UUID) -> Sequence[ToolUse]:
        """What one attempt asked its tools to do, who approved it and what came back."""
        async with self._database.transaction() as tx:
            if await tx.records.attempt(attempt_id) is None:
                raise Unknown("unknown attempt")
            return await tx.records.tool_uses(attempt_id)

    async def stored_files(self, objective_id: UUID, call_id: UUID) -> Mapping[str, str]:
        """The text of each file that a tool use left behind, by path."""
        async with self._database.transaction() as tx:
            stored = await tx.records.stored_files(objective_id, call_id)
        if stored is None:
            raise Unknown("no files are stored for this use")
        files: dict[str, str] = json.loads(stored.files)
        return files

    async def image(self, objective_id: UUID, call_id: UUID) -> bytes:
        """The picture that a tool use made, as a PNG."""
        async with self._database.transaction() as tx:
            stored = await tx.records.stored_image(objective_id, call_id)
        if stored is None:
            raise Unknown("no image is stored for this use")
        return base64.b64decode(stored.png)

    async def waiting_calls(self) -> Sequence[WaitingCall]:
        async with self._database.transaction() as tx:
            return await tx.records.waiting_calls()

    async def events(self, chain: UUID, *, after: int, limit: int) -> Sequence[Event]:
        async with self._database.transaction() as tx:
            if chain != SYSTEM_CHAIN and await tx.records.objective(chain) is None:
                raise Unknown("unknown objective")
            return await tx.ledger.read(chain, after=after, limit=limit)

    async def verify(self, chain: UUID, expected_head: str | None = None) -> Verification:
        """Check the chain, then every record against the fingerprint in its newest event."""
        records: list[Record]
        async with self._database.transaction() as tx:
            # Without this, a change saved between two reads would look like tampering.
            await tx.ledger.lock(chain)
            events = await tx.ledger.read(chain)
            if chain == SYSTEM_CHAIN:
                records = list(await tx.records.agents())
            else:
                objective = await tx.records.objective(chain)
                if objective is None and not events:
                    raise Unknown("unknown objective")
                h = await tx.records.history(chain)
                records = [*h.tasks, *h.attempts, *h.reports, *h.findings, *h.reviews]
                records += await tx.records.tool_records(chain)
                records += [objective] if objective else []
        problems = []
        try:
            verify_chain(events, expected_head=expected_head)
        except DomainError as error:
            problems.append(str(error))
        problems += _compare(events, records)
        head = events[-1].hash if events else None
        return Verification(not problems, len(events), head, problems)


def _compare(events: Iterable[Event], records: Iterable[Record]) -> list[str]:
    recorded = {str(e.payload["id"]): e.payload["sha256"] for e in events if "sha256" in e.payload}
    stored = {str(r.id): (type(r).__name__.lower(), fingerprint(r)) for r in records}
    problems = [f"record {id} is missing" for id in recorded if id not in stored]
    for id, (kind, sha256) in stored.items():
        if id not in recorded:
            problems.append(f"{kind} {id} has no event")
        elif recorded[id] != sha256:
            problems.append(f"{kind} {id} was changed")
    return problems


def _status(id: UUID, events: Iterable[Event], held: Iterable[Control]) -> Status:
    status = Status.NOT_STARTED
    for event in events:
        if event.type == "run.started":
            status = Status.RUNNING
        elif event.type == "run.ended":
            return Status(str(event.payload["outcome"]))
    covering = (EVERYTHING, Target(Scope.OBJECTIVE, str(id)))
    states = {c.state for c in held if c.target in covering}
    if ControlState.STOPPED in states:
        return Status.STOPPED
    if status is Status.RUNNING and ControlState.PAUSED in states:
        return Status.PAUSED
    return status
