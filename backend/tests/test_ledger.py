import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from consuly.adapters.db.ledger import PostgresLedger
from consuly.domain.events import Actor, ActorKind, ModelUsage, NewEvent, verify_chain
from consuly.domain.models import DomainError
from consuly.domain.redaction import REDACTED, Json, Redactor

pytestmark = pytest.mark.db
SECRET = "super-secret-provider-key"


def new_event(objective_id: UUID, **payload: Json) -> NewEvent:
    return NewEvent(objective_id, Actor(ActorKind.AGENT, "planner-1"), "task.created", payload)


@asynccontextmanager
async def app_engine(urls: tuple[str, str]) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(urls[1], pool_size=10)
    try:
        yield engine
    finally:
        await engine.dispose()


def run(urls: tuple[str, str], test: Callable[[AsyncEngine], Awaitable[None]]) -> None:
    async def main() -> None:
        async with app_engine(urls) as engine:
            await test(engine)

    asyncio.run(main())


async def append(engine: AsyncEngine, event: NewEvent) -> None:
    async with engine.begin() as connection:
        await PostgresLedger(connection, Redactor([SECRET])).append(event)


def test_events_survive_a_round_trip(database_urls: tuple[str, str]) -> None:
    async def scenario(engine: AsyncEngine) -> None:
        objective = uuid4()
        usage = ModelUsage("deepseek", "deepseek-chat", 10, None, Decimal("0.000012"))
        event = new_event(objective, title="é 漢 🎯", big=2**60, nested={"b": [1, None, True]})
        await append(engine, event)
        await append(
            engine, NewEvent(objective, event.actor, "report.added", {"text": "a\x00b"}, usage)
        )
        async with engine.connect() as connection:
            events = await PostgresLedger(connection, Redactor([])).read(objective)
        verify_chain(events)
        assert [e.seq for e in events] == [1, 2]
        assert events[1].usage == usage.as_json()

    run(database_urls, scenario)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE consuly.events SET type = 'x'",
        "DELETE FROM consuly.events",
        "TRUNCATE consuly.events",
    ],
)
def test_app_role_cannot_rewrite_history(database_urls: tuple[str, str], statement: str) -> None:
    async def scenario(engine: AsyncEngine) -> None:
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with engine.begin() as connection:
                await connection.execute(text(statement))

    run(database_urls, scenario)


def test_tampering_by_the_owner_is_detected(database_urls: tuple[str, str]) -> None:
    async def scenario(engine: AsyncEngine) -> None:
        objective = uuid4()
        for n in range(3):
            await append(engine, new_event(objective, n=n))
        owner = create_engine(database_urls[0])
        with owner.begin() as connection:
            connection.execute(
                text(
                    "UPDATE consuly.events SET payload = '{\"n\": 42}' "
                    "WHERE objective_id = :id AND seq = 2"
                ),
                {"id": objective},
            )
        owner.dispose()
        async with engine.connect() as connection:
            events = await PostgresLedger(connection, Redactor([])).read(objective)
        with pytest.raises(DomainError, match="broken at event 2"):
            verify_chain(events)

    run(database_urls, scenario)


def test_concurrent_appends_keep_one_valid_chain(database_urls: tuple[str, str]) -> None:
    async def scenario(engine: AsyncEngine) -> None:
        objective = uuid4()
        await asyncio.gather(*(append(engine, new_event(objective, n=n)) for n in range(40)))
        async with engine.connect() as connection:
            events = await PostgresLedger(connection, Redactor([])).read(objective)
        verify_chain(events)
        assert len(events) == 40
        assert {cast(int, e.payload["n"]) for e in events} == set(range(40))

    run(database_urls, scenario)


def test_rolled_back_work_leaves_no_event(database_urls: tuple[str, str]) -> None:
    async def scenario(engine: AsyncEngine) -> None:
        objective = uuid4()
        async with engine.connect() as connection:
            await PostgresLedger(connection, Redactor([])).append(new_event(objective))
            await connection.rollback()
            assert not await PostgresLedger(connection, Redactor([])).read(objective)

    run(database_urls, scenario)


def test_secrets_never_reach_the_database(database_urls: tuple[str, str]) -> None:
    async def scenario(engine: AsyncEngine) -> None:
        objective = uuid4()
        await append(engine, new_event(objective, output=f"key is {SECRET}"))
        async with engine.connect() as connection:
            row = await connection.scalar(
                text("SELECT events::text FROM consuly.events WHERE objective_id = :id"),
                {"id": objective},
            )
        assert SECRET not in str(row)
        assert REDACTED in str(row)

    run(database_urls, scenario)


def test_floats_are_refused(database_urls: tuple[str, str]) -> None:
    async def scenario(engine: AsyncEngine) -> None:
        with pytest.raises(DomainError, match="floats"):
            await append(engine, new_event(uuid4(), score=cast(Json, 0.1)))

    run(database_urls, scenario)
