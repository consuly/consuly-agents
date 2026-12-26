"""The screenshot tool. Real, except that a small program stands in for Chromium, and a local
process for the VM. deploy/sandbox/test_host.py tests both on a computer that has the sandbox.
"""

import asyncio
import base64
import json
import os
import struct
import sys
import zlib
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from consuly.adapters.tools import screenshot
from consuly.adapters.tools.code import Code
from consuly.adapters.tools.config import CodeModule, Mode, ScreenshotModule, load_tools
from consuly.adapters.tools.modules import build_tools
from consuly.adapters.tools.sandbox import Sandbox
from consuly.adapters.tools.screenshot import Screenshot
from consuly.application.ports import Picture, ToolOutput, ToolRequest
from consuly.application.queries import Queries
from consuly.application.run import (
    MAX_IMAGES,
    MAX_REVIEW_IMAGES,
    Outcome,
    Plan,
    PlannedTask,
    ReviewResult,
    WorkResult,
)
from consuly.domain.models import Unknown
from crew import CrewTeam, ScriptedModels, crew_team, default_script, run_crew
from test_code import program
from test_code import runner as runner
from tools import FakeTool

SCRIPT = Path(__file__).parents[2] / "deploy/sandbox/image/screenshot.py"


def png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    head = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
    rows = zlib.compress(bytes((width + 1) * height))
    return b"\x89PNG\r\n\x1a\n" + head + chunk(b"IDAT", rows) + chunk(b"IEND", b"")


BROWSER = """#!{python}
import base64, os, sys, time, urllib.error, urllib.request
options = dict(a.removeprefix("--").partition("=")[::2] for a in sys.argv[1:-1])
page = urllib.request.urlopen(sys.argv[-1]).read().decode()
try:
    urllib.request.urlopen(sys.argv[-1].rpartition("/")[0] + "/gone.css")
except urllib.error.HTTPError:
    pass
print('[1:INFO:CONSOLE:4] "' + page + '", source: ' + sys.argv[-1] + " (4)", file=sys.stderr)
print("[1:ERROR:other.cc(1)] noise", file=sys.stderr, flush=True)
if "hang" in page:
    time.sleep(60)
if "crash" in page:
    sys.exit(1)
assert options["window-size"] == "400,500"
data = base64.b64decode("{png}")
open(options["screenshot"], "wb").write(data + b"x" * (800_000 if "large" in page else 0))
"""


@pytest.fixture
def camera(runner: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Screenshot:
    browser = tmp_path / "chromium-headless-shell"
    picture = base64.b64encode(png(400, 500)).decode()
    browser.write_text(BROWSER.replace("{python}", sys.executable).replace("{png}", picture))
    browser.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr(screenshot, "SCRIPT", str(SCRIPT))
    return Screenshot(ScreenshotModule(mode=Mode.AUTOMATIC), Sandbox(runner.SOCKET))


def shoot(camera: Screenshot, page: str = "a b/index.html", **files: str) -> ToolOutput:
    given: dict[str, Any] = {"start_from": files, "page": page, "width": 400, "height": 500}
    assert camera.check({**given, "start_from": ["x"]}) is None
    return asyncio.run(camera.run(given, uuid4()))


def test_it_gives_the_picture_and_the_console(camera: Screenshot, runner: Any) -> None:
    # More than one use can leave behind, together with the picture.
    output = shoot(camera, **{"a b/index.html": "Hello", "other.txt": "x" * 900_000})
    assert output == ToolOutput(
        True,
        "A picture of a b/index.html, 400 by 500 pixels.\n\nConsole and missing files:\n"
        'not found: /a%20b/gone.css\n"Hello", source: /a%20b/index.html (4)',
        image=Picture(png(400, 500), 400, 500),
    )
    assert list(runner.VMS.iterdir()) == []


@pytest.mark.parametrize(
    ("page", "why"),
    [
        ("hang", "No picture: the page was not ready after 1 seconds"),
        ("crash", "No picture: the browser broke down"),
        ("large", "No picture: the picture is too large"),
    ],
)
def test_without_a_picture_it_says_why(
    camera: Screenshot, monkeypatch: pytest.MonkeyPatch, page: str, why: str
) -> None:
    monkeypatch.setattr(screenshot, "PAGE_SECONDS", 1 if page == "hang" else 15)
    output = shoot(camera, "p.html", **{"p.html": page})
    assert output.text.startswith(why)
    assert f'"{page}", source: /p.html' in output.text
    assert (output.succeeded, output.image) == (False, None)


def test_a_missing_page_starts_no_vm(camera: Screenshot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Sandbox, "run", None)
    assert "is not in the stored files" in shoot(camera, "b.html", **{"a.html": ""}).text


@pytest.mark.parametrize(
    "files",
    [
        [],
        [{"path": "screenshot.txt", "text": "not base64"}],
        [{"path": "screenshot.txt", "text": ""}],
        [{"path": "screenshot.txt", "text": base64.b64encode(b"<svg>" * 9).decode()}],
        [{"path": "screenshot.txt", "text": base64.b64encode(png(400, 501)).decode()}],
        [{"path": "other", "text": base64.b64encode(png(400, 500)).decode()}],
    ],
)
def test_a_forged_picture_is_refused(
    camera: Screenshot, runner: Any, monkeypatch: pytest.MonkeyPatch, files: list[Any]
) -> None:
    answer = {"exit_code": 0, "stdout": "", "stderr": "", "files": files, "left_out": 0}
    monkeypatch.setattr(runner, "run", lambda *_: answer)
    output = shoot(camera, "p.html", **{"p.html": ""})
    assert output == ToolOutput(False, "No picture: the sandbox gave no valid one")


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"page": "../a.html"}, "plain"),
        ({"page": "/etc/passwd"}, "plain"),
        ({"width": 1920, "height": 3000}, "at most 4000000"),
    ],
)
def test_requests_outside_the_limits_are_refused(change: dict[str, Any], why: str) -> None:
    camera = Screenshot(ScreenshotModule(mode=Mode.AUTOMATIC), Sandbox(Path("none")))
    page: dict[str, Any] = {"start_from": ["x"], "page": "a.html", "width": 1280, "height": 3000}
    assert camera.check(page) is None
    assert why in str(camera.check(page | change))


def test_it_needs_code_and_shares_its_places(tmp_path: Path) -> None:
    file = tmp_path / "tools.toml"
    file.write_text('[screenshot]\nmode = "automatic"')
    assert build_tools(load_tools(file), {}) == []
    file.write_text('[code]\nmode = "automatic"\n[screenshot]\nmode = "approval"')
    code, camera = build_tools(load_tools(file), {})
    assert (code.name, camera.name) == ("code", "screenshot")
    assert (code.needs_approval, camera.needs_approval) == (False, True)
    assert code.slot({}) is camera.slot({})


@pytest.mark.db
def test_a_worker_builds_a_page_and_looks_at_it(
    camera: Screenshot, runner: Any, database_urls: tuple[str, str]
) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is not WorkResult:
            return await default_script(model, answer, context)
        if context["your_task"]["title"] == "B":
            return WorkResult(True, "nothing")
        uses = context.get("your_tool_uses", [])
        if not uses:
            return ToolRequest("code", program("true", **{"p.html": "Hello"}))
        if len(uses) == 1:
            [id] = uses[0]["stored_files"]
            page: dict[str, Any] = {
                "start_from": [id],
                "page": "p.html",
                "width": 400,
                "height": 500,
            }
            return ToolRequest("screenshot", page)
        return WorkResult(True, json.dumps(uses))

    async def scenario(team: CrewTeam) -> None:
        team.models.seeing = ("model-1", "model-2")
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        queries = Queries(team.database)
        async with team.database.transaction() as tx:
            history = await tx.records.history(team.objective.id)
        code, shot = json.loads(history.reports[0].summary)
        assert "picture" not in code
        assert [u.has_image for u in history.tool_uses] == [False, True]
        # Only the question after the picture has it. This reviewer cannot see.
        call = history.tool_uses[1].call_id
        name = f"picture-{str(call)[:8]}"
        assert shot["picture"] == name
        assert [seen for seen in team.models.seen if seen] == [
            {name: Picture(png(400, 500), 400, 500)}
        ]
        assert await queries.image(team.objective.id, call) == png(400, 500)
        for objective, use in ((uuid4(), call), (team.objective.id, history.tool_uses[0].call_id)):
            with pytest.raises(Unknown):
                await queries.image(objective, use)
        [event] = [e for e in await team.events() if e.type == "image.stored"]
        assert event.payload["call_id"] == str(call)
        assert (await queries.verify(team.objective.id)).valid

    code = Code(CodeModule(mode=Mode.AUTOMATIC, socket=runner.SOCKET))
    run_crew(database_urls, scenario, script, tools=[code, camera])


async def picture(text: str) -> ToolOutput:
    return ToolOutput(True, text, image=Picture(png(1, int(text)), 1, int(text)))


async def three_pictures(model: str, answer: type, context: dict[str, Any]) -> object:
    if answer is Plan:
        return Plan((PlannedTask("A", json.dumps(context["worker_tools"])),))
    if answer is not WorkResult:
        return await default_script(model, answer, context)
    uses = context.get("your_tool_uses", [])
    if len(uses) < 3:
        return ToolRequest("note", {"text": str(len(uses) + 1)})
    return WorkResult(True, json.dumps([use["picture"] for use in uses]))


@pytest.mark.db
def test_a_worker_sees_only_its_last_pictures(database_urls: tuple[str, str]) -> None:
    async def scenario(team: CrewTeam) -> None:
        team.models.seeing = ("model-1", "model-2")
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        async with team.database.transaction() as tx:
            history = await tx.records.history(team.objective.id)
        assert json.loads(history.reports[0].summary)[1:] == list(team.models.seen[4])
        heights = [[image.height for image in seen.values()] for seen in team.models.seen]
        assert heights == [[], [], [1], [1, 2], [2, 3], []]
        assert max(map(len, heights)) == MAX_IMAGES
        assert "Only" not in history.tasks[0].instructions

    tool = FakeTool(act=picture, shows_images=True)
    run_crew(database_urls, scenario, three_pictures, tools=[tool])


@pytest.mark.db
def test_the_reviewer_sees_the_newest_pictures_under_the_names_in_the_reports(
    database_urls: tuple[str, str],
) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is Plan:
            return Plan(tuple(PlannedTask(str(n), "", (n - 1,) if n else ()) for n in range(4)))
        if answer is ReviewResult:
            return ReviewResult(True, json.dumps([r.get("pictures") for r in context["reports"]]))
        number, uses = int(context["your_task"]["title"]), context.get("your_tool_uses", [])
        if number == 2 or len(uses) == 2:  # Task 2 takes no picture.
            return WorkResult(True, "done")
        return ToolRequest("note", {"text": str(10 * (number + 1) + len(uses))})

    async def scenario(team: CrewTeam) -> None:
        team.models.seeing = ("model-1", "model-2", "review-model")
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        async with team.database.transaction() as tx:
            history = await tx.records.history(team.objective.id)
        first, second, third, fourth = json.loads(history.reviews[0].feedback)
        assert (len(first), third) == (2, None)
        seen = team.models.seen[-1]
        assert list(seen) == second + fourth
        assert [image.height for image in seen.values()] == [20, 21, 40, 41]
        assert len(seen) == MAX_REVIEW_IMAGES

    run_crew(database_urls, scenario, script, tools=[FakeTool(act=picture, shows_images=True)])


@pytest.mark.db
def test_a_model_that_cannot_see_does_not_get_the_tool(database_urls: tuple[str, str]) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is WorkResult and model == "model-1":
            return WorkResult(False, "I cannot look at it")
        return await three_pictures(model, answer, context)

    async def scenario(team: CrewTeam) -> None:
        team.models.seeing = ("model-2",)
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        async with team.database.transaction() as tx:
            history = await tx.records.history(team.objective.id)
        assert "Only 1 of the 2 workers can use this." in history.tasks[0].instructions
        assert tool.ran == ["1", "2", "3"]

    tool = FakeTool(act=picture, shows_images=True)
    run_crew(database_urls, scenario, script, tools=[tool])


@pytest.mark.db
def test_nobody_hears_of_the_tool_if_no_model_can_see(database_urls: tuple[str, str]) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        assert "worker_tools" not in context
        return await default_script(model, answer, context)

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET

    run_crew(database_urls, scenario, script, tools=[FakeTool(shows_images=True)])


@pytest.mark.db
def test_after_a_restart_the_worker_still_sees_its_picture(
    database_urls: tuple[str, str],
) -> None:
    async def scenario() -> None:
        looking = asyncio.Event()

        async def interrupted(model: str, answer: type, context: dict[str, Any]) -> object:
            if len(context.get("your_tool_uses", [])) == 1:
                looking.set()
                await asyncio.Event().wait()
            return await three_pictures(model, answer, context)

        seeing = ("model-1", "model-2")
        tool = FakeTool(act=picture, shows_images=True)
        first = ScriptedModels(interrupted, seeing=seeing)
        async with crew_team(database_urls[1], first, tools=[tool]) as team:
            await team.start()
            await looking.wait()
        second = ScriptedModels(three_pictures, seeing=seeing)
        async with crew_team(database_urls[1], second, tools=[tool]) as again:
            assert await again.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        assert [[i.height for i in seen.values()] for seen in second.seen] == [
            [1],
            [1, 2],
            [2, 3],
            [],
        ]
        assert tool.ran == ["1", "2", "3"]

    asyncio.run(asyncio.wait_for(scenario(), 30))
