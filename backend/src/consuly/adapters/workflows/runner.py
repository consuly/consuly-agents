"""Runs objectives durably with DBOS. The rules are in consuly.application.run."""

import asyncio
from collections.abc import Awaitable
from uuid import UUID

from dbos import DBOS, SetWorkflowID, WorkflowHandleAsync
from dbos import error as dbos_error

from consuly.application.run import MAX_ROUNDS, MAX_TURNS, Crew, ModelFailed, Outcome, Run
from consuly.domain.control import BudgetExceeded, Stopped
from consuly.domain.events import Actor

# DBOS only resumes work of the same version. Change it when the order of steps changes.
WORKFLOW_VERSION = "2"


class StepFailed(Exception):
    """Names the original error's type only, because DBOS stores and logs this."""


async def _safely[T](work: Awaitable[T]) -> T | str:
    """The result, or an Outcome's value if the whole run must end."""
    try:
        return await work
    except Stopped:
        return Outcome.STOPPED.value
    except BudgetExceeded:
        return Outcome.BUDGET_SPENT.value
    except ModelFailed:
        return Outcome.FAILED.value
    except Exception as error:
        name = type(error).__name__
    # Raised outside the handler, so the original is not attached to it.
    raise StepFailed(name)


class Runner:
    """One per process. Open it inside the event loop that the database engine uses."""

    def __init__(self, run: Run, database_url: str) -> None:
        self._run = run
        DBOS(
            config={
                "name": "consuly",
                "system_database_url": database_url,
                "application_version": WORKFLOW_VERSION,
                "run_migrations": False,  # The app role may not change the schema.
            }
        )
        step = DBOS.step(retries_allowed=True, max_attempts=3)

        @step
        async def plan(objective: str, round: int) -> list[list[str]] | str:
            groups = await _safely(run.plan(UUID(objective), round))
            return groups if isinstance(groups, str) else [[str(t) for t in g] for g in groups]

        @step
        async def work(
            objective: str, round: int, task: str, position: int, turn: int
        ) -> bool | str:
            return await _safely(run.work(UUID(objective), round, UUID(task), position, turn))

        @step
        async def review(objective: str, round: int) -> str | None:
            outcome = await _safely(run.review(UUID(objective), round))
            return None if outcome is None else str(outcome)

        @step
        async def end(objective: str, outcome: str) -> None:
            await _safely(run.end(UUID(objective), Outcome(outcome)))

        async def rounds(objective: str, workers: int) -> str:
            position = 0  # Goes on from round to round, so that all workers get their share.
            for round in range(MAX_ROUNDS):
                groups = await plan(objective, round)
                if isinstance(groups, str):
                    return groups
                for group in groups:
                    waiting = list(enumerate(group, position))
                    position += len(group)
                    for turn in range(min(workers, MAX_TURNS)):
                        # All steps of a turn start in a fixed order, as DBOS requires.
                        results = await asyncio.gather(
                            *(work(objective, round, task, n, turn) for n, task in waiting)
                        )
                        for result in results:
                            if isinstance(result, str):
                                return result
                        waiting = [w for w, done in zip(waiting, results, strict=True) if not done]
                outcome = await review(objective, round)
                if outcome is not None:
                    return outcome
            return Outcome.CRITERIA_NOT_MET

        @DBOS.workflow()
        async def run_objective(objective: str, workers: int) -> str:
            try:
                outcome = await rounds(objective, workers)
            except (StepFailed, dbos_error.DBOSMaxStepRetriesExceeded):
                outcome = Outcome.FAILED
            await end(objective, str(outcome))
            return str(outcome)

        self._workflow = run_objective

    async def open(self) -> None:
        """Also resumes the runs that a crash or restart interrupted."""
        DBOS.launch()

    @staticmethod
    async def close() -> None:
        """Also cleans up after a runner that could not be created or opened."""
        await asyncio.to_thread(DBOS.destroy, destroy_registry=True)

    async def start(self, person: Actor, objective_id: UUID, crew: Crew) -> None:
        await self._run.begin(person, objective_id, crew)
        # The identifier makes a second start join the first.
        with SetWorkflowID(str(objective_id)):
            await DBOS.start_workflow_async(self._workflow, str(objective_id), len(crew.workers))

    async def wait(self, objective_id: UUID) -> Outcome:
        handle: WorkflowHandleAsync[str] = await DBOS.retrieve_workflow_async(str(objective_id))
        return Outcome(await handle.get_result())
