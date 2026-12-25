"""How people and agents add to the shared record.

Every method saves one record and its event in one transaction. Callers pass
identifiers; roles are read from storage, so an agent cannot claim another one.
"""

from uuid import UUID

from consuly.application.ports import Database, Records, Transaction
from consuly.domain.events import SYSTEM_CHAIN, Actor, ActorKind, NewEvent
from consuly.domain.models import (
    Agent,
    Attempt,
    DomainError,
    Finding,
    FindingStatus,
    Objective,
    Report,
    Role,
    Task,
)
from consuly.domain.records import fingerprint, redacted
from consuly.domain.redaction import Json, Redactor


class Collaboration:
    def __init__(self, database: Database, redactor: Redactor) -> None:
        self._database = database
        self._redactor = redactor

    async def define_objective(self, person: Actor, objective: Objective) -> None:
        _require_person(person)
        if objective.id == SYSTEM_CHAIN:
            raise DomainError("this identifier is reserved")
        objective = redacted(objective, self._redactor)
        async with self._database.transaction() as tx:
            await tx.records.add(objective)
            await _log(tx, objective.id, person, "objective.defined", objective)

    async def register_agent(self, person: Actor, agent: Agent) -> None:
        _require_person(person)
        agent = redacted(agent, self._redactor)
        async with self._database.transaction() as tx:
            await tx.records.add(agent)
            await _log(
                tx,
                SYSTEM_CHAIN,
                person,
                "agent.registered",
                agent,
                role=agent.role.value,
                model=agent.model,
                allowed_tools=sorted(agent.allowed_tools),
            )

    async def create_task(self, task: Task) -> None:
        task = redacted(task, self._redactor)
        async with self._database.transaction() as tx:
            planner = await _agent(tx.records, task.created_by)
            planner.require(Role.PLANNER)
            if await tx.records.objective(task.objective_id) is None:
                raise DomainError("unknown objective")
            for id in task.depends_on:
                if (await _task(tx.records, id)).objective_id != task.objective_id:
                    raise DomainError("a task cannot depend on another objective's task")
            await tx.records.add(task)
            await _log(
                tx,
                task.objective_id,
                _actor(planner),
                "task.created",
                task,
                depends_on=sorted(str(id) for id in task.depends_on),
            )

    async def start_attempt(self, attempt: Attempt) -> None:
        attempt = redacted(attempt, self._redactor)
        async with self._database.transaction() as tx:
            worker = await _agent(tx.records, attempt.agent_id)
            worker.require(Role.WORKER)
            task = await _task(tx.records, attempt.task_id)
            await tx.records.add(attempt)
            await _log(
                tx,
                task.objective_id,
                _actor(worker),
                "attempt.started",
                attempt,
                task_id=str(task.id),
                model=worker.model,
            )

    async def add_report(self, agent_id: UUID, report: Report) -> None:
        report = redacted(report, self._redactor)
        async with self._database.transaction() as tx:
            agent = await _agent(tx.records, agent_id)
            attempt = await tx.records.attempt(report.attempt_id)
            if attempt is None:
                raise DomainError("unknown attempt")
            if attempt.agent_id != agent.id:
                raise DomainError("an agent can only report on its own attempt")
            if any(r.kind.is_final for r in await tx.records.reports(attempt.id)):
                raise DomainError("this attempt already ended")
            task = await _task(tx.records, attempt.task_id)
            await tx.records.add(report)
            await _log(
                tx,
                task.objective_id,
                _actor(agent),
                "report.added",
                report,
                attempt_id=str(attempt.id),
                kind=report.kind.value,
            )

    async def propose_finding(self, finding: Finding) -> None:
        if finding.status is not FindingStatus.PROPOSED or finding.reviewed_by is not None:
            raise DomainError("a new finding cannot be reviewed already")
        finding = redacted(finding, self._redactor)
        async with self._database.transaction() as tx:
            author = await _agent(tx.records, finding.author_id)
            if await tx.records.objective(finding.objective_id) is None:
                raise DomainError("unknown objective")
            await tx.records.add(finding)
            await _log(tx, finding.objective_id, _actor(author), "finding.proposed", finding)

    async def review_finding(
        self, reviewer_id: UUID, finding_id: UUID, *, confirmed: bool
    ) -> Finding:
        async with self._database.transaction() as tx:
            reviewer = await _agent(tx.records, reviewer_id)
            reviewer.require(Role.REVIEWER)
            finding = await tx.records.finding(finding_id, lock=True)
            if finding is None:
                raise DomainError("unknown finding")
            reviewed = finding.review(reviewer, confirmed=confirmed)
            await tx.records.save_review(reviewed)
            await _log(
                tx,
                reviewed.objective_id,
                _actor(reviewer),
                f"finding.{reviewed.status.value}",
                reviewed,
            )
        return reviewed


async def _log(
    tx: Transaction,
    chain: UUID,
    actor: Actor,
    type: str,
    record: Objective | Agent | Task | Attempt | Report | Finding,
    **facts: Json,
) -> None:
    payload = {**facts, "id": str(record.id), "sha256": fingerprint(record)}
    await tx.ledger.append(NewEvent(chain, actor, type, payload))


def _require_person(actor: Actor) -> None:
    if actor.kind is not ActorKind.HUMAN:
        raise DomainError("only a person may do this")


def _actor(agent: Agent) -> Actor:
    return Actor(ActorKind.AGENT, str(agent.id))


async def _agent(records: Records, id: UUID) -> Agent:
    agent = await records.agent(id)
    if agent is None:
        raise DomainError("unknown agent")
    return agent


async def _task(records: Records, id: UUID) -> Task:
    task = await records.task(id)
    if task is None:
        raise DomainError("unknown task")
    return task
