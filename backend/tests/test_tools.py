"""How agents use tools: always through a stored, approved call and the gate."""

import asyncio
import json
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from consuly.application.controls import Controls
from consuly.application.ports import Tool, ToolOutput, ToolRequest
from consuly.application.queries import Queries
from consuly.application.run import (
    MAX_TOOL_TEXT,
    MAX_TOOL_USES,
    Outcome,
    Plan,
    PlannedTask,
    ReviewResult,
    WorkResult,
)
from consuly.domain.control import Scope, Target
from consuly.domain.events import Actor, ActorKind
from consuly.domain.models import DomainError, ToolDecision, ToolOutcome, ToolResult
from consuly.domain.redaction import Redactor
from crew import CrewTeam, Script, default_script, run_crew
from team import PERSON, SECRET, Team, run
from tools import FakeTool

pytestmark = pytest.mark.db


def uses(*wanted: str) -> Script:
    """One task, whose worker uses the tool once for each text and then answers."""

    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is Plan:
            return Plan((PlannedTask("A", "do A"),))
        if answer is not WorkResult:
            return await default_script(model, answer, context)
        done = context.get("your_tool_uses", [])
        if len(done) < len(wanted):
            return ToolRequest("note", {"text": wanted[len(done)]})
        return WorkResult(True, json.dumps(done))

    return script


async def shown(team: CrewTeam) -> list[dict[str, Any]]:
    """What the worker saw of its uses at the end."""
    async with team.database.transaction() as tx:
        [report] = (await tx.records.history(team.objective.id)).reports
    seen: list[dict[str, Any]] = json.loads(report.summary)
    return seen


def test_a_worker_uses_a_tool_and_every_step_is_recorded(database_urls: tuple[str, str]) -> None:
    tool = FakeTool()
    contexts: list[dict[str, Any]] = []
    script = uses("one", f"my key {SECRET}")

    async def watch(model: str, answer: type, context: dict[str, Any]) -> object:
        contexts.append(context)
        return await script(model, answer, context)

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        # What was stored is what ran: the secret never left.
        assert tool.ran == ["one", "my key [redacted]"]
        assert [(u["outcome"], u["text"]) for u in await shown(team)] == [
            ("succeeded", "noted one"),
            ("succeeded", "noted my key [redacted]"),
        ]
        events = await team.events()
        kinds = [e.type for e in events if e.type.startswith(("tool.", "action."))]
        step = ["action.started", "action.finished"]
        use = [*step, "tool.proposed", "tool.approved", *step, "tool.ended"]
        assert kinds == [*step, *use, *use, *step, *step]
        approved = next(e for e in events if e.type == "tool.approved")
        assert approved.actor == Actor(ActorKind.SYSTEM, "consuly")
        assert approved.payload["policy"] == tool.policy
        assert "noted" not in str(events)  # Content stays in the records.
        assert (await Queries(team.database).verify(team.objective.id)).valid
        async with team.database.transaction() as tx:
            spent = await tx.budget.spent(team.objective.id)
        assert spent.tokens == 5 * 15
        assert spent.cost_is_complete

        assert contexts[0]["worker_tools"] == {"note": "Take a note."}
        assert "tools_used" not in contexts[1]
        [report] = contexts[-1]["reports"]
        assert report["tools_used"] == ["note: succeeded", "note: succeeded"]

    run_crew(database_urls, scenario, watch, tools=[tool])


def test_what_is_not_allowed_does_not_run_and_the_agent_learns_why(
    database_urls: tuple[str, str],
) -> None:
    tool = FakeTool(max_uses=2)

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        assert tool.ran == ["one", "two"]
        assert [u["text"] for u in await shown(team)] == [
            "noted one",
            "this is not on the list",
            "noted two",
            "the limit of 2 uses for this objective is reached",
        ]
        # Refused uses do not count against the limit.
        kinds = [e.type for e in await team.events()]
        assert kinds.count("tool.refused") == 2

    run_crew(database_urls, scenario, uses("one", "forbidden", "two", "three"), tools=[tool])


def test_parallel_workers_share_one_limit(database_urls: tuple[str, str]) -> None:
    tool = FakeTool(max_uses=7)
    one = uses("x")

    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is Plan:
            return Plan(tuple(PlannedTask(f"T{n}", "x") for n in range(20)))
        return await one(model, answer, context)

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        assert len(tool.ran) == 7

    workers = [f"w{n}" for n in range(20)]
    run_crew(database_urls, scenario, script, workers=workers, tools=[tool])


def test_one_attempt_cannot_use_tools_forever(database_urls: tuple[str, str]) -> None:
    tool = FakeTool()

    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is WorkResult and len(context.get("your_tool_uses", [])) < MAX_TOOL_USES:
            return ToolRequest("note", {"text": "again"})
        return await default_script(model, answer, context)

    async def scenario(team: CrewTeam) -> None:
        # The scripted model fails the run if it asks for a tool that is not offered.
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        assert len(tool.ran) == 2 * MAX_TOOL_USES

    run_crew(database_urls, scenario, script, tools=[tool])


@pytest.mark.parametrize("repeatable", [True, False])
def test_failures_are_told_without_their_details(
    database_urls: tuple[str, str], repeatable: bool
) -> None:
    async def act(what: str) -> ToolOutput:
        if what == "no":
            return ToolOutput(False, "status 404")
        if what == "slow":
            await asyncio.sleep(10)
        if what == "long":
            return ToolOutput(True, "x" * MAX_TOOL_TEXT * 2)
        raise LookupError("row of jane@example.com")

    tool = FakeTool(act=act, max_seconds=1, repeatable=repeatable)

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        no, broken, slow, long = await shown(team)
        assert (no["outcome"], no["text"]) == ("failed", "status 404")
        for lost, name in ((broken, "LookupError"), (slow, "TimeoutError")):
            if repeatable:
                assert (lost["outcome"], lost["text"]) == ("failed", f"It failed: {name}")
            else:
                assert lost["outcome"] == "unknown"
                assert "not repeated" in lost["text"]
        assert len(long["text"]) == MAX_TOOL_TEXT + len(" [cut]")
        failed = [e.payload["error"] for e in await team.events() if e.type == "action.failed"]
        assert failed == ["the tool failed", "LookupError", "TimeoutError"]
        async with team.database.transaction() as tx:
            stored = await tx.records.tool_records(team.objective.id)
        assert "jane" not in str(stored)

    run_crew(database_urls, scenario, uses("no", "broken", "slow", "long"), tools=[tool])


def test_pausing_a_tool_holds_only_that_tool_and_stopping_it_does_not_end_the_run(
    database_urls: tuple[str, str],
) -> None:
    # A name of its own, because a stop is final and the tests share a database.
    tool = FakeTool(name=f"note-{uuid4()}")
    note = uses("one", "two")
    ready = asyncio.Event()

    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        wanted = await note(model, answer, context)
        if isinstance(wanted, ToolRequest):
            ready.set()
            return ToolRequest(tool.name, wanted.arguments)
        return wanted

    async def scenario(team: CrewTeam) -> None:
        controls = Controls(team.database, Redactor([]))
        target = Target(Scope.TOOL, tool.name)
        await controls.pause(PERSON, target, "look")
        await team.start()
        await ready.wait()
        await asyncio.sleep(0.3)
        assert tool.ran == []
        assert ("model-1", "WorkResult") in team.models.calls
        await controls.stop(PERSON, target, "no more")
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        assert tool.ran == []
        assert [u["outcome"] for u in await shown(team)] == ["refused", "refused"]

    run_crew(database_urls, scenario, script, tools=[tool])


def test_a_worker_without_the_tool_is_not_offered_it(database_urls: tuple[str, str]) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is Plan:
            assert "worker_tools" not in context
        if answer is ReviewResult:
            return ReviewResult(True, "fine")
        return await default_script(model, answer, context)

    async def scenario(team: CrewTeam) -> None:
        # The crew was registered without tools; the admin switched one on.
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET

    run_crew(database_urls, scenario, script)


async def pending(team: CrewTeam, objective: UUID | None = None) -> UUID:
    """The call that waits for a person, as soon as there is one."""
    while True:
        for waiting in await Queries(team.database).waiting_calls():
            if waiting.objective_id == (objective or team.objective.id):
                return waiting.call.id
        await asyncio.sleep(0.02)


def test_a_request_still_waits_after_a_restart(database_urls: tuple[str, str]) -> None:
    tool = FakeTool(needs_approval=True, repeatable=False)
    interrupted: list[tuple[UUID, UUID]] = []

    async def shut_down(team: CrewTeam) -> None:
        await team.start()
        interrupted.append((team.objective.id, await pending(team)))

    async def reopen(team: CrewTeam) -> None:
        [(objective, call)] = interrupted
        assert await pending(team, objective) == call
        await asyncio.sleep(0.2)
        assert tool.ran == []
        await team.work.decide_tool_call(PERSON, ToolDecision(uuid4(), call, True, "ana", ""))
        assert await team.runner.wait(objective) is Outcome.CRITERIA_MET
        assert tool.ran == ["one"]

    run_crew(database_urls, shut_down, uses("one"), tools=[tool])
    run_crew(database_urls, reopen, uses("one"), tools=[tool])


def test_waiting_uses_no_place_and_no_budget_and_a_stop_ends_it(
    database_urls: tuple[str, str],
) -> None:
    tool = FakeTool(needs_approval=True)

    async def scenario(team: CrewTeam) -> None:
        team.models.max_parallel = 1
        await team.start()
        call = await pending(team)
        assert not any(slot.locked() for slot in team.models.slots.values())
        async with team.database.transaction() as tx:
            spent = await tx.budget.spent(team.objective.id)
        assert spent.running_seconds == 0
        controls = Controls(team.database, Redactor([]))
        target = Target(Scope.OBJECTIVE, str(team.objective.id))
        await controls.pause(PERSON, target, "look")
        await asyncio.sleep(0.2)
        await controls.stop(PERSON, target, "enough")
        assert await team.runner.wait(team.objective.id) is Outcome.STOPPED
        assert tool.ran == []
        # Too late: nothing is waiting any more.
        assert call not in [w.call.id for w in await Queries(team.database).waiting_calls()]
        with pytest.raises(DomainError, match="already ended"):
            await team.work.decide_tool_call(PERSON, ToolDecision(uuid4(), call, True, "ana", ""))

    run_crew(database_urls, scenario, uses("one"), tools=[tool])


def test_no_answer_in_time_is_a_refusal(
    database_urls: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("consuly.application.run.MAX_APPROVAL_TIME", timedelta(seconds=0.2))
    tool = FakeTool(needs_approval=True)

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        assert tool.ran == []
        [use] = await shown(team)
        assert (use["outcome"], use["text"]) == ("refused", "nobody approved it in time")

    run_crew(database_urls, scenario, uses("one"), tools=[tool])


@pytest.mark.parametrize("approved", [True, False])
def test_limits_that_changed_while_waiting_apply(
    database_urls: tuple[str, str], approved: bool
) -> None:
    interrupted: list[tuple[UUID, UUID]] = []

    async def shut_down(team: CrewTeam) -> None:
        await team.start()
        interrupted.append((team.objective.id, await pending(team)))

    async def approve(team: Team) -> None:
        decision = ToolDecision(uuid4(), interrupted[0][1], True, "ana", "")
        await team.work.decide_tool_call(PERSON, decision)

    async def reopen(team: CrewTeam) -> None:
        assert await team.runner.wait(interrupted[0][0]) is Outcome.CRITERIA_MET
        assert stricter.ran == []
        async with team.database.transaction() as tx:
            [use] = (await tx.records.history(interrupted[0][0])).tool_uses
        assert use.status == "refused"

    stricter = FakeTool(needs_approval=True, forbidden="one")
    run_crew(database_urls, shut_down, uses("one"), tools=[FakeTool(needs_approval=True)])
    if approved:
        run(database_urls, approve)
    run_crew(database_urls, reopen, uses("one"), tools=[stricter])


def test_who_may_ask_approve_and_answer(database_urls: tuple[str, str]) -> None:
    async def scenario(team: Team) -> None:
        attempt = await team.started()
        work, me, id = team.work, team.worker.id, uuid4()

        def decision(call: UUID = id, approved: bool = True) -> ToolDecision:
            return ToolDecision(uuid4(), call, approved, "ana", "fine")

        def result(call: UUID = id) -> ToolResult:
            return ToolResult(uuid4(), call, ToolOutcome.SUCCEEDED, "ok")

        with pytest.raises(DomainError, match="its own attempt"):
            await work.propose_tool_call(team.planner.id, id, attempt.id, "a", {})
        with pytest.raises(DomainError, match="may not use shell"):
            await work.propose_tool_call(me, id, attempt.id, "shell", {})
        await work.propose_tool_call(me, id, attempt.id, "a", {"quote": f'"{SECRET}"'})
        with pytest.raises(DomainError, match="agent cannot approve"):
            await work.decide_tool_call(Actor(ActorKind.AGENT, str(me)), decision())
        with pytest.raises(DomainError, match="not approved"):
            await work.add_tool_result(me, result())
        # Two people at once: one decision counts.
        both = await asyncio.gather(
            work.decide_tool_call(PERSON, decision()),
            work.decide_tool_call(PERSON, decision(approved=True)),
            return_exceptions=True,
        )
        assert sorted(type(b).__name__ for b in both) == ["DomainError", "ToolDecision"]
        with pytest.raises(DomainError, match="its own attempt"):
            await work.add_tool_result(team.planner.id, result())
        await work.add_tool_result(me, result())
        async with team.database.transaction() as tx:
            [use] = await tx.records.tool_uses(attempt.id)
        assert not use.is_open
        assert json.loads(use.call.arguments) == {"quote": '"[redacted]"'}

    run(database_urls, scenario)


def test_changed_tool_records_are_found_and_the_app_cannot_change_them(
    database_urls: tuple[str, str],
) -> None:
    async def scenario(team: CrewTeam) -> None:
        await team.start()
        await team.runner.wait(team.objective.id)
        for table in ("consuly.tool_calls", "consuly.tool_decisions", "consuly.tool_results"):
            for change in (f"UPDATE {table} SET id = id", f"DELETE FROM {table}"):  # noqa: S608
                with pytest.raises(Exception, match="permission denied"):
                    async with team.engine.begin() as connection:
                        await connection.execute(text(change))
        owner = create_async_engine(database_urls[0])
        async with owner.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE consuly.tool_calls SET arguments = '{}' WHERE attempt_id IN (SELECT "
                    "a.id FROM consuly.attempts a JOIN consuly.tasks t ON t.id = a.task_id "
                    "WHERE t.objective_id = :id)"
                ),
                {"id": team.objective.id},
            )
        await owner.dispose()
        [problem] = (await Queries(team.database).verify(team.objective.id)).problems
        assert problem.startswith("toolcall")
        assert problem.endswith("was changed")

    run_crew(database_urls, scenario, uses("one"), tools=[FakeTool()])


@pytest.mark.parametrize("repeatable", [True, False])
def test_after_a_crash_only_repeatable_tools_run_again(
    database_urls: tuple[str, str], repeatable: bool
) -> None:
    kind = "repeatable" if repeatable else "once"
    crashed = subprocess.run(  # noqa: S603
        [
            sys.executable,
            str(Path(__file__).with_name("crash_worker.py")),
            database_urls[1],
            kind,
        ],
        capture_output=True,
        text=True,
        timeout=40,
        check=False,
    )
    assert crashed.returncode == 42, crashed.stderr
    interrupted = UUID(crashed.stdout.split()[0])
    tool: Tool = FakeTool(repeatable=repeatable)

    async def scenario(team: CrewTeam) -> None:
        assert await team.runner.wait(interrupted) is Outcome.CRITERIA_MET
        assert isinstance(tool, FakeTool)
        assert tool.ran == (["one"] if repeatable else [])
        async with team.database.transaction() as tx:
            history = await tx.records.history(interrupted)
        expected = "succeeded" if repeatable else "unknown"
        assert [use.status for use in history.tool_uses] == [expected]
        assert (await Queries(team.database).verify(interrupted)).valid

    run_crew(database_urls, scenario, uses("one"), tools=[tool])
