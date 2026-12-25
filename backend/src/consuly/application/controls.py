"""How a person pauses, resumes and stops work.

Give this a database with its own connections. If it shares them with the agents,
a pause waits behind every action that is already queued for a connection.
"""

from uuid import UUID

from consuly.application.ports import Database, Transaction
from consuly.domain.control import EVERYTHING, Control, ControlState, Scope, Target
from consuly.domain.events import SYSTEM_CHAIN, Actor, ActorKind, NewEvent
from consuly.domain.models import DomainError, Unknown
from consuly.domain.redaction import Redactor


class Controls:
    def __init__(self, database: Database, redactor: Redactor) -> None:
        self._database = database
        self._redactor = redactor

    async def pause(self, person: Actor, target: Target, reason: str) -> None:
        await self._change(person, target, ControlState.PAUSED, reason)

    async def resume(self, person: Actor, target: Target, reason: str) -> None:
        await self._change(person, target, ControlState.RUNNING, reason)

    async def stop(self, person: Actor, target: Target, reason: str) -> None:
        """Final. Stopping everything stops each existing objective, so new ones can still run."""
        await self._change(person, target, ControlState.STOPPED, reason)

    async def _change(
        self, person: Actor, target: Target, state: ControlState, reason: str
    ) -> None:
        if person.kind is not ActorKind.HUMAN:
            raise DomainError("only a person may do this")
        reason = self._redactor.text(reason)
        name = self._redactor.text(person.id)
        async with self._database.transaction() as tx:
            chain = await _chain(tx, target)
            # Waits for actions that are starting, and holds back new ones.
            await tx.controls.lock_for_change()
            if target == EVERYTHING and state is ControlState.STOPPED:
                for id in await tx.controls.objectives_not_stopped():
                    objective = Target(Scope.OBJECTIVE, str(id))
                    await tx.controls.save(Control(objective, state, name, reason))
                    await _log(tx, id, person, objective, state, reason)
                await _log(tx, chain, person, target, state, reason)
                return
            [current] = await tx.controls.read([target]) or [
                Control(target, ControlState.RUNNING, "", "")
            ]
            if current.state is state:
                return
            if current.state is ControlState.STOPPED:
                raise DomainError("a stop is final")
            await tx.controls.save(Control(target, state, name, reason))
            await _log(tx, chain, person, target, state, reason)


async def _chain(tx: Transaction, target: Target) -> UUID:
    """The ledger chain for this change. Also refuses a target that does not exist."""
    if target.scope in (Scope.ALL, Scope.TOOL):
        return SYSTEM_CHAIN
    try:
        id = UUID(target.id)
    except ValueError:
        raise DomainError(f"not an identifier for {target.scope}") from None
    if str(id) != target.id:
        raise DomainError("write the identifier in its standard form")
    if target.scope is Scope.OBJECTIVE and await tx.records.objective(id):
        return id
    if target.scope is Scope.TASK and (task := await tx.records.task(id)):
        return task.objective_id
    if target.scope is Scope.AGENT and await tx.records.agent(id):
        return SYSTEM_CHAIN
    raise Unknown(f"unknown {target.scope}")


async def _log(
    tx: Transaction, chain: UUID, person: Actor, target: Target, state: ControlState, reason: str
) -> None:
    verb = "resumed" if state is ControlState.RUNNING else state.value
    payload = {"scope": target.scope.value, "target": target.id, "reason": reason}
    await tx.ledger.append(NewEvent(chain, person, f"control.{verb}", payload))
