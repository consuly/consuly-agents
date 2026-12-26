"""The API for people. Every route is behind the password (ADR 0006)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from consuly.adapters.workflows.runner import Runner
from consuly.application.collaboration import Collaboration
from consuly.application.controls import Controls
from consuly.application.ports import Tool, ToolUse, WaitingCall
from consuly.application.queries import ObjectiveDetails, ObjectiveSummary, Queries, Verification
from consuly.application.run import MAX_WORKERS, Crew
from consuly.domain.control import Control, Scope, Target
from consuly.domain.events import SYSTEM_CHAIN, Actor, ActorKind, Event
from consuly.domain.models import Agent, Budget, Objective, Role, ToolDecision

router = APIRouter(prefix="/api")

Line = Annotated[str, Field(min_length=1, max_length=200)]
Paragraph = Annotated[str, Field(min_length=1, max_length=20_000)]
Lines = Annotated[list[Paragraph], Field(max_length=50)]
Limit = Annotated[int, Field(gt=0, le=10**12)]


@dataclass(slots=True)
class Services:
    collaboration: Collaboration
    controls: Controls
    queries: Queries
    models: Sequence[str]
    tools: Sequence[Tool] = ()
    """Only those that the tools file switches on."""
    runner: Runner | None = None
    """None until the database is ready."""


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewAgent(Body):
    name: Line
    role: Role
    model: Line
    """An alias from the models file."""
    tools: Annotated[list[Line], Field(max_length=50)] = []
    """Names from `GET /api/tools`. Only for workers."""


class EnabledTool(BaseModel):
    name: str
    description: str
    needs_approval: bool
    max_uses: int


class NewBudget(Body):
    max_cost_usd: Annotated[Decimal, Field(ge=0, le=10**9)]
    max_tokens: Limit
    max_seconds: Limit


class NewObjective(Body):
    goal: Paragraph
    success_criteria: Annotated[Lines, Field(min_length=1)]
    constraints: Lines = []
    budget: NewBudget


class NewRun(Body):
    planner: UUID
    workers: Annotated[list[UUID], Field(min_length=1, max_length=MAX_WORKERS)]
    reviewer: UUID


class ControlAction(StrEnum):
    PAUSE = "pause"
    RESUME = "resume"
    STOP = "stop"


class ControlChange(Body):
    action: ControlAction
    scope: Scope
    target: Annotated[str, Field(max_length=200)] = ""
    """An identifier or a tool name. Leave it out for everything."""
    reason: Annotated[str, Field(min_length=1, max_length=500)]
    """Kept forever in the ledger. Do not put personal data in it."""


class Answer(Body):
    approve: bool
    reason: Annotated[str, Field(max_length=500)] = ""
    """The agent sees it, so it can say what to change."""


class LedgerEvent(BaseModel):
    seq: int
    occurred_at: datetime
    actor_kind: ActorKind
    actor: str
    type: str
    payload: dict[str, Any]
    usage: dict[str, Any] | None
    prev_hash: str
    hash: str


def _services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


def _person(request: Request) -> Actor:
    return Actor(ActorKind.HUMAN, request.state.person)


After = Annotated[int, Query(ge=0)]
"""The last `seq` you have. Ask again with a newer one to follow a run."""
Page = Annotated[int, Query(ge=1, le=1000)]
Head = Annotated[str | None, Query(pattern="^[0-9a-f]{64}$")]


@router.get("/models", operation_id="listModels")
async def list_models(request: Request) -> Sequence[str]:
    return _services(request).models


@router.get("/tools", operation_id="listTools")
async def list_tools(request: Request) -> list[EnabledTool]:
    """What the tools file allows. Change that file to change this list."""
    return [
        EnabledTool(
            name=tool.name,
            description=tool.description,
            needs_approval=tool.needs_approval,
            max_uses=tool.max_uses,
        )
        for tool in _services(request).tools
    ]


@router.get("/attempts/{id}/tools", operation_id="listToolUses")
async def list_tool_uses(request: Request, id: UUID) -> Sequence[ToolUse]:
    """What this attempt asked its tools to do, who allowed it, and what came back."""
    return await _services(request).queries.tool_uses(id)


@router.get("/agents", operation_id="listAgents")
async def list_agents(request: Request) -> Sequence[Agent]:
    return await _services(request).queries.agents()


@router.post("/agents", operation_id="registerAgent", status_code=201)
async def register_agent(request: Request, body: NewAgent) -> Agent:
    services = _services(request)
    if body.model not in services.models:
        raise HTTPException(409, "this model is not in the models file")
    if body.tools and body.role is not Role.WORKER:
        raise HTTPException(409, "only workers can have tools")
    if unknown := set(body.tools) - {tool.name for tool in services.tools}:
        name = min(unknown)
        raise HTTPException(409, f"the tool {name!r} is not switched on in the tools file")
    agent = Agent(uuid4(), body.name, body.role, body.model, frozenset(body.tools))
    return await services.collaboration.register_agent(_person(request), agent)


@router.get("/objectives", operation_id="listObjectives")
async def list_objectives(request: Request) -> Sequence[ObjectiveSummary]:
    return await _services(request).queries.objectives()


@router.post("/objectives", operation_id="defineObjective", status_code=201)
async def define_objective(request: Request, body: NewObjective) -> Objective:
    objective = Objective(
        uuid4(),
        body.goal,
        tuple(body.success_criteria),
        Budget(body.budget.max_cost_usd, body.budget.max_tokens, body.budget.max_seconds),
        tuple(body.constraints),
    )
    return await _services(request).collaboration.define_objective(_person(request), objective)


@router.get("/objectives/{id}", operation_id="getObjective")
async def get_objective(request: Request, id: UUID) -> ObjectiveDetails:
    return await _services(request).queries.objective(id)


@router.post("/objectives/{id}/run", operation_id="runObjective", status_code=202)
async def run_objective(request: Request, id: UUID, body: NewRun) -> None:
    """Starts the agents and returns at once. An objective runs once."""
    runner = _services(request).runner
    if runner is None:
        raise HTTPException(503, "still starting, try again")
    await runner.start(_person(request), id, Crew(body.planner, tuple(body.workers), body.reviewer))


@router.get("/objectives/{id}/events", operation_id="listObjectiveEvents")
async def list_objective_events(
    request: Request, id: UUID, after: After = 0, limit: Page = 200
) -> list[LedgerEvent]:
    return await _events(request, id, after, limit)


@router.get("/objectives/{id}/verification", operation_id="verifyObjective")
async def verify_objective(request: Request, id: UUID, expected_head: Head = None) -> Verification:
    """Whether the events and the records are as they were written."""
    return await _services(request).queries.verify(id, expected_head)


@router.get("/objectives/{id}/files/{call_id}", operation_id="getStoredFiles")
async def get_stored_files(request: Request, id: UUID, call_id: UUID) -> Mapping[str, str]:
    """The files that a tool use left behind, by path. Agents wrote them. A request that waits for
    approval names the uses it would start from in `start_from`."""
    return await _services(request).queries.stored_files(id, call_id)


@router.get(
    "/objectives/{id}/images/{call_id}",
    operation_id="getStoredImage",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
async def get_stored_image(request: Request, id: UUID, call_id: UUID) -> Response:
    """The picture that a tool use made of a page. Agents wrote that page."""
    image = await _services(request).queries.image(id, call_id)
    return Response(image, media_type="image/png")


@router.get("/approvals", operation_id="listApprovals")
async def list_approvals(request: Request) -> Sequence[WaitingCall]:
    """Tool uses that wait for a person, with exactly what would run. Agents wrote them."""
    return await _services(request).queries.waiting_calls()


@router.post("/approvals/{call_id}", operation_id="decideApproval", status_code=204)
async def decide_approval(request: Request, call_id: UUID, body: Answer) -> None:
    """The first answer is final. Without one, a use is refused after a day."""
    person = _person(request)
    reason = body.reason or ("approved" if body.approve else "refused by a person")
    decision = ToolDecision(uuid4(), call_id, body.approve, person.id, reason)
    await _services(request).collaboration.decide_tool_call(person, decision)


@router.get("/system/events", operation_id="listSystemEvents")
async def list_system_events(
    request: Request, after: After = 0, limit: Page = 200
) -> list[LedgerEvent]:
    """Events that belong to no objective: new agents, and controls of agents, tools or all."""
    return await _events(request, SYSTEM_CHAIN, after, limit)


@router.get("/system/verification", operation_id="verifySystem")
async def verify_system(request: Request, expected_head: Head = None) -> Verification:
    return await _services(request).queries.verify(SYSTEM_CHAIN, expected_head)


@router.get("/controls", operation_id="listControls")
async def list_controls(request: Request) -> Sequence[Control]:
    """Everything that is paused or stopped now."""
    return await _services(request).queries.controls()


@router.post("/controls", operation_id="changeControl", status_code=204)
async def change_control(request: Request, body: ControlChange) -> None:
    """When this returns, nothing that it covers can start any more."""
    controls = _services(request).controls
    target = Target(body.scope, body.target)
    change = {
        ControlAction.PAUSE: controls.pause,
        ControlAction.RESUME: controls.resume,
        ControlAction.STOP: controls.stop,
    }[body.action]
    await change(_person(request), target, body.reason)


async def _events(request: Request, chain: UUID, after: int, limit: int) -> list[LedgerEvent]:
    events: Sequence[Event] = await _services(request).queries.events(
        chain, after=after, limit=limit
    )
    return [
        LedgerEvent(
            seq=e.seq,
            occurred_at=e.occurred_at,
            actor_kind=e.actor.kind,
            actor=e.actor.id,
            type=e.type,
            payload=dict(e.payload),
            usage=None if e.usage is None else dict(e.usage),
            prev_hash=e.prev_hash,
            hash=e.hash,
        )
        for e in events
    ]
