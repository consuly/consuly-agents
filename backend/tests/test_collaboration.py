import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from consuly.adapters.db.records import PostgresDatabase
from consuly.application.collaboration import Collaboration
from consuly.domain.events import SYSTEM_CHAIN, Actor, ActorKind, Event, verify_chain
from consuly.domain.models import (
    Agent,
    Attempt,
    Budget,
    DomainError,
    Finding,
    FindingStatus,
    Objective,
    Report,
    ReportKind,
    Role,
    Task,
)
from consuly.domain.records import fingerprint
from consuly.domain.redaction import REDACTED, Redactor

pytestmark = pytest.mark.db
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


def test_each_record_matches_the_fingerprint_in_its_event(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        first = team.task()
        second = team.task(frozenset({first.id}))
        await team.work.create_task(first)
        await team.work.create_task(second)
        attempt = Attempt(uuid4(), second.id, team.worker.id, "exact match")
        await team.work.start_attempt(attempt)
        progress = Report(uuid4(), attempt.id, ReportKind.PROGRESS, "half")
        result = Report(uuid4(), attempt.id, ReportKind.RESULT, "done")
        await team.work.add_report(team.worker.id, progress)
        await team.work.add_report(team.worker.id, result)
        finding = team.finding(team.worker)
        await team.work.propose_finding(finding)
        await team.work.review_finding(team.reviewer.id, finding.id, confirmed=True)

        async with team.database.transaction() as tx:
            records = tx.records
            stored_finding = await records.finding(finding.id)
            stored = [
                await records.objective(team.objective.id),
                await records.task(first.id),
                await records.task(second.id),
                await records.attempt(attempt.id),
                *await records.reports(attempt.id),
                finding,
                stored_finding,
            ]
            stored_agent = await records.agent(team.worker.id)
        assert stored[:-2] == [team.objective, first, second, attempt, progress, result]
        assert stored_finding is not None
        assert stored_finding.status is FindingStatus.CONFIRMED

        events = await team.events()
        assert [e.type for e in events] == [
            "objective.defined",
            "task.created",
            "task.created",
            "attempt.started",
            "report.added",
            "report.added",
            "finding.proposed",
            "finding.confirmed",
        ]
        assert [e.payload["sha256"] for e in events] == [fingerprint(r) for r in stored if r]
        assert [e.actor.id for e in events] == [
            "ana",
            *[str(team.planner.id)] * 2,
            *[str(team.worker.id)] * 4,
            str(team.reviewer.id),
        ]
        registered = [e.payload["sha256"] for e in await team.events(SYSTEM_CHAIN)]
        assert stored_agent is not None
        assert fingerprint(stored_agent) in registered

    run(database_urls, scenario)


def test_a_refused_or_failed_change_leaves_no_trace(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        attempt = await team.started()
        other = replace(objective(), id=uuid4())
        await team.work.define_objective(PERSON, other)
        foreign = replace(team.task(), objective_id=other.id)
        await team.work.create_task(foreign)
        own_finding = team.finding(team.reviewer)
        await team.work.propose_finding(own_finding)
        before = await team.events()

        work = team.work
        machine = Actor(ActorKind.AGENT, "x")
        by_worker = replace(team.task(), created_by=team.worker.id)
        by_planner = replace(attempt, id=uuid4(), agent_id=team.planner.id)
        report = Report(uuid4(), attempt.id, ReportKind.RESULT, "done")
        reviewed = replace(
            team.finding(team.worker),
            status=FindingStatus.CONFIRMED,
            reviewed_by=team.reviewer.id,
        )
        refused: list[tuple[str, Awaitable[object]]] = [
            ("only a person", work.define_objective(machine, objective())),
            ("reserved", work.define_objective(PERSON, replace(objective(), id=SYSTEM_CHAIN))),
            ("only a planner", work.create_task(by_worker)),
            ("another objective", work.create_task(team.task(frozenset({foreign.id})))),
            ("unknown task", work.create_task(team.task(frozenset({uuid4()})))),
            ("only a worker", work.start_attempt(by_planner)),
            ("its own attempt", work.add_report(team.reviewer.id, report)),
            ("reviewed already", work.propose_finding(reviewed)),
            (
                "only a reviewer",
                work.review_finding(team.worker.id, own_finding.id, confirmed=True),
            ),
            ("its own", work.review_finding(team.reviewer.id, own_finding.id, confirmed=True)),
        ]
        for message, change in refused:
            with pytest.raises(DomainError, match=message):
                await change
        # A repeated identifier is refused by the database itself.
        with pytest.raises(IntegrityError):
            await work.start_attempt(attempt)
        assert await team.events() == before

        # A failure after the record was written takes the record with it.
        unsaved = team.task()

        async def fail_late() -> None:
            async with team.database.transaction() as tx:
                await tx.records.add(unsaved)
                raise RuntimeError

        with pytest.raises(RuntimeError):
            await fail_late()
        async with team.database.transaction() as tx:
            assert await tx.records.task(unsaved.id) is None

    run(database_urls, scenario)


def test_an_attempt_ends_once_even_under_a_race(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        attempt = await team.started()
        ends = [Report(uuid4(), attempt.id, ReportKind.RESULT, str(n)) for n in range(8)]
        results = await asyncio.gather(
            *(team.work.add_report(team.worker.id, end) for end in ends), return_exceptions=True
        )
        assert results.count(None) == 1
        assert all(isinstance(r, DomainError | IntegrityError) for r in results if r)
        async with team.database.transaction() as tx:
            assert len(await tx.records.reports(attempt.id)) == 1
        assert [e.type for e in await team.events()].count("report.added") == 1
        late = Report(uuid4(), attempt.id, ReportKind.PROGRESS, "late")
        with pytest.raises(DomainError, match="already ended"):
            await team.work.add_report(team.worker.id, late)

    run(database_urls, scenario)


def test_a_finding_is_reviewed_once_even_under_a_race(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        finding = team.finding(team.worker)
        await team.work.propose_finding(finding)
        results = await asyncio.gather(
            *(
                team.work.review_finding(team.reviewer.id, finding.id, confirmed=n % 2 == 0)
                for n in range(8)
            ),
            return_exceptions=True,
        )
        assert sum(isinstance(r, Finding) for r in results) == 1
        assert sum(isinstance(r, DomainError) for r in results) == 7

    run(database_urls, scenario)


def test_text_is_redacted_and_stays_out_of_the_ledger(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        attempt = await team.started()
        summary = f"jane@example.com used {SECRET}"
        report = Report(uuid4(), attempt.id, ReportKind.RESULT, summary)
        await team.work.add_report(team.worker.id, report)
        finding = replace(team.finding(team.worker), evidence=(f"saw {SECRET}",))
        await team.work.propose_finding(finding)
        async with team.database.transaction() as tx:
            [stored] = await tx.records.reports(attempt.id)
            stored_finding = await tx.records.finding(finding.id)
        assert stored.summary == f"jane@example.com used {REDACTED}"
        assert stored_finding is not None
        assert stored_finding.evidence == (f"saw {REDACTED}",)
        ledger = str(await team.events())
        assert "jane@example.com" not in ledger
        assert SECRET not in ledger

    run(database_urls, scenario)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE consuly.objectives SET max_tokens = 1",
        "UPDATE consuly.agents SET allowed_tools = '{everything}'",
        "UPDATE consuly.tasks SET title = 'x'",
        "UPDATE consuly.attempts SET approach = 'x'",
        "UPDATE consuly.reports SET summary = 'x'",
        "UPDATE consuly.findings SET statement = 'x'",
        "UPDATE consuly.budget_reservations SET reserved_tokens = 0",
        "DELETE FROM consuly.reports",
        "DELETE FROM consuly.controls",
        "DELETE FROM consuly.budget_reservations",
    ],
)
def test_app_role_cannot_rewrite_records(database_urls: tuple[str, str], statement: str) -> None:
    app = create_engine(database_urls[1])
    with (
        pytest.raises(ProgrammingError, match="permission denied"),
        app.begin() as connection,
    ):
        connection.execute(text(statement))
    app.dispose()
