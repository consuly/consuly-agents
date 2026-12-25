import asyncio
from dataclasses import replace
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from consuly.adapters.db.database import PostgresDatabase
from consuly.application.controls import Controls
from consuly.application.gate import Gate
from consuly.domain.control import (
    EVERYTHING,
    Action,
    BudgetBusy,
    BudgetExceeded,
    NotAllowed,
    Paused,
    Scope,
    Stopped,
    Target,
)
from consuly.domain.events import SYSTEM_CHAIN, Actor, ActorKind, Event, ModelUsage
from consuly.domain.models import Attempt, DomainError, ToolDecision
from consuly.domain.redaction import Redactor
from team import PERSON, SECRET, Team, objective, run

pytestmark = pytest.mark.db


def controls(team: Team) -> Controls:
    return Controls(team.database, Redactor([SECRET]))


def call(team: Team, tokens: int = 10, attempt: Attempt | None = None) -> Action:
    return Action(
        uuid4(),
        team.objective.id,
        team.worker.id,
        max_tokens=tokens,
        max_seconds=1,
        attempt_id=attempt.id if attempt else None,
    )


async def tool_call(team: Team, attempt: Attempt, approved: bool | None = True) -> Action:
    id = uuid4()
    await team.work.propose_tool_call(team.worker.id, id, attempt.id, "a", {"x": 1})
    if approved is not None:
        await team.work.decide_tool_call(PERSON, ToolDecision(uuid4(), id, approved, "ana", ""))
    return replace(call(team, attempt=attempt), tool="a", call_id=id)


def usage(tokens: int | None, cost: str | None = None) -> ModelUsage:
    return ModelUsage("x", "y", tokens, tokens and 0, None if cost is None else Decimal(cost))


def types(events: list[Event]) -> list[str]:
    return [e.type for e in events]


def test_an_action_is_recorded_from_start_to_finish(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        gate = Gate(team.database)
        attempt = await team.started()
        action = replace(call(team, attempt=attempt), max_cost_usd=Decimal("0.10"))
        await gate.start(action)
        await gate.finish(action, seconds=1, usage=usage(7, "0.02"))
        with pytest.raises(DomainError, match="not running"):
            await gate.finish(action, seconds=1)
        with pytest.raises(DomainError, match="not running"):
            await gate.finish(call(team), seconds=1)

        started, finished = (await team.events())[-2:]
        assert (started.type, finished.type) == ("action.started", "action.finished")
        assert started.payload["id"] == finished.payload["id"] == str(action.id)
        assert started.payload["attempt_id"] == str(attempt.id)
        assert started.payload["max_cost_usd"] == "0.10"
        assert finished.usage == usage(7, "0.02").as_json()
        async with team.database.transaction() as tx:
            spent = await tx.budget.spent(team.objective.id)
        assert (spent.tokens, spent.cost_usd, spent.seconds) == (7, Decimal("0.02"), 1)
        assert spent.cost_is_complete

        unpriced = call(team)
        await gate.start(unpriced)
        await gate.finish(unpriced, seconds=1, usage=usage(7))
        async with team.database.transaction() as tx:
            assert not (await tx.budget.spent(team.objective.id)).cost_is_complete

    run(database_urls, scenario)


def test_unknown_use_keeps_the_whole_reservation(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        gate = Gate(team.database)
        action = call(team, 10_000)
        await gate.start(action)
        await gate.finish(action, seconds=1, error="Timeout")
        assert types(await team.events())[-1] == "action.failed"
        with pytest.raises(BudgetExceeded, match="tokens"):
            await gate.start(call(team, 1))

    run(database_urls, scenario)


def test_permission_and_budget_refusals_are_recorded(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        gate = Gate(team.database)
        attempt = await team.started()
        await gate.start(await tool_call(team, attempt))
        waiting = await tool_call(team, attempt, approved=None)
        refused = await tool_call(team, attempt, approved=False)
        approved = await tool_call(team, attempt)
        for not_allowed in (
            replace(approved, tool="shell"),
            replace(approved, tool="b"),  # approved for another tool
            replace(approved, call_id=uuid4()),
            waiting,
            refused,
        ):
            with pytest.raises(NotAllowed):
                await gate.start(not_allowed)
        for too_much, message in (
            (call(team, 10_001), "tokens"),
            (replace(call(team), max_cost_usd=Decimal("1.51")), "money"),
            (replace(call(team), max_seconds=601), "time"),
        ):
            with pytest.raises(BudgetExceeded, match=message):
                await gate.start(too_much)
        assert types(await team.events())[-8:] == ["action.refused"] * 8

    run(database_urls, scenario)


def test_an_attempt_cannot_be_borrowed(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        gate = Gate(team.database)
        attempt = await team.started()
        other = objective()
        await team.work.define_objective(PERSON, other)
        action = call(team, attempt=attempt)
        for borrowed in (
            replace(action, agent_id=team.reviewer.id),
            replace(action, objective_id=other.id),
        ):
            with pytest.raises(DomainError, match="another agent or objective"):
                await gate.start(borrowed)

    run(database_urls, scenario)


def test_parallel_workers_cannot_overspend(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        gate = Gate(team.database)
        # Room for exactly 10 of 40.
        results = await asyncio.gather(
            *(gate.start(call(team, 1_000)) for _ in range(40)), return_exceptions=True
        )
        assert results.count(None) == 10
        assert sum(isinstance(r, BudgetBusy) for r in results) == 30

    run(database_urls, scenario)


def test_budget_held_by_running_actions_may_come_back_but_not_from_a_dead_process(
    database_urls: tuple[str, str],
) -> None:
    async def scenario(team: Team) -> None:
        gate = Gate(team.database)
        running = call(team, 10_000)
        await gate.start(running)
        with pytest.raises(BudgetBusy, match="tokens"):
            await gate.start(call(team, 1))
        with pytest.raises(BudgetExceeded):
            await gate.start(call(team, 10_001))
        await gate.finish(running, seconds=1, error="ModelRateLimitError", charged=False)

        dead = call(team, 10_000)
        await gate.start(dead)
        owner = create_async_engine(database_urls[0])
        async with owner.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE consuly.budget_reservations "
                    "SET created_at = created_at - interval '32 seconds' WHERE id = :id"
                ),
                {"id": dead.id},
            )
        await owner.dispose()
        with pytest.raises(BudgetExceeded, match="tokens"):
            await gate.start(call(team, 1))
        # Waiting is not recorded, a refusal is.
        assert types(await team.events()).count("action.refused") == 2

    run(database_urls, scenario)


@pytest.mark.parametrize("scope", list(Scope))
def test_each_scope_pauses_only_what_it_covers(
    database_urls: tuple[str, str], scope: Scope
) -> None:
    async def scenario(team: Team) -> None:
        gate = Gate(team.database)
        attempt = await team.started()
        action = await tool_call(team, attempt)
        ids = {
            Scope.ALL: "",
            Scope.OBJECTIVE: str(team.objective.id),
            Scope.AGENT: str(team.worker.id),
            Scope.TASK: str(attempt.task_id),
            Scope.TOOL: "a",
        }
        target = Target(scope, ids[scope])
        await controls(team).pause(PERSON, target, "checking")
        try:
            with pytest.raises(Paused, match=f"{scope}.* is paused"):
                await gate.start(replace(action, id=uuid4()))

            other = objective()
            await team.work.define_objective(PERSON, other)
            unrelated = replace(call(team), objective_id=other.id, agent_id=team.reviewer.id)
            if scope is Scope.ALL:
                with pytest.raises(Paused):
                    await gate.start(unrelated)
            else:
                await gate.start(unrelated)
        finally:
            await controls(team).resume(PERSON, target, "fine")
        await gate.start(action)

    run(database_urls, scenario)


@pytest.mark.parametrize("scope", [Scope.ALL, Scope.OBJECTIVE])
def test_a_pause_overtakes_queued_actions_and_nothing_starts_after_it(
    database_urls: tuple[str, str], scope: Scope
) -> None:
    async def scenario(team: Team) -> None:
        target = EVERYTHING if scope is Scope.ALL else Target(scope, str(team.objective.id))
        gate = Gate(team.database)
        own_engine = create_async_engine(database_urls[1])
        redactor = Redactor([])
        control = Controls(PostgresDatabase(own_engine, redactor), redactor)
        try:
            starts = [asyncio.create_task(gate.start(call(team, 1))) for _ in range(150)]
            await asyncio.wait(starts, return_when=asyncio.FIRST_COMPLETED)
            await control.pause(PERSON, target, "race")
            before = types(await team.events()).count("action.started")
            results = await asyncio.gather(*starts, return_exceptions=True)
            after = types(await team.events()).count("action.started")
        finally:
            await control.resume(PERSON, target, "done")
            await own_engine.dispose()
        assert before == after == results.count(None)
        # Only those already holding a connection got through; most were still queued.
        assert after < 75
        assert all(isinstance(r, Paused) for r in results if r is not None)

    run(database_urls, scenario)


def test_a_running_action_can_finish_during_a_pause(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        gate = Gate(team.database)
        action = call(team)
        await gate.start(action)
        target = Target(Scope.OBJECTIVE, str(team.objective.id))
        await controls(team).pause(PERSON, target, f"key {SECRET}")
        await controls(team).pause(PERSON, target, "again")
        await gate.finish(action, seconds=1, usage=usage(5))
        await controls(team).resume(PERSON, target, "ok")
        events = (await team.events())[1:]
        assert types(events) == [
            "action.started",
            "control.paused",
            "action.finished",
            "control.resumed",
        ]
        assert events[1].actor == PERSON
        assert SECRET not in str(events)

    run(database_urls, scenario)


def test_stopping_everything_is_final_but_new_work_can_start(
    database_urls: tuple[str, str],
) -> None:
    async def scenario(team: Team) -> None:
        gate = Gate(team.database)
        await controls(team).stop(PERSON, EVERYTHING, "enough")
        with pytest.raises(Stopped):
            await gate.start(call(team))
        target = Target(Scope.OBJECTIVE, str(team.objective.id))
        with pytest.raises(DomainError, match="final"):
            await controls(team).resume(PERSON, target, "please")
        await controls(team).resume(PERSON, EVERYTHING, "no effect on stopped work")
        with pytest.raises(Stopped):
            await gate.start(call(team))
        assert types(await team.events()) == ["objective.defined", "control.stopped"]
        last = (await team.events(SYSTEM_CHAIN))[-1]
        assert (last.type, last.payload["scope"]) == ("control.stopped", "all")

        fresh = objective()
        await team.work.define_objective(PERSON, fresh)
        await gate.start(replace(call(team), objective_id=fresh.id))

    run(database_urls, scenario)


def test_only_people_control_things_that_exist(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        control = controls(team)
        agent = Actor(ActorKind.AGENT, str(team.worker.id))
        with pytest.raises(DomainError, match="only a person"):
            await control.resume(agent, EVERYTHING, "let me")
        id: UUID = team.objective.id
        for scope, name in (
            (Scope.TASK, str(id)),
            (Scope.AGENT, str(uuid4())),
            (Scope.OBJECTIVE, "x"),
            (Scope.OBJECTIVE, str(id).upper()),
        ):
            with pytest.raises(DomainError):
                await control.pause(PERSON, Target(scope, name), "x")

    run(database_urls, scenario)
