"""Stores pauses, stops and budget reservations."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    FetchedValue,
    Numeric,
    Row,
    String,
    Table,
    Text,
    Uuid,
    and_,
    cast,
    exists,
    func,
    insert,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncConnection

from consuly.adapters.db.ledger import metadata
from consuly.adapters.db.records import objectives
from consuly.domain.control import Action, Amount, Control, ControlState, Scope, Spent, Target

controls = Table(
    "controls",
    metadata,
    Column("scope", Text, primary_key=True),
    Column("target", Text, primary_key=True),
    Column("state", Text),
    Column("changed_by", Text),
    Column("reason", Text),
    Column("changed_at", DateTime(timezone=True)),
)
reservations = Table(
    "budget_reservations",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("objective_id", Uuid),
    Column("agent_id", Uuid),
    Column("attempt_id", Uuid),
    Column("reserved_tokens", BigInteger),
    Column("reserved_cost_usd", Numeric),
    Column("reserved_seconds", BigInteger),
    Column("used_tokens", BigInteger),
    Column("used_cost_usd", Numeric),
    Column("used_seconds", BigInteger),
    Column("created_at", DateTime(timezone=True), server_default=FetchedValue()),
    Column("settled_at", DateTime(timezone=True)),
)

# An action has a time limit. If it is not settled this long after it, its process died,
# and waiting for it would never end.
_GRACE_SECONDS = 30


# An advisory lock, because it queues fairly. Row locks let new actions overtake a
# waiting pause, which then takes effect only once the rush is over.
_LOCK_KEY = func.hashtextextended("consuly.controls", 0)


class PostgresControls:
    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def lock_for_action(self) -> None:
        await self._connection.execute(select(func.pg_advisory_xact_lock_shared(_LOCK_KEY)))

    async def lock_for_change(self) -> None:
        await self._connection.execute(select(func.pg_advisory_xact_lock(_LOCK_KEY)))

    async def read(self, targets: Sequence[Target]) -> Sequence[Control]:
        wanted = [(t.scope.value, t.id) for t in targets]
        rows = await self._connection.execute(
            select(controls).where(tuple_(controls.c.scope, controls.c.target).in_(wanted))
        )
        return [_control(row) for row in rows]

    async def held(self) -> Sequence[Control]:
        rows = await self._connection.execute(
            select(controls)
            .where(controls.c.state != ControlState.RUNNING.value)
            .order_by(controls.c.changed_at)
        )
        return [_control(row) for row in rows]

    async def save(self, control: Control) -> None:
        changes = {
            "state": control.state.value,
            "changed_by": control.changed_by,
            "reason": control.reason,
            "changed_at": func.clock_timestamp(),
        }
        await self._connection.execute(
            upsert(controls)
            .values(scope=control.target.scope.value, target=control.target.id, **changes)
            .on_conflict_do_update(index_elements=["scope", "target"], set_=changes)
        )

    async def objectives_not_stopped(self) -> Sequence[UUID]:
        stopped = exists().where(
            controls.c.scope == Scope.OBJECTIVE.value,
            controls.c.target == cast(objectives.c.id, String),
            controls.c.state == ControlState.STOPPED.value,
        )
        # A fixed order, so two transactions cannot wait for each other's chains.
        rows = await self._connection.scalars(
            select(objectives.c.id).where(~stopped).order_by(objectives.c.id)
        )
        return rows.all()


def _control(row: Row[Any]) -> Control:
    target = Target(Scope(row.scope), row.target)
    return Control(target, ControlState(row.state), row.changed_by, row.reason)


class PostgresBudget:
    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def spent(self, objective_id: UUID) -> Spent:
        lock_key = func.hashtextextended(f"budget:{objective_id}", 0)
        await self._connection.execute(select(func.pg_advisory_xact_lock(lock_key)))
        r = reservations.c
        ends_by = r.created_at + func.make_interval(
            0, 0, 0, 0, 0, 0, r.reserved_seconds + _GRACE_SECONDS
        )
        running = and_(r.settled_at.is_(None), ends_by > func.clock_timestamp())
        row = (
            await self._connection.execute(
                select(
                    func.coalesce(func.sum(func.coalesce(r.used_tokens, r.reserved_tokens)), 0),
                    func.coalesce(func.sum(func.coalesce(r.used_cost_usd, r.reserved_cost_usd)), 0),
                    func.coalesce(func.sum(func.coalesce(r.used_seconds, r.reserved_seconds)), 0),
                    func.coalesce(
                        func.bool_and(
                            func.coalesce(r.used_cost_usd, r.reserved_cost_usd).is_not(None)
                        ),
                        True,
                    ),
                    func.coalesce(func.sum(r.reserved_tokens).filter(running), 0),
                    func.coalesce(func.sum(r.reserved_cost_usd).filter(running), 0),
                    func.coalesce(func.sum(r.reserved_seconds).filter(running), 0),
                ).where(r.objective_id == objective_id)
            )
        ).one()
        return Spent(int(row[0]), row[1], int(row[2]), row[3], int(row[4]), row[5], int(row[6]))

    async def reserve(self, action: Action) -> None:
        await self._connection.execute(
            insert(reservations).values(
                id=action.id,
                objective_id=action.objective_id,
                agent_id=action.agent_id,
                attempt_id=action.attempt_id,
                reserved_tokens=action.max_tokens,
                reserved_cost_usd=action.max_cost_usd,
                reserved_seconds=action.max_seconds,
            )
        )

    async def started(self, action_id: UUID) -> bool:
        query = select(exists().where(reservations.c.id == action_id))
        return bool(await self._connection.scalar(query))

    async def settle(self, action_id: UUID, used: Amount) -> bool:
        result = await self._connection.execute(
            update(reservations)
            .where(reservations.c.id == action_id, reservations.c.settled_at.is_(None))
            .values(
                used_tokens=used.tokens,
                used_cost_usd=used.cost_usd,
                used_seconds=used.seconds,
                settled_at=func.clock_timestamp(),
            )
        )
        return result.rowcount == 1
