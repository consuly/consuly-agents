import asyncio
import time
from base64 import b64encode
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from consuly.adapters.workflows.runner import Runner
from consuly.api.app import create_app
from consuly.application.ports import Picture, Tool, ToolOutput, ToolRequest
from consuly.application.run import Run, WorkResult
from consuly.settings import Settings
from crew import Script, ScriptedModels, default_script
from tools import FakeTool

pytestmark = pytest.mark.db
PASSWORD = "p" * 40
AUTH = {"Authorization": "Basic " + b64encode(f"ana:{PASSWORD}".encode()).decode()}


@contextmanager
def api(
    urls: tuple[str, str], script: Script = default_script, tools: Sequence[Tool] = ()
) -> Iterator[TestClient]:
    app = create_app(Settings(urls[1], PASSWORD), {}, ScriptedModels(script), tools)
    with TestClient(app, headers=AUTH) as client:
        wait_until(lambda: client.get("/readyz").status_code == 200)
        yield client


def wait_until(check: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 15
    while not check():
        assert time.monotonic() < deadline, "waited too long"
        time.sleep(0.05)


def post(client: TestClient, path: str, body: dict[str, Any], status: int) -> Any:
    response = client.post(path, json=body)
    assert response.status_code == status, response.text
    return response.json() if response.content else None


def prepare(client: TestClient, tools: Sequence[str] = ()) -> tuple[str, dict[str, Any]]:
    """An objective, and the body that runs it."""

    def agent(role: str, model: str) -> str:
        body: dict[str, Any] = {"name": role, "role": role, "model": model}
        if role == "worker":
            body["tools"] = list(tools)
        return str(post(client, "/api/agents", body, 201)["id"])

    crew = {
        "planner": agent("planner", "plan-model"),
        "workers": [agent("worker", "model-1"), agent("worker", "model-2")],
        "reviewer": agent("reviewer", "review-model"),
    }
    objective = {
        "goal": "Reconcile customers",
        "success_criteria": ["No duplicates"],
        "budget": {"max_cost_usd": "1.50", "max_tokens": 10_000, "max_seconds": 600},
    }
    return post(client, "/api/objectives", objective, 201)["id"], crew


def status(client: TestClient, id: str) -> str:
    return str(client.get(f"/api/objectives/{id}").json()["status"])


def test_a_person_can_run_follow_and_verify_an_objective(database_urls: tuple[str, str]) -> None:
    with api(database_urls) as client:
        id, crew = prepare(client)
        url = f"/api/objectives/{id}"
        assert status(client, id) == "not_started"
        post(client, f"{url}/run", crew, 202)
        wait_until(lambda: status(client, id) == "criteria_met")

        details = client.get(url).json()
        assert details["objective"]["budget"]["max_cost_usd"] == "1.50"
        assert details["spent"] == {
            "tokens": 60,
            "cost_usd": "0.004",
            "seconds": 4,
            "cost_is_complete": True,
            "running_tokens": 0,
            "running_cost_usd": "0",
            "running_seconds": 0,
        }
        assert [r["summary"] for r in details["history"]["reports"]] == [
            "A by model-1",
            "B by model-2",
        ]
        summaries = client.get("/api/objectives").json()
        assert [s["status"] for s in summaries if s["objective"]["id"] == id] == ["criteria_met"]

        events: list[dict[str, Any]] = []
        while page := client.get(f"{url}/events", params={"after": len(events), "limit": 5}).json():
            assert len(page) <= 5
            events += page
        assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
        assert (events[0]["actor_kind"], events[0]["actor"]) == ("human", "ana")
        assert events[-1]["payload"] == {"outcome": "criteria_met"}

        check = client.get(f"{url}/verification").json()
        assert check == {
            "valid": True,
            "events": len(events),
            "head": events[-1]["hash"],
            "problems": [],
        }
        old_head = {"expected_head": events[-2]["hash"]}
        assert client.get(f"{url}/verification", params=old_head).json()["valid"] is False
        assert client.get("/api/system/verification").json()["problems"] == []
        assert "agent.registered" in str(client.get("/api/system/events").json())


def test_changes_made_behind_the_app_are_found(database_urls: tuple[str, str]) -> None:
    with api(database_urls) as client:
        id, crew = prepare(client)
        post(client, f"/api/objectives/{id}/run", crew, 202)
        wait_until(lambda: status(client, id) == "criteria_met")
        reports = client.get(f"/api/objectives/{id}").json()["history"]["reports"]
        changed, erased = reports[0]["id"], reports[1]["id"]
        planted = str(uuid4())
        owner = create_engine(database_urls[0])
        with owner.begin() as connection:
            connection.execute(
                text("UPDATE consuly.reports SET summary = 'better' WHERE id = :id"),
                {"id": UUID(changed)},
            )
            connection.execute(
                text("DELETE FROM consuly.reports WHERE id = :id"), {"id": UUID(erased)}
            )
            connection.execute(
                text(
                    "INSERT INTO consuly.reviews (id, objective_id, reviewer_id, criteria_met, "
                    "feedback) VALUES (:id, :objective, :reviewer, true, 'fine')"
                ),
                {
                    "id": UUID(planted),
                    "objective": UUID(id),
                    "reviewer": UUID(crew["reviewer"]),
                },
            )
        owner.dispose()
        check = client.get(f"/api/objectives/{id}/verification").json()
        assert check["valid"] is False
        assert sorted(check["problems"]) == sorted(
            [
                f"report {changed} was changed",
                f"record {erased} is missing",
                f"review {planted} has no event",
            ]
        )


def test_pause_resume_and_stop_over_http(database_urls: tuple[str, str]) -> None:
    calls = []

    async def slow(model: str, answer: type, context: dict[str, Any]) -> object:
        calls.append(answer.__name__)
        if answer is WorkResult:
            await asyncio.sleep(0.3)
        return await default_script(model, answer, context)

    def change(action: str) -> None:
        body = {"action": action, "scope": "objective", "target": id, "reason": "checking"}
        post(client, "/api/controls", body, 204)

    with api(database_urls, slow) as client:
        id, crew = prepare(client)
        post(client, f"/api/objectives/{id}/run", crew, 202)
        wait_until(lambda: "WorkResult" in calls)
        change("pause")
        assert status(client, id) == "paused"
        time.sleep(0.8)
        assert calls == ["Plan", "WorkResult"]
        held = [c for c in client.get("/api/controls").json() if c["target"]["id"] == id]
        assert [(c["state"], c["changed_by"], c["reason"]) for c in held] == [
            ("paused", "ana", "checking")
        ]
        change("resume")
        wait_until(lambda: len(calls) == 3)
        change("stop")
        wait_until(lambda: status(client, id) == "stopped")
        assert len(calls) == 3
        body = {"action": "resume", "scope": "objective", "target": id, "reason": "x"}
        assert post(client, "/api/controls", body, 409) == {"detail": "a stop is final"}


def test_agents_get_only_tools_that_are_switched_on(database_urls: tuple[str, str]) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is WorkResult and "your_tool_uses" not in context:
            return ToolRequest("note", {"text": "hello"})
        return await default_script(model, answer, context)

    with api(database_urls, script, [FakeTool()]) as client:
        assert client.get("/api/tools").json() == [
            {
                "name": "note",
                "description": "Take a note.",
                "needs_approval": False,
                "max_uses": 200,
            }
        ]
        agent = {"name": "x", "role": "worker", "model": "model-1", "tools": ["fetch"]}
        assert "not switched on" in str(post(client, "/api/agents", agent, 409))
        agent = {"name": "x", "role": "planner", "model": "model-1", "tools": ["note"]}
        assert "only workers" in str(post(client, "/api/agents", agent, 409))

        id, crew = prepare(client, ["note"])
        post(client, f"/api/objectives/{id}/run", crew, 202)
        wait_until(lambda: status(client, id) == "criteria_met")
        uses = client.get(f"/api/objectives/{id}").json()["history"]["tool_uses"]
        assert [(u["tool"], u["status"]) for u in uses] == [("note", "succeeded")] * 2
        [use] = client.get(f"/api/attempts/{uses[0]['attempt_id']}/tools").json()
        assert use["call"]["arguments"] == '{"text": "hello"}'
        assert use["decision"]["decided_by"] == "consuly"
        assert use["result"]["text"] == "noted hello"
        assert client.get(f"/api/attempts/{uuid4()}/tools").status_code == 404


def test_a_person_approves_or_refuses_over_http(database_urls: tuple[str, str]) -> None:
    seen: list[dict[str, Any]] = []

    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is WorkResult:
            done = context.get("your_tool_uses", [])
            if len(done) < 2 and context["your_task"]["title"] == "A":
                return ToolRequest("note", {"text": f"<b>{len(done)}</b>"})
            seen.extend(done)
        return await default_script(model, answer, context)

    tool = FakeTool(needs_approval=True)
    with api(database_urls, script, [tool]) as client:

        def waiting() -> list[dict[str, Any]]:
            calls = client.get("/api/approvals").json()
            return [c for c in calls if c["objective_id"] == id]

        id, crew = prepare(client, ["note"])
        post(client, f"/api/objectives/{id}/run", crew, 202)
        wait_until(lambda: len(waiting()) == 1)
        [first] = waiting()
        assert first["agent_id"] in crew["workers"]
        assert first["call"]["arguments"] == '{"text": "<b>0</b>"}'
        time.sleep(0.3)
        assert tool.ran == []
        url = f"/api/approvals/{first['call']['id']}"
        post(client, url, {"approve": True}, 204)
        assert post(client, url, {"approve": False}, 409)["detail"] == "this was already decided"
        wait_until(lambda: waiting() not in ([], [first]))
        [second] = waiting()
        answer = {"approve": False, "reason": "Too long"}
        post(client, f"/api/approvals/{second['call']['id']}", answer, 204)
        wait_until(lambda: status(client, id) == "criteria_met")
        assert tool.ran == ["<b>0</b>"]
        assert [(u["outcome"], u["text"]) for u in seen] == [
            ("succeeded", "noted <b>0</b>"),
            ("refused", "Too long"),
        ]
        assert waiting() == []
        events = client.get(f"/api/objectives/{id}/events").json()
        decided = [e for e in events if e["type"] in ("tool.approved", "tool.refused")]
        assert [(e["actor_kind"], e["actor"]) for e in decided] == [("human", "ana")] * 2
        assert client.get(f"/api/objectives/{id}/verification").json()["valid"]
        post(client, f"/api/approvals/{uuid4()}", {"approve": True}, 404)


def test_a_person_can_look_at_a_picture(database_urls: tuple[str, str]) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is WorkResult and "your_tool_uses" not in context:
            return ToolRequest("note", {"text": "look"})
        return await default_script(model, answer, context)

    async def look(_: str) -> ToolOutput:
        return ToolOutput(True, "", image=Picture(b"png", 1, 1))

    with api(database_urls, script, [FakeTool(act=look)]) as client:
        id, crew = prepare(client, ["note"])
        post(client, f"/api/objectives/{id}/run", crew, 202)
        wait_until(lambda: status(client, id) == "criteria_met")
        uses = client.get(f"/api/objectives/{id}").json()["history"]["tool_uses"]
        assert [use["has_image"] for use in uses] == [True, True]
        answer = client.get(f"/api/objectives/{id}/images/{uses[0]['call_id']}")
        assert (answer.content, answer.headers["content-type"]) == (b"png", "image/png")
        assert answer.headers["x-content-type-options"] == "nosniff"
        client.headers.pop("Authorization")
        assert client.get(answer.request.url.path).status_code == 401


def test_mistakes_get_a_clear_answer(database_urls: tuple[str, str]) -> None:
    with api(database_urls) as client:
        id, crew = prepare(client)
        missing = f"/api/objectives/{uuid4()}"
        files = f"{missing}/files/{uuid4()}"
        image = f"{missing}/images/{uuid4()}"
        for path in (missing, f"{missing}/events", f"{missing}/verification", files, image):
            assert client.get(path).status_code == 404
        post(client, f"{missing}/run", crew, 404)
        post(client, "/api/agents", {"name": "x", "role": "worker", "model": "nope"}, 409)
        tools = {"name": "x", "role": "worker", "model": "model-1", "allowed_tools": ["shell"]}
        post(client, "/api/agents", tools, 422)
        swapped = crew | {"planner": crew["reviewer"]}
        assert "only a planner" in str(post(client, f"/api/objectives/{id}/run", swapped, 409))
        nowhere = {"action": "pause", "scope": "all", "target": "x", "reason": "x"}
        post(client, "/api/controls", nowhere, 409)
        assert status(client, id) == "not_started"


def test_the_app_recovers_when_the_runner_cannot_start_at_first(
    database_urls: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    failures = ["create", "open"]

    class Fragile(Runner):
        def __init__(self, run: Run, database_url: str) -> None:
            if failures[0] == "create":
                failures.pop(0)
                raise ValueError
            super().__init__(run, database_url)

        async def open(self) -> None:
            if failures[0] == "open":
                failures[0] = "none left"
                raise ValueError
            await super().open()

    monkeypatch.setattr("consuly.api.app.Runner", Fragile)
    monkeypatch.setattr("consuly.api.app.RETRY_SECONDS", 0.05)
    with api(database_urls) as client:
        assert failures == ["none left"]
        id, crew = prepare(client)
        post(client, f"/api/objectives/{id}/run", crew, 202)
        wait_until(lambda: status(client, id) == "criteria_met")


def test_configured_secrets_are_removed_from_input(
    database_urls: tuple[str, str], tmp_path: Path
) -> None:
    key = "a-provider-key-without-known-format"
    models = tmp_path / "models.toml"
    models.write_text('[models.m]\nprovider = "openai"\nmodel = "x"\napi_key_env = "MY_KEY"\n')
    env = {
        "CONSULY_DATABASE_URL": database_urls[1],
        "CONSULY_PASSWORD": PASSWORD,
        "CONSULY_MODELS_FILE": str(models),
        "MY_KEY": key,
    }
    with TestClient(create_app(Settings.from_env(env), env), headers=AUTH) as client:
        assert client.get("/api/models").json() == ["m"]
        objective = {
            "goal": f"use {key} and {PASSWORD}",
            "success_criteria": ["x"],
            "budget": {"max_cost_usd": 0, "max_tokens": 1, "max_seconds": 1},
        }
        id = post(client, "/api/objectives", objective, 201)["id"]
        shown = client.get(f"/api/objectives/{id}").text + client.get("/api/objectives").text
        assert "use [redacted] and [redacted]" in shown
        assert key not in shown
        assert PASSWORD not in shown
