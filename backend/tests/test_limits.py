"""Agents cannot loop or waste the budget, and one obstacle does not end their work."""

from collections import Counter
from decimal import Decimal
from typing import Any

import pytest

from consuly.application.controls import Controls
from consuly.application.ports import ModelBusy, ModelRefused
from consuly.application.run import (
    MAX_BUSY_TRIES,
    MAX_FINDINGS,
    MAX_ROUNDS,
    Lesson,
    Outcome,
    Plan,
    PlannedTask,
    ReviewResult,
    WorkResult,
)
from consuly.domain.control import Scope, Spent, Target
from consuly.domain.models import Budget
from consuly.domain.redaction import Redactor
from crew import CrewTeam, Script, default_script, run_crew
from team import PERSON

pytestmark = pytest.mark.db
FIVE = tuple(f"model-{n}" for n in range(1, 6))


def answers(team: CrewTeam) -> Counter[str]:
    return Counter(answer for _, answer in team.models.calls)


async def spent(team: CrewTeam) -> Spent:
    async with team.database.transaction() as tx:
        return await tx.budget.spent(team.objective.id)


def test_an_impossible_task_is_tried_by_three_workers_only(database_urls: tuple[str, str]) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is WorkResult:
            return WorkResult(False, "cannot be done")
        if answer is ReviewResult:
            return ReviewResult(False, "nothing was done")
        return Plan((PlannedTask("Square the circle", "exactly"),))

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.NO_PROGRESS
        assert answers(team) == {"Plan": 2, "WorkResult": 6, "ReviewResult": 2}
        workers = [model for model, answer in team.models.calls if answer == "WorkResult"]
        assert len(set(workers[:3])) == len(set(workers[3:])) == 3

    run_crew(database_urls, scenario, script, workers=FIVE)


async def empty(model: str, answer: type, context: dict[str, Any]) -> object:
    return Plan(()) if answer is Plan else ReviewResult(False, "more")


async def repeating(model: str, answer: type, context: dict[str, Any]) -> object:
    if answer is ReviewResult:
        return ReviewResult(False, "more")
    return await default_script(model, answer, context)


async def advancing(model: str, answer: type, context: dict[str, Any]) -> object:
    if answer is Plan:
        return Plan((PlannedTask(f"Part {len(context['reviews'])}", "do it"),))
    return await repeating(model, answer, context)


@pytest.mark.parametrize(
    ("script", "rounds", "outcome"),
    [
        (empty, 2, Outcome.NO_PROGRESS),
        (repeating, 3, Outcome.NO_PROGRESS),
        (advancing, MAX_ROUNDS, Outcome.CRITERIA_NOT_MET),
    ],
)
def test_a_run_ends_when_nothing_new_succeeds(
    database_urls: tuple[str, str], script: Script, rounds: int, outcome: Outcome
) -> None:
    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is outcome
        assert answers(team)["ReviewResult"] == rounds
        assert (await team.events())[-1].payload == {"outcome": outcome.value}

    run_crew(database_urls, scenario, script)


def test_stopped_workers_do_not_use_up_the_turns(database_urls: tuple[str, str]) -> None:
    async def scenario(team: CrewTeam) -> None:
        controls = Controls(team.database, Redactor([]))
        for worker in team.crew.workers[:4]:
            await controls.stop(PERSON, Target(Scope.AGENT, str(worker)), "bad results")
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        assert team.models.calls.count(("model-5", "WorkResult")) == 2

    run_crew(database_urls, scenario, workers=FIVE)


def test_a_tight_budget_slows_parallel_work_but_does_not_end_it(
    database_urls: tuple[str, str],
) -> None:
    peak = 0

    async def scenario(team: CrewTeam) -> None:
        async def script(model: str, answer: type, context: dict[str, Any]) -> object:
            nonlocal peak
            if answer is Plan:
                return Plan(tuple(PlannedTask(f"Part {n}", "do it") for n in range(6)))
            used = await spent(team)
            assert used.tokens <= 300
            peak = max(peak, used.running_tokens)
            return await default_script(model, answer, context)

        team.models.script = script
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        assert peak == 200  # Two calls fit at once, and six wanted to run.
        assert (await spent(team)).tokens == 8 * 15
        assert "action.refused" not in [e.type for e in await team.events()]

    run_crew(database_urls, scenario, budget=Budget(Decimal(1), 300, 600))


def test_a_busy_provider_is_asked_again_without_using_budget(
    database_urls: tuple[str, str],
) -> None:
    refusals = 0

    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        nonlocal refusals
        if answer is Plan and refusals < 5:
            refusals += 1
            raise ModelBusy("ModelRateLimitError", 0.01)
        return await default_script(model, answer, context)

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        total = await spent(team)
        assert total.tokens == 4 * 15
        assert total.cost_is_complete
        failed = [e.payload for e in await team.events() if e.type == "action.failed"]
        assert [f["error"] for f in failed] == ["ModelRateLimitError"] * 5
        assert not any(f["charged"] for f in failed)

    run_crew(database_urls, scenario, script)


@pytest.mark.parametrize(
    ("error", "calls"),
    [(ModelBusy("ModelOverloadedError", 0.01), MAX_BUSY_TRIES), (ModelRefused("no credit"), 1)],
)
def test_another_worker_takes_over_when_a_provider_fails(
    database_urls: tuple[str, str], error: Exception, calls: int
) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is Plan:
            return Plan((PlannedTask("A", "do A"),))
        if model == "model-1":
            raise error
        return await default_script(model, answer, context)

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        assert team.models.calls.count(("model-1", "WorkResult")) == calls
        assert team.models.calls.count(("model-2", "WorkResult")) == 1

    run_crew(database_urls, scenario, script)


def test_a_refused_answer_is_explained_and_findings_are_limited(
    database_urls: tuple[str, str],
) -> None:
    told: list[str | None] = []

    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is Plan:
            told.append(context.get("your_last_answer_was_refused"))
            return Plan((PlannedTask("A", "a", (5,) if len(told) == 1 else ()),))
        if answer is WorkResult:
            return WorkResult(True, "done", tuple(Lesson(str(n), ("row",)) for n in range(50)))
        assert len(context["proposed_findings"]) == MAX_FINDINGS
        return await default_script(model, answer, context)

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        assert told == [None, "a task can only depend on earlier tasks"]

    run_crew(database_urls, scenario, script)
