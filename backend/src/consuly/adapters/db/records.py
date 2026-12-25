"""Stores objectives, agents, tasks, attempts, reports and findings."""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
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
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from consuly.adapters.db.ledger import PostgresLedger, metadata
from consuly.domain.models import (
    Agent,
    Attempt,
    Budget,
    Finding,
    FindingStatus,
    Objective,
    Report,
    ReportKind,
    Role,
    Task,
)
from consuly.domain.redaction import Redactor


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


class PostgresRecords:
    """Works inside the caller's transaction and never commits."""

    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def add(self, record: Objective | Agent | Task | Attempt | Report | Finding) -> None:
        table, values = _to_row(record)
        await self._connection.execute(insert(table).values(id=record.id, **values))

    async def objective(self, id: UUID) -> Objective | None:
        row = await self._get(objectives, id)
        return row and Objective(
            id=row.id,
            goal=row.goal,
            success_criteria=tuple(row.success_criteria),
            budget=Budget(row.max_cost_usd, row.max_tokens, row.max_seconds),
            constraints=tuple(row.constraints),
        )

    async def agent(self, id: UUID) -> Agent | None:
        row = await self._get(agents, id)
        return row and Agent(
            id=row.id,
            name=row.name,
            role=Role(row.role),
            model=row.model,
            allowed_tools=frozenset(row.allowed_tools),
        )

    async def task(self, id: UUID) -> Task | None:
        row = await self._get(tasks, id)
        return row and Task(
            id=row.id,
            objective_id=row.objective_id,
            created_by=row.created_by,
            title=row.title,
            instructions=row.instructions,
            depends_on=frozenset(row.depends_on),
        )

    async def attempt(self, id: UUID) -> Attempt | None:
        row = await self._get(attempts, id)
        return row and Attempt(row.id, row.task_id, row.agent_id, row.approach)

    async def reports(self, attempt_id: UUID) -> Sequence[Report]:
        rows = await self._connection.execute(
            select(reports)
            .where(reports.c.attempt_id == attempt_id)
            .order_by(reports.c.created_at, reports.c.id)
        )
        return [Report(r.id, r.attempt_id, ReportKind(r.kind), r.summary) for r in rows]

    async def finding(self, id: UUID, *, lock: bool = False) -> Finding | None:
        row = await self._get(findings, id, lock=lock)
        return row and Finding(
            id=row.id,
            objective_id=row.objective_id,
            author_id=row.author_id,
            statement=row.statement,
            evidence=tuple(row.evidence),
            status=FindingStatus(row.status),
            reviewed_by=row.reviewed_by,
        )

    async def save_review(self, finding: Finding) -> None:
        await self._connection.execute(
            update(findings)
            .where(findings.c.id == finding.id)
            .values(status=finding.status.value, reviewed_by=finding.reviewed_by)
        )

    async def _get(self, table: Table, id: UUID, *, lock: bool = False) -> Row[Any] | None:
        query = select(table).where(table.c.id == id)
        return (await self._connection.execute(query.with_for_update() if lock else query)).first()


def _to_row(
    record: Objective | Agent | Task | Attempt | Report | Finding,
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
        case Finding():
            return findings, {
                "objective_id": record.objective_id,
                "author_id": record.author_id,
                "statement": record.statement,
                "evidence": list(record.evidence),
                "status": record.status.value,
                "reviewed_by": record.reviewed_by,
            }


@dataclass(frozen=True, slots=True)
class PostgresTransaction:
    records: PostgresRecords
    ledger: PostgresLedger


class PostgresDatabase:
    def __init__(self, engine: AsyncEngine, redactor: Redactor) -> None:
        self._engine = engine
        self._redactor = redactor

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[PostgresTransaction]:
        async with self._engine.begin() as connection:
            yield PostgresTransaction(
                PostgresRecords(connection), PostgresLedger(connection, self._redactor)
            )
