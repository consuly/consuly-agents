"""The code tool and its runner. Real, except that a local process stands in for the VM.

What a VM keeps in is tested by deploy/sandbox/test_host.py, on a computer that has the sandbox.
"""

import asyncio
import importlib.util
import json
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from consuly.adapters.tools.code import (
    MAX_FILES_BYTES,
    MAX_STORED_BYTES,
    MAX_STORED_FILES,
    Code,
)
from consuly.adapters.tools.config import CodeModule, Mode, load_tools
from consuly.adapters.tools.modules import build_tools
from consuly.application.ports import ToolOutput, ToolRequest
from consuly.application.queries import Queries
from consuly.application.run import Outcome, Plan, PlannedTask, WorkResult
from consuly.domain.models import Unknown
from crew import CrewTeam, default_script, run_crew
from team import SECRET

RUNNER = Path(__file__).parents[2] / "deploy/sandbox/runner.py"


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The runner's module, with a server that listens on `runner.SOCKET`."""
    spec = importlib.util.spec_from_file_location("runner", RUNNER)
    assert spec
    assert spec.loader
    module: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Not tmp_path: the name of a socket can have about 100 characters.
    with tempfile.TemporaryDirectory(prefix="consuly-") as folder:
        module.SOCKET = Path(folder) / "runner.sock"
        module.VMS = Path(folder) / "vms"
        module.VMS.mkdir()
        fake = Path(__file__).with_name("fake_nerdctl.py")
        module.NERDCTL = [sys.executable, str(fake), str(module.VMS)]
        with module.Server(module.SOCKET) as server:
            module.PLACES = server.places
            thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            yield module
            # Wait until every VM is removed. Without its folder, the runner cannot see that they
            # are gone, and then it ends this process.
            for _ in range(module.MAX_PARALLEL):
                assert server.places.acquire(timeout=10)
            server.shutdown()


def tool(runner: Any, **limits: Any) -> Code:
    return Code(CodeModule(mode=Mode.AUTOMATIC, socket=runner.SOCKET, **limits))


def program(command: str, **files: str) -> dict[str, Any]:
    return {"command": command, "files": [{"path": p, "text": t} for p, t in files.items()]}


def use(code: Code, arguments: dict[str, Any]) -> ToolOutput:
    assert code.check(arguments) is None
    return asyncio.run(code.run(arguments, uuid4()))


def test_it_writes_the_files_and_shows_what_happened(runner: Any) -> None:
    code = tool(runner)
    files = {"src/a.py": "print('é', 6 * 7)", "b.txt": "B"}
    output = use(code, program("python3 src/a.py; cat b.txt", **files))
    assert output == ToolOutput(True, "Exit code 0\n\nstdout:\né 42\nB", files)
    output = use(code, program("echo broken >&2; exit 3"))
    assert output == ToolOutput(False, "Exit code 3\n\nstderr:\nbroken\n")
    assert use(code, program("ls")).text == "Exit code 0"  # Nothing was kept.
    assert list(runner.VMS.iterdir()) == []


@pytest.mark.parametrize(
    "command", ["false; echo hidden", "false | tail -1", "(exit 1)\necho hidden"]
)
def test_a_failure_cannot_be_hidden_by_accident(runner: Any, command: str) -> None:
    output = use(tool(runner), program(command))
    assert output == ToolOutput(False, "Exit code 1")
    assert use(tool(runner), program(f"{{ {command}\n}} || true; echo on")).succeeded


def test_a_command_ends_at_its_time_limit(runner: Any) -> None:
    begun = time.monotonic()
    command = "echo started; (setsid sleep 30 &); sleep 30"
    output = use(tool(runner, timeout_seconds=1), program(command))
    assert output == ToolOutput(
        False, "Stopped after 1 seconds, before it ended.\n\nstdout:\nstarted\n"
    )
    assert time.monotonic() - begun < 10


def test_a_vm_that_does_not_answer_is_removed(runner: Any) -> None:
    runner.START_SECONDS = 1
    # Stops the program that should have kept the time.
    output = use(tool(runner, timeout_seconds=1), program("kill -STOP $PPID; sleep 30"))
    assert output == ToolOutput(False, "no result: the sandbox did not answer in time")
    assert list(runner.VMS.iterdir()) == []


def test_a_flood_from_the_vm_ends_it(runner: Any) -> None:
    # Writes to the output of the program that answers, not to its own.
    output = use(tool(runner), program("cat /dev/zero > /proc/$PPID/fd/1"))
    assert output == ToolOutput(False, "no result: the sandbox answered too much")
    assert list(runner.VMS.iterdir()) == []


def test_a_vm_that_cannot_be_removed_is_killed(
    runner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.REMOVE_SECONDS = 1
    stuck = runner.VMS.with_name("stuck")
    stuck.touch()
    (runner.VMS / "run-old").write_text("999999999")
    killed = []

    def kill(id: str) -> None:
        killed.append(id)
        stuck.unlink()

    monkeypatch.setattr(runner, "kill", kill)
    runner.sweep()
    assert killed == ["run-old-id"]
    assert list(runner.VMS.iterdir()) == []


def test_long_output_keeps_its_start_and_end(runner: Any) -> None:
    code = tool(runner, max_output_bytes=100)
    output = use(code, program("echo first; seq 100000; echo last; echo why >&2"))
    assert "first" in output.text
    assert "last" in output.text
    assert "stderr:\nwhy" in output.text
    assert "bytes left out" in output.text
    assert len(output.text) < 250


def forged(**changes: object) -> str:
    answer = {"exit_code": 0, "stdout": "", "stderr": "", "files": [], "left_out": 0}
    return json.dumps(answer | changes)


@pytest.mark.parametrize(
    ("written", "why"),
    [
        ("not json", "no valid answer"),
        (forged(exit_code="0"), "no valid answer"),
        (forged(stdout={}), "no valid answer"),
        (forged(files=[{"path": "a"}]), "no valid answer"),
        (forged(files=[{"path": "a", "text": 1}]), "no valid answer"),
        (forged(left_out="1"), "no valid answer"),
        ("[" * 100_000, "no valid answer"),
        ("x" * 100_000, "answered too much"),
    ],
)
def test_agent_code_can_forge_only_its_own_result(
    runner: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, written: str, why: str
) -> None:
    """It shares the VM with the program that answers, so the answer can be anything."""
    monkeypatch.setattr(runner, "MAX_RESULT", 100_000 - 1 if written[0] == "x" else 200_000)
    (tmp_path / "answer").write_text(written)
    (tmp_path / "vm.py").write_text(
        "import pathlib, sys\n"
        "if sys.argv[1] == 'run':\n"
        "    sys.stdin.read()\n"
        "    print(pathlib.Path(__file__).with_name('answer').read_text())\n"
    )
    monkeypatch.setattr(runner, "NERDCTL", [sys.executable, str(tmp_path / "vm.py")])
    output = use(tool(runner), program("true"))
    assert not output.succeeded
    assert why in output.text


@pytest.mark.parametrize(
    "files",
    [
        {"../a": ""},
        {"/etc/passwd": ""},
        {"a": "", "a/b": ""},
        {"a": "\ud800"},
        {"a": "x" * (MAX_STORED_BYTES + 1)},
        {str(n): "" for n in range(MAX_STORED_FILES + 1)},
    ],
)
def test_forged_files_are_not_stored(
    runner: Any, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]
) -> None:
    answer = json.loads(forged(files=[{"path": p, "text": t} for p, t in files.items()]))
    monkeypatch.setattr(runner, "run", lambda *_: answer)
    output = use(tool(runner), program("true"))
    assert output.files == {}


def test_the_small_text_files_are_kept(runner: Any) -> None:
    command = (
        "mkdir -p src .git node_modules/x; echo new > src/b.txt; echo x > .git/config;"
        "echo x > node_modules/x/a.js; printf 'a\\0b' > nul; printf '\\xff' > latin;"
        "head -c 2000000 /dev/zero | tr '\\0' x > large; ln -s /etc/passwd link; mkfifo pipe;"
        "rm gone; echo changed > a.txt; exit 1"
    )
    output = use(tool(runner), program(command, **{"a.txt": "old", "gone": ""}))
    assert not output.succeeded  # Kept all the same, so that an agent can correct them.
    assert output.files == {"a.txt": "changed\n", "src/b.txt": "new\n"}
    assert "5 files were not stored" in output.text


def test_code_starts_from_stored_files(runner: Any) -> None:
    given = {**program("cat a b", b="new"), "start_from": {"a": "old a ", "b": "old b"}}
    output = asyncio.run(tool(runner).run(given, uuid4()))
    assert output == ToolOutput(
        True, "Exit code 0\n\nstdout:\nold a new", {"a": "old a ", "b": "new"}
    )
    given = {**program("true", **{"a/b": ""}), "start_from": {"a": ""}}
    output = asyncio.run(tool(runner).run(given, uuid4()))
    assert "both a file and a folder" in output.text


def test_the_vm_is_removed_when_the_app_goes_away(runner: Any) -> None:
    async def scenario() -> None:
        running = asyncio.create_task(tool(runner).run(program("sleep 30"), uuid4()))
        while not list(runner.VMS.iterdir()):  # noqa: ASYNC110
            await asyncio.sleep(0.02)
        running.cancel()
        while list(runner.VMS.iterdir()):  # noqa: ASYNC110
            await asyncio.sleep(0.02)

    asyncio.run(asyncio.wait_for(scenario(), 10))


def test_without_a_sandbox_or_a_free_place_nothing_runs(runner: Any, tmp_path: Path) -> None:
    for _ in range(runner.MAX_PARALLEL):
        assert runner.PLACES.acquire(blocking=False)
    output = use(tool(runner), program("true"))
    assert output == ToolOutput(False, "no result: every place in the sandbox is taken")
    runner.PLACES.release(runner.MAX_PARALLEL)
    lost = Code(CodeModule(mode=Mode.AUTOMATIC, socket=tmp_path / "none.sock"))
    assert use(lost, program("true")).text == "it did not run: the sandbox is not available"


def test_a_lost_runner_is_reported(tmp_path: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="consuly-") as folder:
        path = Path(folder) / "s"
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(path))
            server.listen()

            def hang_up() -> None:
                connection, _ = server.accept()
                connection.recv(10)
                connection.close()

            threading.Thread(target=hang_up, daemon=True).start()
            output = use(Code(CodeModule(mode=Mode.AUTOMATIC, socket=path)), program("true"))
    assert not output.succeeded
    assert output.text.startswith("the sandbox was lost")


@pytest.mark.parametrize(
    ("paths", "why"),
    [
        (["/etc/passwd"], "plain"),
        (["../a"], "plain"),
        (["a/../../b"], "plain"),
        (["a//b"], "plain"),
        (["."], "plain"),
        ([""], "plain"),
        (["a\nb"], "plain"),
        (["a", "a"], "same path"),
        (["a", "a/b"], "file and a folder"),
    ],
)
def test_bad_paths_are_refused(paths: list[str], why: str) -> None:
    code = Code(CodeModule(mode=Mode.AUTOMATIC))
    problem = code.check({"command": "true", "files": [{"path": p, "text": ""} for p in paths]})
    assert why in str(problem)


def test_too_much_or_invalid_text_is_refused() -> None:
    code = Code(CodeModule(mode=Mode.AUTOMATIC))
    assert "at most" in str(code.check(program("true", a="x" * (MAX_FILES_BYTES + 1))))
    assert "valid text" in str(code.check(program("true", a="\ud800")))
    assert code.check(program("true", a="x" * MAX_FILES_BYTES)) is None


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"seconds": 301}, 400),
        ({"seconds": True}, 400),
        ({"command": ["a"]}, 400),
        ({"files": [{"path": "a"}]}, 400),
        ({"files": None}, 400),
        ({"archives": [{"name": "a-1-py3-none-any.whl", "bytes": 1}]}, 400),
        ({"archives": [{"name": "../a.whl", "bytes": 0}]}, 400),
        ({"archives": [{"name": "a.whl", "bytes": -1}, {"name": "b.whl", "bytes": 1}]}, 400),
        ({"command": "x" * 110_000_001}, 413),
    ],
)
def test_the_runner_does_not_trust_its_caller(
    runner: Any, change: dict[str, Any], status: int
) -> None:
    request = {"files": [], "command": "true", "seconds": 5, "image": "ignored", **change}
    transport = httpx.HTTPTransport(uds=str(runner.SOCKET))
    with httpx.Client(transport=transport) as client:
        assert client.get("http://sandbox/run").status_code == 501
        assert client.post("http://sandbox/other", json=request).status_code == 400
        try:
            answered = client.post("http://sandbox/run", json=request).status_code
        except httpx.WriteError:  # It hung up before everything was sent.
            assert status == 413
        else:
            assert answered == status


def test_the_runner_starts_only_with_real_isolation(
    runner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(runner.Failed, match="own kernel"):
        runner.check_isolation()  # The stand-in shares our kernel, as an ordinary container does.

    def sees(stdout: str) -> None:
        answer = {"exit_code": 0, "stdout": stdout, "stderr": ""}
        monkeypatch.setattr(runner, "run", lambda request: answer)

    sees("6.0-guest\neth0\nlo\n")
    with pytest.raises(runner.Failed, match="network"):
        runner.check_isolation()
    sees("6.0-guest\nlo\n")
    runner.check_isolation()
    flags = " ".join(runner.FLAGS)
    for needed in ("kata", "--network=none", "--read-only", "--cap-drop=ALL", "nproc="):
        assert needed in flags


def test_leftovers_are_removed_at_the_start(runner: Any) -> None:
    (runner.VMS / "run-old").write_text("999999999")
    runner.sweep()
    assert list(runner.VMS.iterdir()) == []


def test_the_admin_decides_whether_code_runs(tmp_path: Path) -> None:
    file = tmp_path / "tools.toml"
    file.write_text('[code]\nmode = "off"')
    assert build_tools(load_tools(file), {}) == []
    file.write_text('[code]\nmode = "approval"\ntimeout_seconds = 90')
    [code] = build_tools(load_tools(file), {})
    assert code.needs_approval
    assert code.max_seconds > 90
    assert "90 seconds" in code.description
    assert "first failure" in code.description
    for wrong in ("timeout_seconds = 301", "max_output_bytes = 1000000", 'image = "other"'):
        file.write_text(f'[code]\nmode = "approval"\n{wrong}')
        with pytest.raises(ValidationError):
            load_tools(file)


@pytest.mark.db
def test_a_worker_runs_code_and_uses_the_result(
    runner: Any, database_urls: tuple[str, str]
) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is Plan:
            return Plan((PlannedTask("A", "do A"),))
        if answer is not WorkResult:
            return await default_script(model, answer, context)
        if done := context.get("your_tool_uses"):
            return WorkResult(True, json.dumps(done))
        return ToolRequest("code", program("python3 a.py", **{"a.py": "print(6 * 7)"}))

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        async with team.database.transaction() as tx:
            history = await tx.records.history(team.objective.id)
        [seen] = json.loads(history.reports[0].summary)
        assert seen["text"] == "Exit code 0\n\nstdout:\n42\n"
        assert [use.status for use in history.tool_uses] == ["succeeded"]
        assert "print" not in str(await team.events())  # Content stays in the records.
        assert (await Queries(team.database).verify(team.objective.id)).valid

    run_crew(database_urls, scenario, script, tools=[tool(runner)])


@pytest.mark.db
def test_a_worker_goes_on_from_the_files_of_another(
    runner: Any, database_urls: tuple[str, str]
) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is not WorkResult:
            return await default_script(model, answer, context)
        if done := context.get("your_tool_uses"):
            return WorkResult(True, done[-1]["text"])
        if context["your_task"]["title"] == "A":
            return ToolRequest("code", program(f"echo 'print(6 * 7)  # {SECRET}' > a.py"))
        [stored] = [r["stored_files"] for r in context["results_for_your_task"]]
        [(id, paths)] = stored.items()
        assert paths == ["a.py"]
        return ToolRequest("code", {**program("python3 a.py"), "start_from": [id]})

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        queries = Queries(team.database)
        async with team.database.transaction() as tx:
            history = await tx.records.history(team.objective.id)
        assert history.reports[1].summary == "Exit code 0\n\nstdout:\n42\n"
        first, second = history.tool_uses
        files = {"a.py": "print(6 * 7)  # [redacted]\n"}
        for one in (first, second):
            assert await queries.stored_files(team.objective.id, one.call_id) == files
        with pytest.raises(Unknown):  # Another objective cannot reach them.
            await queries.stored_files(uuid4(), first.call_id)
        events = [e for e in await team.events() if e.type == "files.stored"]
        assert [e.payload["count"] for e in events] == [1, 1]
        assert "a.py" not in str(events)
        assert (await queries.verify(team.objective.id)).valid

    run_crew(database_urls, scenario, script, tools=[tool(runner)])


@pytest.mark.db
@pytest.mark.parametrize("wrong", ["nonsense", str(uuid4())])
def test_unknown_files_are_refused_before_anybody_is_asked(
    runner: Any, database_urls: tuple[str, str], wrong: str
) -> None:
    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is not WorkResult:
            return await default_script(model, answer, context)
        if done := context.get("your_tool_uses"):
            return WorkResult(True, f"{done[-1]['outcome']}: {done[-1]['text']}")
        return ToolRequest("code", {**program("true"), "start_from": [wrong]})

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        async with team.database.transaction() as tx:
            history = await tx.records.history(team.objective.id)
        assert history.reports[0].summary.startswith("refused: 'start_from' names")

    code = Code(CodeModule(mode=Mode.APPROVAL, socket=runner.SOCKET))
    run_crew(database_urls, scenario, script, tools=[code])
