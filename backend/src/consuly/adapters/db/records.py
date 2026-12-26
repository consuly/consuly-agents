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
    Integer,
    Numeric,
    Row,
    Table,
    Text,
    Uuid,
    case,
    exists,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncConnection

from consuly.adapters.db.ledger import events, metadata
from consuly.application.ports import History, Record, ToolSummary, ToolUse, WaitingCall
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
    StoredFiles,
    StoredImage,
    Task,
    ToolCall,
    ToolDecision,
    ToolOutcome,
    ToolResult,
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
tool_calls = _table(
    "tool_calls",
    Column("attempt_id", Uuid),
    Column("tool", Text),
    Column("arguments", Text),
)
tool_decisions = _table(
    "tool_decisions",
    Column("tool_call_id", Uuid),
    Column("approved", Boolean),
    Column("decided_by", Text),
    Column("reason", Text),
)
tool_results = _table(
    "tool_results",
    Column("tool_call_id", Uuid),
    Column("outcome", Text),
    Column("text", Text),
)
stored_files = _table(
    "stored_files",
    Column("tool_call_id", Uuid),
    Column("paths", ARRAY(Text)),
    Column("files", Text),
)
stored_images = _table(
    "stored_images",
    Column("tool_call_id", Uuid),
    Column("width", Integer),
    Column("height", Integer),
    Column("png", Text),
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
            return await self._rows(objective_id, table, *joins)

        return History(
            tasks=[_task(row) for row in await rows(tasks)],
            attempts=[_attempt(row) for row in await rows(attempts, tasks)],
            reports=[_report(row) for row in await rows(reports, attempts, tasks)],
            findings=[_finding(row) for row in await rows(findings)],
            reviews=[
                Review(r.id, r.objective_id, r.reviewer_id, r.criteria_met, r.feedback)
                for r in await rows(reviews)
            ],
            tool_uses=await self._tool_summaries(objective_id),
        )

    async def tool_call(self, id: UUID) -> ToolCall | None:
        row = await self._get(tool_calls, id)
        return row and _tool_call(row)

    async def tool_decision(self, call_id: UUID) -> ToolDecision | None:
        query = select(tool_decisions).where(tool_decisions.c.tool_call_id == call_id)
        row = (await self._connection.execute(query)).first()
        return _tool_decision(row) if row else None

    async def tool_uses(self, attempt_id: UUID) -> Sequence[ToolUse]:
        calls = (
            await self._connection.execute(
                select(tool_calls)
                .where(tool_calls.c.attempt_id == attempt_id)
                .order_by(tool_calls.c.created_at, tool_calls.c.id)
            )
        ).all()
        ids = [row.id for row in calls]

        async def by_call(table: Table, *columns: Column[Any]) -> dict[UUID, Row[Any]]:
            query = select(*(columns or [table])).where(table.c.tool_call_id.in_(ids))
            return {row.tool_call_id: row for row in await self._connection.execute(query)}

        decisions, results = await by_call(tool_decisions), await by_call(tool_results)
        files = await by_call(stored_files, stored_files.c.tool_call_id, stored_files.c.paths)
        images = await by_call(stored_images, stored_images.c.tool_call_id)
        return [
            ToolUse(
                _tool_call(row),
                row.created_at,
                _tool_decision(decisions[row.id]) if row.id in decisions else None,
                _tool_result(results[row.id]) if row.id in results else None,
                files[row.id].paths if row.id in files else (),
                row.id in images,
            )
            for row in calls
        ]

    async def waiting_calls(self) -> Sequence[WaitingCall]:
        decided = exists().where(tool_decisions.c.tool_call_id == tool_calls.c.id)
        attempt_ended = exists().where(
            reports.c.attempt_id == tool_calls.c.attempt_id,
            reports.c.kind != ReportKind.PROGRESS.value,
        )
        run_ended = exists().where(
            events.c.objective_id == tasks.c.objective_id, events.c.type == "run.ended"
        )
        rows = await self._connection.execute(
            select(tool_calls, tasks.c.objective_id, attempts.c.agent_id)
            .join(attempts, tool_calls.c.attempt_id == attempts.c.id)
            .join(tasks, attempts.c.task_id == tasks.c.id)
            .where(~decided, ~attempt_ended, ~run_ended)
            .order_by(tool_calls.c.created_at, tool_calls.c.id)
        )
        return [
            WaitingCall(_tool_call(row), row.created_at, row.objective_id, row.agent_id)
            for row in rows
        ]

    async def tool_count(self, objective_id: UUID, tool: str) -> int:
        query = (
            select(func.count())
            .select_from(tool_calls)
            .join(attempts, tool_calls.c.attempt_id == attempts.c.id)
            .join(tasks, attempts.c.task_id == tasks.c.id)
            .outerjoin(tool_decisions, tool_decisions.c.tool_call_id == tool_calls.c.id)
            .where(
                tasks.c.objective_id == objective_id,
                tool_calls.c.tool == tool,
                tool_decisions.c.approved.is_not(False),
            )
        )
        return await self._connection.scalar(query) or 0

    async def tool_records(self, objective_id: UUID) -> Sequence[Record]:
        path = (tool_calls, attempts, tasks)
        return [
            *map(_tool_call, await self._rows(objective_id, *path)),
            *map(_tool_decision, await self._rows(objective_id, tool_decisions, *path)),
            *map(_tool_result, await self._rows(objective_id, tool_results, *path)),
            *map(_stored_files, await self._rows(objective_id, stored_files, *path)),
            *map(_stored_image, await self._rows(objective_id, stored_images, *path)),
        ]

    async def stored_files(self, objective_id: UUID, call_id: UUID) -> StoredFiles | None:
        row = await self._left_by(stored_files, objective_id, call_id)
        return _stored_files(row) if row else None

    async def stored_image(self, objective_id: UUID, call_id: UUID) -> StoredImage | None:
        row = await self._left_by(stored_images, objective_id, call_id)
        return _stored_image(row) if row else None

    async def _left_by(self, table: Table, objective_id: UUID, call_id: UUID) -> Row[Any] | None:
        query = (
            select(table)
            .join(tool_calls, table.c.tool_call_id == tool_calls.c.id)
            .join(attempts, tool_calls.c.attempt_id == attempts.c.id)
            .join(tasks, attempts.c.task_id == tasks.c.id)
            .where(tool_calls.c.id == call_id, tasks.c.objective_id == objective_id)
        )
        return (await self._connection.execute(query)).first()

    async def _tool_summaries(self, objective_id: UUID) -> Sequence[ToolSummary]:
        status = case(
            (tool_decisions.c.approved.is_(False), ToolOutcome.REFUSED.value),
            else_=func.coalesce(tool_results.c.outcome, "open"),
        )
        rows = await self._connection.execute(
            select(
                tool_calls.c.id,
                tool_calls.c.attempt_id,
                tool_calls.c.tool,
                status,
                func.coalesce(stored_files.c.paths, []),
                stored_images.c.id.is_not(None),
            )
            .join(attempts, tool_calls.c.attempt_id == attempts.c.id)
            .join(tasks, attempts.c.task_id == tasks.c.id)
            .outerjoin(tool_decisions, tool_decisions.c.tool_call_id == tool_calls.c.id)
            .outerjoin(tool_results, tool_results.c.tool_call_id == tool_calls.c.id)
            .outerjoin(stored_files, stored_files.c.tool_call_id == tool_calls.c.id)
            .outerjoin(stored_images, stored_images.c.tool_call_id == tool_calls.c.id)
            .where(tasks.c.objective_id == objective_id)
            .order_by(tool_calls.c.created_at, tool_calls.c.id)
        )
        return [ToolSummary(*row) for row in rows]

    async def _rows(self, objective_id: UUID, table: Table, *joins: Table) -> Sequence[Row[Any]]:
        """Rows of one objective, oldest first. The joins lead to the table that names it."""
        query = select(table)
        for left, right in zip((table, *joins), joins, strict=False):
            query = query.join(right, left.c[f"{right.name[:-1]}_id"] == right.c.id)
        owner = (table, *joins)[-1]
        query = query.where(owner.c.objective_id == objective_id)
        result = await self._connection.execute(query.order_by(table.c.created_at, table.c.id))
        return result.all()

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


def _tool_call(row: Row[Any]) -> ToolCall:
    return ToolCall(row.id, row.attempt_id, row.tool, row.arguments)


def _tool_decision(row: Row[Any]) -> ToolDecision:
    return ToolDecision(row.id, row.tool_call_id, row.approved, row.decided_by, row.reason)


def _tool_result(row: Row[Any]) -> ToolResult:
    return ToolResult(row.id, row.tool_call_id, ToolOutcome(row.outcome), row.text)


def _stored_files(row: Row[Any]) -> StoredFiles:
    return StoredFiles(row.id, row.tool_call_id, tuple(row.paths), row.files)


def _stored_image(row: Row[Any]) -> StoredImage:
    return StoredImage(row.id, row.tool_call_id, row.width, row.height, row.png)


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
        case ToolCall():
            return tool_calls, {
                "attempt_id": record.attempt_id,
                "tool": record.tool,
                "arguments": record.arguments,
            }
        case ToolDecision():
            return tool_decisions, {
                "tool_call_id": record.call_id,
                "approved": record.approved,
                "decided_by": record.decided_by,
                "reason": record.reason,
            }
        case ToolResult():
            return tool_results, {
                "tool_call_id": record.call_id,
                "outcome": record.outcome.value,
                "text": record.text,
            }
        case StoredFiles():
            return stored_files, {
                "tool_call_id": record.call_id,
                "paths": list(record.paths),
                "files": record.files,
            }
        case StoredImage():
            return stored_images, {
                "tool_call_id": record.call_id,
                "width": record.width,
                "height": record.height,
                "png": record.png,
            }
