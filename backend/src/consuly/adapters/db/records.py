"""Stores objectives, agents, tasks, attempts, reports and findings."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    FetchedValue,
    Numeric,
    Row,
    Table,
    Text,
    Uuid,
    insert,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncConnection

from consuly.adapters.db.ledger import metadata
from consuly.application.ports import History, Record
from consuly.domain.models import (
    Agent,
    Attempt,
    Budget,
    Finding,
    FindingStatus,
    Objective,
    Report,
    ReportKind,
    Review,
    Role,
    Task,
)


def _table(name: str, *columns: Column[Any]) -> Table:
    return Table(
        name,
        metadata,
        Column("id", Uuid, primary_key=True),
        *columns,
        Column("created_at", DateTime(timezone=True), server_default=FetchedValue()),
    )


objectives = _table(
    "objectives",
    Column("goal", Text),
    Column("success_criteria", ARRAY(Text)),
    Column("constraints", ARRAY(Text)),
    Column("max_cost_usd", Numeric),
    Column("max_tokens", BigInteger),
    Column("max_seconds", BigInteger),
)
agents = _table(
    "agents",
    Column("name", Text),
    Column("role", Text),
    Column("model", Text),
    Column("allowed_tools", ARRAY(Text)),
)
tasks = _table(
    "tasks",
    Column("objective_id", Uuid),
    Column("created_by", Uuid),
    Column("title", Text),
    Column("instructions", Text),
    Column("depends_on", ARRAY(Uuid)),
)
attempts = _table(
    "attempts",
    Column("task_id", Uuid),
    Column("agent_id", Uuid),
    Column("approach", Text),
)
reports = _table(
    "reports",
    Column("attempt_id", Uuid),
    Column("kind", Text),
    Column("summary", Text),
)
findings = _table(
    "findings",
    Column("objective_id", Uuid),
    Column("author_id", Uuid),
    Column("statement", Text),
    Column("evidence", ARRAY(Text)),
    Column("status", Text),
    Column("reviewed_by", Uuid),
)

reviews = _table(
    "reviews",
    Column("objective_id", Uuid),
    Column("reviewer_id", Uuid),
    Column("criteria_met", Boolean),
    Column("feedback", Text),
)


class PostgresRecords:
    """Works inside the caller's transaction and never commits."""

    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def add(self, record: Record) -> None:
        table, values = _to_row(record)
        await self._connection.execute(insert(table).values(id=record.id, **values))

    async def objective(self, id: UUID) -> Objective | None:
        row = await self._get(objectives, id)
        return row and _objective(row)

    async def objectives(self) -> Sequence[Objective]:
        query = select(objectives).order_by(objectives.c.created_at.desc())
        return [_objective(row) for row in await self._connection.execute(query)]

    async def agent(self, id: UUID) -> Agent | None:
        row = await self._get(agents, id)
        return row and _agent(row)

    async def agents(self) -> Sequence[Agent]:
        query = select(agents).order_by(agents.c.created_at)
        return [_agent(row) for row in await self._connection.execute(query)]

    async def task(self, id: UUID) -> Task | None:
        row = await self._get(tasks, id)
        return row and _task(row)

    async def attempt(self, id: UUID) -> Attempt | None:
        row = await self._get(attempts, id)
        return row and _attempt(row)

    async def reports(self, attempt_id: UUID) -> Sequence[Report]:
        rows = await self._connection.execute(
            select(reports)
            .where(reports.c.attempt_id == attempt_id)
            .order_by(reports.c.created_at, reports.c.id)
        )
        return [_report(row) for row in rows]

    async def finding(self, id: UUID, *, lock: bool = False) -> Finding | None:
        row = await self._get(findings, id, lock=lock)
        return row and _finding(row)

    async def save_review(self, finding: Finding) -> None:
        await self._connection.execute(
            update(findings)
            .where(findings.c.id == finding.id)
            .values(status=finding.status.value, reviewed_by=finding.reviewed_by)
        )

    async def history(self, objective_id: UUID) -> History:
        async def rows(table: Table, *joins: Table) -> Sequence[Row[Any]]:
            query = select(table)
            for left, right in zip((table, *joins), joins, strict=False):
                query = query.join(right, left.c[f"{right.name[:-1]}_id"] == right.c.id)
            owner = (table, *joins)[-1]
            query = query.where(owner.c.objective_id == objective_id)
            result = await self._connection.execute(query.order_by(table.c.created_at, table.c.id))
            return result.all()

        return History(
            tasks=[_task(row) for row in await rows(tasks)],
            attempts=[_attempt(row) for row in await rows(attempts, tasks)],
            reports=[_report(row) for row in await rows(reports, attempts, tasks)],
            findings=[_finding(row) for row in await rows(findings)],
            reviews=[
                Review(r.id, r.objective_id, r.reviewer_id, r.criteria_met, r.feedback)
                for r in await rows(reviews)
            ],
        )

    async def _get(self, table: Table, id: UUID, *, lock: bool = False) -> Row[Any] | None:
        query = select(table).where(table.c.id == id)
        return (await self._connection.execute(query.with_for_update() if lock else query)).first()


def _objective(row: Row[Any]) -> Objective:
    return Objective(
        id=row.id,
        goal=row.goal,
        success_criteria=tuple(row.success_criteria),
        budget=Budget(row.max_cost_usd, row.max_tokens, row.max_seconds),
        constraints=tuple(row.constraints),
    )


def _agent(row: Row[Any]) -> Agent:
    return Agent(
        id=row.id,
        name=row.name,
        role=Role(row.role),
        model=row.model,
        allowed_tools=frozenset(row.allowed_tools),
    )


def _task(row: Row[Any]) -> Task:
    return Task(
        id=row.id,
        objective_id=row.objective_id,
        created_by=row.created_by,
        title=row.title,
        instructions=row.instructions,
        depends_on=frozenset(row.depends_on),
    )


def _attempt(row: Row[Any]) -> Attempt:
    return Attempt(row.id, row.task_id, row.agent_id, row.approach)


def _report(row: Row[Any]) -> Report:
    return Report(row.id, row.attempt_id, ReportKind(row.kind), row.summary)


def _finding(row: Row[Any]) -> Finding:
    return Finding(
        id=row.id,
        objective_id=row.objective_id,
        author_id=row.author_id,
        statement=row.statement,
        evidence=tuple(row.evidence),
        status=FindingStatus(row.status),
        reviewed_by=row.reviewed_by,
    )


def _to_row(
    record: Record,
) -> tuple[Table, dict[str, Any]]:
    match record:
        case Objective():
            return objectives, {
                "goal": record.goal,
                "success_criteria": list(record.success_criteria),
                "constraints": list(record.constraints),
                "max_cost_usd": record.budget.max_cost_usd,
                "max_tokens": record.budget.max_tokens,
                "max_seconds": record.budget.max_seconds,
            }
        case Agent():
            return agents, {
                "name": record.name,
                "role": record.role.value,
                "model": record.model,
                "allowed_tools": sorted(record.allowed_tools),
            }
        case Task():
            return tasks, {
                "objective_id": record.objective_id,
                "created_by": record.created_by,
                "title": record.title,
                "instructions": record.instructions,
                "depends_on": sorted(record.depends_on),
            }
        case Attempt():
            return attempts, {
                "task_id": record.task_id,
                "agent_id": record.agent_id,
                "approach": record.approach,
            }
        case Report():
            return reports, {
                "attempt_id": record.attempt_id,
                "kind": record.kind.value,
                "summary": record.summary,
            }
        case Review():
            return reviews, {
                "objective_id": record.objective_id,
                "reviewer_id": record.reviewer_id,
                "criteria_met": record.criteria_met,
                "feedback": record.feedback,
            }
        case Finding():
            return findings, {
                "objective_id": record.objective_id,
                "author_id": record.author_id,
                "statement": record.statement,
                "evidence": list(record.evidence),
                "status": record.status.value,
                "reviewed_by": record.reviewed_by,
            }
