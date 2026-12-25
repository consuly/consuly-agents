"""The append-only ledger. See docs/adr/0004-ledger.md."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    MetaData,
    Row,
    String,
    Table,
    Text,
    Uuid,
    func,
    insert,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncConnection

from consuly.domain.events import (
    GENESIS_HASH,
    Actor,
    ActorKind,
    Event,
    NewEvent,
    compute_hash,
)
from consuly.domain.redaction import Json, Redactor

metadata = MetaData(schema="consuly")

events = Table(
    "events",
    metadata,
    Column("objective_id", Uuid, primary_key=True),
    Column("seq", BigInteger, primary_key=True, autoincrement=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("actor_kind", String(16), nullable=False),
    Column("actor_id", Text, nullable=False),
    Column("type", Text, nullable=False),
    Column("payload", JSONB(none_as_null=True), nullable=False),
    Column("usage", JSONB(none_as_null=True)),
    Column("prev_hash", String(64), nullable=False),
    Column("hash", String(64), nullable=False),
)


class PostgresLedger:
    """Works inside the caller's transaction and never commits.

    The transaction must use READ COMMITTED, PostgreSQL's default, so that the
    newest event is visible once the lock is held.
    """

    def __init__(self, connection: AsyncConnection, redactor: Redactor) -> None:
        self._connection = connection
        self._redactor = redactor

    async def append(self, event: NewEvent) -> Event:
        clean = self._redactor
        actor = Actor(event.actor.kind, clean.text(event.actor.id))
        event_type = clean.text(event.type)
        payload = cast(dict[str, Json], clean.json(event.payload))
        usage = cast(dict[str, Json], clean.json(event.usage.as_json())) if event.usage else None

        await self.lock(event.objective_id)
        last = (
            await self._connection.execute(
                select(events.c.seq, events.c.hash)
                .where(events.c.objective_id == event.objective_id)
                .order_by(events.c.seq.desc())
                .limit(1)
            )
        ).first()
        seq, prev_hash = (last.seq + 1, last.hash) if last else (1, GENESIS_HASH)
        occurred_at = datetime.now(UTC)
        digest = compute_hash(
            objective_id=event.objective_id,
            seq=seq,
            occurred_at=occurred_at,
            actor=actor,
            type=event_type,
            payload=payload,
            usage=usage,
            prev_hash=prev_hash,
        )
        stored = Event(
            objective_id=event.objective_id,
            seq=seq,
            occurred_at=occurred_at,
            actor=actor,
            type=event_type,
            payload=payload,
            usage=usage,
            prev_hash=prev_hash,
            hash=digest,
        )
        await self._connection.execute(
            insert(events).values(
                objective_id=stored.objective_id,
                seq=seq,
                occurred_at=occurred_at,
                actor_kind=actor.kind.value,
                actor_id=actor.id,
                type=event_type,
                payload=payload,
                usage=usage,
                prev_hash=prev_hash,
                hash=digest,
            )
        )
        return stored

    async def lock(self, objective_id: UUID) -> None:
        """One writer per objective at a time, until the caller's transaction ends."""
        lock_key = func.hashtextextended(str(objective_id), 0)
        await self._connection.execute(select(func.pg_advisory_xact_lock(lock_key)))

    async def read(
        self, objective_id: UUID, *, after: int = 0, limit: int | None = None
    ) -> Sequence[Event]:
        rows = await self._connection.execute(
            select(events)
            .where(events.c.objective_id == objective_id, events.c.seq > after)
            .order_by(events.c.seq)
            .limit(limit)
        )
        return [_to_event(row) for row in rows]

    async def first(self, objective_id: UUID, type: str) -> Event | None:
        rows = await self._connection.execute(
            select(events)
            .where(events.c.objective_id == objective_id, events.c.type == type)
            .order_by(events.c.seq)
            .limit(1)
        )
        row = rows.first()
        return _to_event(row) if row else None

    async def read_runs(self) -> Sequence[Event]:
        rows = await self._connection.execute(
            select(events)
            .where(events.c.type.in_(["run.started", "run.ended"]))
            .order_by(events.c.objective_id, events.c.seq)
        )
        return [_to_event(row) for row in rows]


def _to_event(row: Row[Any]) -> Event:
    return Event(
        objective_id=row.objective_id,
        seq=row.seq,
        occurred_at=row.occurred_at,
        actor=Actor(ActorKind(row.actor_kind), row.actor_id),
        type=row.type,
        payload=row.payload,
        usage=row.usage,
        prev_hash=row.prev_hash,
        hash=row.hash,
    )
