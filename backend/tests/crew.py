"""A crew with scripted models, for tests that run whole objectives."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy.ext.asyncio import create_async_engine

from consuly.adapters.db.database import PostgresDatabase
from consuly.adapters.workflows.runner import Runner
from consuly.application.collaboration import Collaboration
from consuly.application.ports import NO_IMAGES, CallLimit, Picture, Reply, Tool, ToolRequest
from consuly.application.run import (
    Crew,
    Plan,
    PlannedTask,
    ReviewResult,
    Run,
    WorkResult,
)
from consuly.domain.events import ModelUsage
from consuly.domain.models import Agent, Budget, Role
from consuly.domain.redaction import Redactor
from team import PERSON, SECRET, Team, objective

type Script = Callable[[str, type, dict[str, Any]], Awaitable[object]]
"""Gets the model alias, the wanted answer and the prompt. Returns the answer, or raises."""


async def default_script(model: str, answer: type, context: dict[str, Any]) -> object:
    if answer is Plan:
        return Plan((PlannedTask("A", "do A"), PlannedTask("B", "do B", (0,))))
    if answer is WorkResult:
        return WorkResult(True, f"{context['your_task']['title']} by {model}")
    return ReviewResult(True, "complete")


@dataclass
class ScriptedModels:
    script: Script = default_script
    calls: list[tuple[str, str]] = field(default_factory=list)
    aliases: Sequence[str] = ("plan-model", "model-1", "model-2", "review-model")
    max_parallel: int = 1000
    seeing: Sequence[str] = ()
    seen: list[Mapping[str, Picture]] = field(default_factory=list)
    """The images of each call."""
    slots: dict[str, asyncio.Semaphore] = field(default_factory=dict)

    def sees_images(self, model: str) -> bool:
        return model in self.seeing

    def slot(self, model: str) -> AbstractAsyncContextManager[None]:
        return self.slots.setdefault(model, asyncio.Semaphore(self.max_parallel))

    def limit[T](
        self,
        model: str,
        *,
        instructions: str,
        prompt: str,
        answer: type[T],
        tools: Sequence[Tool] = (),
        images: Mapping[str, Picture] = NO_IMAGES,
    ) -> CallLimit:
        return CallLimit(100, Decimal("0.01"), 120)

    async def ask[T](
        self,
        model: str,
        *,
        instructions: str,
        prompt: str,
        answer: type[T],
        tools: Sequence[Tool] = (),
        images: Mapping[str, Picture] = NO_IMAGES,
    ) -> Reply[T]:
        self.calls.append((model, answer.__name__))
        self.seen.append(images)
        value = await self.script(model, answer, json.loads(prompt))
        usage = ModelUsage("test", model, 10, 5, Decimal("0.001"))
        if isinstance(value, ToolRequest):
            assert value.tool in {tool.name for tool in tools}
            return Reply(None, usage, request=value)
        assert value is None or isinstance(value, answer)
        return Reply(value, usage)


@dataclass
class CrewTeam(Team):
    runner: Runner = field(kw_only=True)
    models: ScriptedModels = field(kw_only=True)
    crew: Crew = field(kw_only=True)

    async def start(self) -> None:
        await self.runner.start(PERSON, self.objective.id, self.crew)


@asynccontextmanager
async def crew_team(
    url: str,
    models: ScriptedModels,
    budget: Budget | None = None,
    workers: Sequence[str] = ("model-1", "model-2"),
    tools: Sequence[Tool] = (),
) -> AsyncIterator[CrewTeam]:
    engine = create_async_engine(url)
    redactor = Redactor([SECRET])
    database = PostgresDatabase(engine, redactor)
    work = Collaboration(database, redactor)
    runner = Runner(Run(database, work, models, tools, retry_seconds=0.02), url)
    planner = Agent(uuid4(), "planner", Role.PLANNER, "plan-model")
    names = frozenset(tool.name for tool in tools)
    crew = [Agent(uuid4(), n, Role.WORKER, n, names) for n in workers]
    reviewer = Agent(uuid4(), "reviewer", Role.REVIEWER, "review-model")
    goal = objective()
    team = CrewTeam(
        engine,
        database,
        work,
        planner,
        crew[0],
        reviewer,
        replace(goal, budget=budget) if budget else goal,
        runner=runner,
        models=models,
        crew=Crew(planner.id, tuple(w.id for w in crew), reviewer.id),
    )
    await runner.open()
    try:
        for member in (planner, *crew, reviewer):
            await work.register_agent(PERSON, member)
        await work.define_objective(PERSON, team.objective)
        yield team
    finally:
        await runner.close()
        await engine.dispose()


def run_crew(
    urls: tuple[str, str],
    test: Callable[[CrewTeam], Awaitable[None]],
    script: Script = default_script,
    budget: Budget | None = None,
    workers: Sequence[str] = ("model-1", "model-2"),
    seconds: float = 30,
    tools: Sequence[Tool] = (),
) -> None:
    async def main() -> None:
        async with (
            asyncio.timeout(seconds),
            crew_team(urls[1], ScriptedModels(script), budget, workers, tools) as team,
        ):
            await test(team)

    asyncio.run(main())
