"""150 agents from three providers work on one objective at the same time."""

import asyncio
import json
import time
from collections import Counter
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from pydantic_ai.models.test import TestModel

from consuly.adapters.llm.config import Provider, load_models
from consuly.adapters.llm.gateway import ConfiguredModel, PydanticAIGateway
from consuly.application.controls import Controls
from consuly.application.ports import History
from consuly.application.queries import Queries
from consuly.application.run import (
    MAX_CONTEXT,
    MAX_EARLIER_CONTEXT,
    Outcome,
    Plan,
    PlannedTask,
    WorkResult,
    _context,
    _task_context,
)
from consuly.domain.control import Scope, Target
from consuly.domain.models import Attempt, Budget, Report, ReportKind, Task
from consuly.domain.redaction import Redactor
from crew import CrewTeam, default_script, run_crew
from team import PERSON, objective

PROVIDERS = ("claude", "gpt", "deepseek")
CREW = [name for name in PROVIDERS for _ in range(50)]
LARGE = Budget(Decimal(1000), 10**9, 10**9)


class Rush:
    """Holds every worker's call until released, and counts them."""

    def __init__(self, tasks: int, expected: int) -> None:
        self.tasks = tasks
        self.expected = expected
        self.running: Counter[str] = Counter()
        self.peak = 0
        self.full = asyncio.Event()
        self.release = asyncio.Event()

    async def script(self, model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is Plan:
            assert context["workers"] == len(CREW)
            return Plan(tuple(PlannedTask(f"Part {n}", "do it") for n in range(self.tasks)))
        if answer is not WorkResult:
            return await default_script(model, answer, context)
        self.running[model] += 1
        self.peak = max(self.peak, self.running.total())
        if self.running.total() == self.expected:
            self.full.set()
        await self.release.wait()
        self.running[model] -= 1
        return WorkResult(True, "done")


@pytest.mark.db
def test_150_agents_work_at_the_same_time(database_urls: tuple[str, str]) -> None:
    async def scenario(team: CrewTeam) -> None:
        rush = Rush(150, 150)
        team.models.script = rush.script
        begun = time.monotonic()
        await team.start()
        await rush.full.wait()
        print(f"150 in flight after {time.monotonic() - begun:.1f} s")
        assert rush.running == dict.fromkeys(PROVIDERS, 50)
        rush.release.set()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        print(f"ended after {time.monotonic() - begun:.1f} s")
        async with team.database.transaction() as tx:
            history = await tx.records.history(team.objective.id)
        assert len({a.agent_id for a in history.attempts}) == 150
        assert (await Queries(team.database).verify(team.objective.id)).valid

    run_crew(database_urls, scenario, budget=LARGE, workers=CREW, seconds=120)


@pytest.mark.db
def test_a_stop_during_the_rush_starts_nothing_more(database_urls: tuple[str, str]) -> None:
    async def scenario(team: CrewTeam) -> None:
        rush = Rush(200, 60)
        team.models.max_parallel = 20
        team.models.script = rush.script
        await team.start()
        await rush.full.wait()
        controls = Controls(team.database, Redactor([]))
        await controls.stop(PERSON, Target(Scope.OBJECTIVE, str(team.objective.id)), "enough")
        rush.release.set()
        assert await team.runner.wait(team.objective.id) is Outcome.STOPPED
        assert rush.peak == 60  # The limit of each model held.
        assert len(team.models.calls) == 61

    run_crew(database_urls, scenario, budget=LARGE, workers=CREW, seconds=120)


@pytest.mark.db
def test_paused_work_leaves_its_place_to_others(database_urls: tuple[str, str]) -> None:
    async def scenario(team: CrewTeam) -> None:
        team.models.max_parallel = 1
        controls = Controls(team.database, Redactor([]))
        await controls.pause(PERSON, Target(Scope.OBJECTIVE, str(team.objective.id)), "wait")
        await team.start()
        other = objective()
        await team.work.define_objective(PERSON, other)
        await team.runner.start(PERSON, other.id, team.crew)
        assert await team.runner.wait(other.id) is Outcome.CRITERIA_MET
        await controls.resume(PERSON, Target(Scope.OBJECTIVE, str(team.objective.id)), "go")
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET

    run_crew(database_urls, scenario)


def test_the_gateway_limits_parallel_calls_and_applies_its_settings(tmp_path: Path) -> None:
    file = tmp_path / "models.toml"
    head = '[models.m]\nprovider = "openai"\nmodel = "x"\napi_key_env = "K"\n'
    file.write_text(head + "max_parallel = 2\nmax_output_tokens = 9000\nmax_seconds = 300\n")
    gateway = PydanticAIGateway.from_specs(load_models(file), {"K": "test-key"})
    limit = gateway.limit("m", instructions="", prompt="", answer=Plan)
    assert limit.tokens > 9000
    assert limit.seconds == 300

    async def peak() -> int:
        running = most = 0

        async def one() -> None:
            nonlocal running, most
            async with gateway.slot("m"):
                running += 1
                most = max(most, running)
                await asyncio.sleep(0)
                running -= 1

        await asyncio.gather(*(one() for _ in range(10)))
        return most

    assert asyncio.run(peak()) == 2
    assert ConfiguredModel(Provider.OPENAI, TestModel()).max_parallel == 50
    file.write_text(head + "max_parallel = 0\n")
    with pytest.raises(ValidationError, match="max_parallel"):
        load_models(file)


def history(tasks: Sequence[Task], text: str) -> History:
    attempts = [Attempt(uuid4(), t.id, uuid4(), "") for t in tasks]
    reports = [
        Report(uuid4(), a.id, ReportKind.RESULT, f"{t.title}: {text}")
        for t, a in zip(tasks, attempts, strict=True)
    ]
    return History(tasks, attempts, reports, [], [])


def test_prompts_stay_small_and_hold_what_a_task_needs() -> None:
    goal = objective()

    def task(title: str, depends_on: frozenset[UUID] = frozenset()) -> Task:
        return Task(uuid4(), goal.id, uuid4(), title, "", depends_on)

    earlier = [task(f"Earlier {n}") for n in range(200)]
    needed, unrelated = task("Needed"), task("Unrelated")
    mine = task("Mine", frozenset({needed.id}))
    long = "x" * 15_000
    past = history([*earlier, needed, unrelated], long)

    everything = _context(goal, past)
    assert len(json.dumps(everything)) < MAX_CONTEXT * 1.2
    assert "Unrelated: x" in str(everything)
    assert "[cut]" in str(everything)

    prompt = _task_context(goal, past, mine, {needed.id, unrelated.id, mine.id})
    assert prompt["results_for_your_task"] == [
        {"task": "Needed", "kind": "result", "summary": f"Needed: {long}"}
    ]
    assert "Unrelated" not in str(prompt)
    assert "Earlier 199: x" in str(prompt)
    assert len(json.dumps(prompt)) < len(long) + MAX_EARLIER_CONTEXT * 2

    short = _context(goal, history(earlier[:2], "fine"))
    assert "[cut]" not in str(short)
