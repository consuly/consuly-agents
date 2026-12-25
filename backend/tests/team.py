"""A stored objective with one agent for each role, for tests that need PostgreSQL."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from consuly.adapters.db.database import PostgresDatabase
from consuly.application.collaboration import Collaboration
from consuly.domain.events import Actor, ActorKind, Event, verify_chain
from consuly.domain.models import Agent, Attempt, Budget, Finding, Objective, Role, Task
from consuly.domain.redaction import Redactor

SECRET = "super-secret-provider-key"
PERSON = Actor(ActorKind.HUMAN, "ana")


@dataclass
class Team:
    """One objective with an agent for each role, all stored."""

    engine: AsyncEngine
    database: PostgresDatabase
    work: Collaboration
    planner: Agent = field(default_factory=lambda: agent(Role.PLANNER))
    worker: Agent = field(default_factory=lambda: agent(Role.WORKER))
    reviewer: Agent = field(default_factory=lambda: agent(Role.REVIEWER))
    objective: Objective = field(default_factory=lambda: objective())

    def task(self, depends_on: frozenset[UUID] = frozenset()) -> Task:
        id = uuid4()
        return Task(id, self.objective.id, self.planner.id, "Match", "Match by email", depends_on)

    def finding(self, author: Agent) -> Finding:
        return Finding(uuid4(), self.objective.id, author.id, "Emails differ", ("row 7",))

    async def started(self) -> Attempt:
        task = self.task()
        await self.work.create_task(task)
        attempt = Attempt(uuid4(), task.id, self.worker.id, "exact match")
        await self.work.start_attempt(attempt)
        return attempt

    async def events(self, chain: UUID | None = None) -> list[Event]:
        async with self.database.transaction() as tx:
            events = list(await tx.ledger.read(chain or self.objective.id))
        verify_chain(events)
        return events


def agent(role: Role) -> Agent:
    return Agent(uuid4(), role.value, role, "local", frozenset({"b", "a"}))


def objective() -> Objective:
    budget = Budget(Decimal("1.50"), 10_000, 600)
    return Objective(uuid4(), "Reconcile é 漢", ("No duplicates",), budget, ("Read only",))


def run(urls: tuple[str, str], test: Callable[[Team], Awaitable[None]]) -> None:
    async def main() -> None:
        engine = create_async_engine(urls[1], pool_size=10)
        try:
            redactor = Redactor([SECRET])
            database = PostgresDatabase(engine, redactor)
            team = Team(engine, database, Collaboration(database, redactor))
            for member in (team.planner, team.worker, team.reviewer):
                await team.work.register_agent(PERSON, member)
            await team.work.define_objective(PERSON, team.objective)
            await test(team)
        finally:
            await engine.dispose()

    asyncio.run(main())
