import asyncio
import subprocess
import sys
from base64 import b64decode
from collections import Counter
from contextlib import suppress
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import create_engine, text

from consuly.application.controls import Controls
from consuly.application.run import (
    Lesson,
    Outcome,
    Plan,
    PlannedTask,
    ReviewResult,
    Verdict,
    WorkResult,
)
from consuly.domain.control import Scope, Target
from consuly.domain.models import Budget, DomainError, FindingStatus, ReportKind
from consuly.domain.redaction import Redactor
from crew import CrewTeam, default_script, run_crew
from team import PERSON, SECRET

pytestmark = pytest.mark.db


async def types(team: CrewTeam) -> Counter[str]:
    return Counter(e.type for e in await team.events())


def test_a_run_plans_works_and_reviews(database_urls: tuple[str, str]) -> None:
    async def scenario(team: CrewTeam) -> None:
        await team.start()
        await team.start()  # joins the first
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        assert [answer for _, answer in team.models.calls] == [
            "Plan",
            "WorkResult",
            "WorkResult",
            "ReviewResult",
        ]
        events = await team.events()
        assert events[1].type == "run.started"
        assert events[1].actor == PERSON
        assert events[-1].payload == {"outcome": "criteria_met"}
        assert (await types(team))["action.started"] == 4
        assert (await types(team))["action.finished"] == 4
        async with team.database.transaction() as tx:
            history = await tx.records.history(team.objective.id)
            spent = await tx.budget.spent(team.objective.id)
        assert [r.summary for r in history.reports] == ["A by model-1", "B by model-2"]
        assert spent.tokens == 4 * 15
        with pytest.raises(DomainError, match="other agents"):
            await team.runner.start(
                PERSON, team.objective.id, replace(team.crew, workers=team.crew.workers[:1])
            )

    run_crew(database_urls, scenario)


def test_failures_and_findings_reach_the_next_agents(database_urls: tuple[str, str]) -> None:
    seen: list[dict[str, Any]] = []

    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        seen.append({"answer": answer.__name__, "model": model, **context})
        first_round = not context["reviews"]
        if answer is Plan:
            return Plan((PlannedTask("Match", "match"),))
        if answer is WorkResult and first_round and model == "model-1":
            lessons = (Lesson("Emails differ", ("row 7",)), Lesson("Trust me", ()))
            return WorkResult(False, "no luck", lessons)
        if answer is ReviewResult:
            verdicts = (Verdict(0, True), Verdict(1, True), Verdict(9, True))
            return ReviewResult(not first_round, "dates missing", verdicts)
        return WorkResult(True, "matched")

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        second_worker = seen[2]
        assert second_worker["model"] == "model-2"
        assert second_worker["results_for_your_task"][0]["summary"] == "no luck"
        assert [f["statement"] for f in seen[3]["proposed_findings"]] == [
            "Emails differ",
            "Trust me",
        ]
        second_plan = seen[4]
        assert second_plan["answer"] == "Plan"
        assert second_plan["reviews"] == ["dates missing"]
        assert second_plan["confirmed_findings"] == ["Emails differ"]
        async with team.database.transaction() as tx:
            history = await tx.records.history(team.objective.id)
        assert {f.statement: f.status for f in history.findings} == {
            "Emails differ": FindingStatus.CONFIRMED,
            "Trust me": FindingStatus.REFUTED,
        }

    run_crew(database_urls, scenario, script)


@pytest.mark.parametrize("broken", [None, "raise", "plan"])
def test_a_useless_model_ends_the_run_and_its_use_is_counted(
    database_urls: tuple[str, str], broken: str | None
) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if broken == "raise":
            raise RuntimeError(f"request with {SECRET} failed")
        return Plan((PlannedTask("A", "a", (5,)),)) if broken == "plan" else None

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.FAILED
        events = await team.events()
        failed = [e for e in events if e.type == "action.failed"]
        assert len(failed) == 3
        assert SECRET not in str(events)
        async with team.database.transaction() as tx:
            spent = await tx.budget.spent(team.objective.id)
        assert spent.tokens == (300 if broken == "raise" else 45)

    run_crew(database_urls, scenario, script)


def test_the_run_ends_when_the_budget_is_spent(database_urls: tuple[str, str]) -> None:
    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.BUDGET_SPENT
        assert len(team.models.calls) == 2
        async with team.database.transaction() as tx:
            history = await tx.records.history(team.objective.id)
        assert history.reports[-1].kind is ReportKind.FAILURE
        assert "tokens" in history.reports[-1].summary

    run_crew(database_urls, scenario, budget=Budget(Decimal(1), 120, 600))


def test_pause_resume_and_stop_during_a_run(database_urls: tuple[str, str]) -> None:
    calling, answer_now = asyncio.Event(), asyncio.Event()

    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is WorkResult:
            calling.set()
            await answer_now.wait()
        return await default_script(model, answer, context)

    async def scenario(team: CrewTeam) -> None:
        controls = Controls(team.database, Redactor([]))
        target = Target(Scope.OBJECTIVE, str(team.objective.id))
        await team.start()
        await calling.wait()
        await controls.pause(PERSON, target, "look")
        answer_now.set()  # the running call may finish, then nothing follows
        await asyncio.sleep(0.5)
        assert len(team.models.calls) == 2
        counts = await types(team)
        assert counts["action.finished"] == 2
        assert counts["report.added"] == 1

        answer_now.clear()
        calling.clear()
        await controls.resume(PERSON, target, "go on")
        await calling.wait()
        assert len(team.models.calls) == 3
        await controls.stop(PERSON, target, "enough")
        answer_now.set()
        assert await team.runner.wait(team.objective.id) is Outcome.STOPPED
        assert len(team.models.calls) == 3
        assert (await team.events())[-1].payload == {"outcome": "stopped"}

    run_crew(database_urls, scenario, script)


def test_stopping_one_worker_lets_another_take_over(database_urls: tuple[str, str]) -> None:
    async def scenario(team: CrewTeam) -> None:
        controls = Controls(team.database, Redactor([]))
        await controls.stop(PERSON, Target(Scope.AGENT, str(team.worker.id)), "bad results")
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        assert ("model-1", "WorkResult") not in team.models.calls
        assert team.models.calls.count(("model-2", "WorkResult")) == 2

    run_crew(database_urls, scenario)


def test_a_killed_process_resumes_without_repeating_finished_work(
    database_urls: tuple[str, str],
) -> None:
    crashed = subprocess.run(  # noqa: S603
        [sys.executable, str(Path(__file__).with_name("crash_worker.py")), database_urls[1]],
        capture_output=True,
        text=True,
        timeout=40,
        check=False,
    )
    assert crashed.returncode == 42, crashed.stderr
    interrupted = UUID(crashed.stdout.split()[0])

    async def scenario(team: CrewTeam) -> None:
        # Opening the runner is enough to resume it.
        assert await team.runner.wait(interrupted) is Outcome.CRITERIA_MET
        assert [answer for _, answer in team.models.calls] == ["WorkResult", "ReviewResult"]
        kinds = [e.type for e in await team.events(interrupted)]
        # The call that died is visible, and still counts against the budget in full.
        assert kinds.count("action.started") == 5
        assert kinds.count("action.finished") == 4
        assert kinds.count("attempt.started") == 2
        async with team.database.transaction() as tx:
            assert (await tx.budget.spent(interrupted)).tokens == 4 * 15 + 100

    run_crew(database_urls, scenario)


def test_a_normal_shutdown_also_resumes(database_urls: tuple[str, str]) -> None:
    calling = asyncio.Event()

    async def never_answers(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is WorkResult:
            calling.set()
            await asyncio.Event().wait()
        return await default_script(model, answer, context)

    interrupted: list[UUID] = []

    async def shut_down(team: CrewTeam) -> None:
        interrupted.append(team.objective.id)
        await team.start()
        await calling.wait()

    async def reopen(team: CrewTeam) -> None:
        assert await team.runner.wait(interrupted[0]) is Outcome.CRITERIA_MET
        assert "Plan" not in [answer for _, answer in team.models.calls]
        assert (await team.events(interrupted[0]))[-1].type == "run.ended"

    run_crew(database_urls, shut_down, never_answers)
    run_crew(database_urls, reopen)


async def engine_content(team: CrewTeam) -> str:
    """Everything the workflow engine stored, with pickled values decoded."""
    stored = ""
    async with team.engine.connect() as connection:
        tables = await connection.scalars(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'dbos'")
        )
        for table in tables.all():
            rows = await connection.execute(text(f'SELECT to_jsonb(t) FROM dbos."{table}" t'))  # noqa: S608
            for row in rows.scalars():
                for value in row.values():
                    stored += f"{value}\n"
                    with suppress(ValueError):
                        stored += b64decode(str(value), validate=True).decode("latin-1")
    return stored


def test_unexpected_errors_are_stored_by_type_only(
    database_urls: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    async def scenario(team: CrewTeam) -> None:
        async def broken(*_: object) -> None:
            raise LookupError("row of jane@example.com")

        monkeypatch.setattr(team.work, "start_attempt", broken)
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.FAILED
        stored = await engine_content(team)
        assert "StepFailed" in stored
        assert "LookupError" in stored
        assert "jane@example.com" not in stored
        assert (await team.events())[-1].payload == {"outcome": "failed"}

    run_crew(database_urls, scenario)
    output = capfd.readouterr()
    assert "jane@example.com" not in output.out + output.err


def test_the_workflow_engine_stores_no_content(database_urls: tuple[str, str]) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is WorkResult:
            return WorkResult(True, "jane@example.com")
        return await default_script(model, answer, context)

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        await team.runner.wait(team.objective.id)
        stored = await engine_content(team)
        assert str(team.objective.id) in stored
        for content in ("jane@example.com", "do A", team.objective.goal, SECRET):
            assert content not in stored

    run_crew(database_urls, scenario, script)


def test_app_role_cannot_change_the_workflow_schema(database_urls: tuple[str, str]) -> None:
    app = create_engine(database_urls[1])
    with app.connect() as connection:
        for schema in ("dbos", "consuly"):
            query = text("SELECT has_schema_privilege('consuly_app', :schema, 'CREATE')")
            assert connection.scalar(query, {"schema": schema}) is False
    app.dispose()
