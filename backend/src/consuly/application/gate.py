"""The only way for an agent to act: check, reserve and record, then settle."""

from contextlib import suppress
from decimal import Decimal
from uuid import UUID

from consuly.application.ports import Database, Transaction, joined
from consuly.domain.control import (
    EVERYTHING,
    Action,
    ActionRefused,
    Amount,
    BudgetExceeded,
    NotAllowed,
    Paused,
    Scope,
    Target,
    check_budget,
    check_controls,
)
from consuly.domain.events import Actor, ActorKind, ModelUsage, NewEvent
from consuly.domain.models import Agent, DomainError, Objective, Unknown
from consuly.domain.redaction import Json


class Gate:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def start(self, action: Action) -> None:
        """Returns only if the action may run now. Otherwise raises ActionRefused.

        Permission and budget refusals are recorded. A pause or stop already has
        its own event, and an agent that waits for a resume or for budget would
        repeat the refusal many times.
        """
        async with self._database.transaction() as tx:
            agent, objective, targets = await self._load(tx, action)
            refusal: ActionRefused | None = None
            # Locked until the end, so no pause can slip in before "started" is saved.
            await tx.controls.lock_for_action()
            check_controls(await tx.controls.read(targets))
            try:
                if action.tool is not None and not agent.may_use(action.tool):
                    raise NotAllowed(f"this agent may not use {action.tool}")
                await _check_approved(tx, action)
                check_budget(objective.budget, await tx.budget.spent(objective.id), action)
            except (NotAllowed, BudgetExceeded) as error:
                refusal = error
                await _log(tx, action, "action.refused", reason=str(error))
            else:
                await tx.budget.reserve(action)
                await _log(
                    tx,
                    action,
                    "action.started",
                    model=agent.model,
                    max_tokens=action.max_tokens,
                    max_seconds=action.max_seconds,
                    max_cost_usd=(
                        None if action.max_cost_usd is None else format(action.max_cost_usd, "f")
                    ),
                )
        if refusal is not None:
            raise refusal

    async def check_not_stopped(self, action: Action) -> None:
        """For work that waits before it starts. A pause does not matter to it."""
        async with self._database.transaction() as tx:
            _, _, targets = await self._load(tx, action)
            with suppress(Paused):
                check_controls(await tx.controls.read(targets))

    async def finish(
        self,
        action: Action,
        *,
        seconds: int,
        usage: ModelUsage | None = None,
        error: str | None = None,
        charged: bool = True,
        tx: Transaction | None = None,
    ) -> None:
        """Replace the reservation with real use. Allowed during a pause or after a stop.

        Whatever is unknown keeps counting as reserved, so a failed call that may
        have been charged does not free its budget. `charged=False` says that the
        provider surely did no work, for example because it refused the request.
        """
        tokens = None
        if usage and usage.input_tokens is not None and usage.output_tokens is not None:
            tokens = usage.input_tokens + usage.output_tokens
        amount = Amount(tokens, usage.cost_usd if usage else None, seconds)
        if not charged:
            amount = Amount(0, Decimal(0), seconds)
        async with joined(self._database, tx) as tx:
            if not await tx.budget.settle(action.id, amount):
                raise DomainError("this action is not running")
            if error is None:
                await _log(tx, action, "action.finished", usage=usage, seconds=seconds)
            else:
                await _log(
                    tx,
                    action,
                    "action.failed",
                    usage=usage,
                    seconds=seconds,
                    error=error,
                    charged=charged,
                )

    async def _load(self, tx: Transaction, action: Action) -> tuple[Agent, Objective, list[Target]]:
        agent = await tx.records.agent(action.agent_id)
        objective = await tx.records.objective(action.objective_id)
        if agent is None or objective is None:
            raise Unknown("unknown agent or objective")
        targets = [
            EVERYTHING,
            Target(Scope.OBJECTIVE, str(objective.id)),
            Target(Scope.AGENT, str(agent.id)),
        ]
        if action.tool is not None:
            targets.append(Target(Scope.TOOL, action.tool))
        if action.attempt_id is not None:
            attempt = await tx.records.attempt(action.attempt_id)
            if attempt is None:
                raise Unknown("unknown attempt")
            task = await tx.records.task(attempt.task_id)
            if task is None:
                raise Unknown("unknown task")
            if attempt.agent_id != agent.id or task.objective_id != objective.id:
                raise DomainError("this attempt belongs to another agent or objective")
            targets.append(Target(Scope.TASK, str(task.id)))
        return agent, objective, targets


async def _check_approved(tx: Transaction, action: Action) -> None:
    """A tool action must carry out exactly one stored call that was approved."""
    if action.call_id is None:
        return
    call = await tx.records.tool_call(action.call_id)
    if call is None or (call.tool, call.attempt_id) != (action.tool, action.attempt_id):
        raise NotAllowed("this is not the call that was asked for")
    decision = await tx.records.tool_decision(call.id)
    if decision is None or not decision.approved:
        raise NotAllowed("this call was not approved")


async def _log(
    tx: Transaction, action: Action, type: str, usage: ModelUsage | None = None, **facts: Json
) -> None:
    attempt_id: UUID | None = action.attempt_id
    payload: dict[str, Json] = {
        **facts,
        "id": str(action.id),
        "tool": action.tool,
        "attempt_id": None if attempt_id is None else str(attempt_id),
    }
    if action.call_id is not None:
        payload["call_id"] = str(action.call_id)
    actor = Actor(ActorKind.AGENT, str(action.agent_id))
    await tx.ledger.append(NewEvent(action.objective_id, actor, type, payload, usage))
