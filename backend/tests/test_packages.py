"""Packages for agent code: the tool, the downloader with the real pip, and its way out.

The registry is a small one on this computer. Nothing here reaches PyPI.
"""

import asyncio
import hashlib
import io
import json
import sys
import tempfile
import threading
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import uvicorn
from pydantic import ValidationError

from consuly.adapters.downloads import service
from consuly.adapters.downloads.exit import Exit
from consuly.adapters.downloads.service import Downloader, create_app
from consuly.adapters.tools.code import Code
from consuly.adapters.tools.config import CodeModule, Mode, PackagesModule, load_tools
from consuly.adapters.tools.modules import build_tools
from consuly.adapters.tools.packages import LIST, DownloadFailed, Downloads, Packages
from consuly.application.ports import ToolOutput, ToolRequest
from consuly.application.queries import Queries
from consuly.application.run import Outcome, WorkResult
from crew import CrewTeam, default_script, run_crew
from test_code import program
from test_code import runner as runner

OLD = datetime.now(UTC) - timedelta(days=30)


def wheel(name: str, version: str, needs: Sequence[str] = (), content: str = "") -> bytes:
    info = f"{name}-{version}.dist-info"
    requires = "".join(f"Requires-Dist: {need}\n" for need in needs)
    files = {
        f"{name}.py": content or f"name = '{name} {version}'",
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{requires}",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    files[f"{info}/RECORD"] = "".join(f"{path},,\n" for path in files)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, text in files.items():
            archive.writestr(zipfile.ZipInfo(path, (2020, 1, 1, 0, 0, 0)), text)
    return data.getvalue()


@dataclass
class Registry:
    files: dict[str, tuple[bytes, datetime]] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)
    url: str = ""

    def add(
        self,
        name: str,
        version: str = "1.0",
        needs: Sequence[str] = (),
        content: str = "",
        uploaded: datetime = OLD,
    ) -> None:
        file = f"{name}-{version}-py3-none-any.whl"
        self.files[file] = (wheel(name, version, needs, content), uploaded)

    def answer(self, path: str) -> tuple[str, bytes] | None:
        self.asked.append(path)
        kind, _, name = path.strip("/").partition("/")
        if kind == "files" and name in self.files:
            return "application/octet-stream", self.files[name][0]
        found = [
            {
                "filename": file,
                "url": f"/files/{file}",
                "hashes": {"sha256": hashlib.sha256(data).hexdigest()},
                "upload-time": uploaded.strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            for file, (data, uploaded) in self.files.items()
            if file.split("-")[0].replace("_", "-") == name
        ]
        body = {"meta": {"api-version": "1.1"}, "name": name, "files": found}
        kind = "application/vnd.pypi.simple.v1+json"
        return (kind, json.dumps(body).encode()) if found else None


@pytest.fixture
def registry() -> Iterator[Registry]:
    known = Registry()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            kind, body = known.answer(self.path) or ("text/plain", b"")
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        known.url = f"http://127.0.0.1:{server.server_port}/simple"
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        yield known
        server.shutdown()


@pytest.fixture
def downloader(registry: Registry, tmp_path: Path) -> Downloader:
    cache = tmp_path / "cache"
    cache.mkdir()
    python = getattr(sys, "_base_executable", sys.executable)
    return Downloader(cache, registry.url, (python, "-I", "-m", "pip"))


@pytest.fixture
def downloads(downloader: Downloader) -> Iterator[Downloads]:
    """The downloader behind its socket, as the app sees it."""
    with tempfile.TemporaryDirectory(prefix="consuly-") as folder:
        socket = Path(folder) / "d.sock"
        config = uvicorn.Config(create_app(downloader), uds=str(socket), log_level="error")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run)
        thread.start()
        while not server.started:
            assert thread.is_alive()
        yield Downloads(socket)
        server.should_exit = True
        thread.join(10)


def use(downloads: Downloads, *packages: str, **limits: Any) -> ToolOutput:
    tool = Packages(PackagesModule(mode=Mode.APPROVAL, **limits), downloads)
    arguments = {"packages": list(packages)}
    assert tool.check(arguments) is None
    return asyncio.run(tool.run(arguments, uuid4()))


def test_it_lists_a_package_with_all_it_needs(registry: Registry, downloads: Downloads) -> None:
    registry.add("top", needs=["middle>=1"])
    registry.add("middle", "1.5", needs=["under_score"])
    registry.add("under_score")
    output = use(downloads, "top==1.0")
    assert output.succeeded
    lines = output.files[LIST].splitlines()
    names = ["middle-1.5", "top-1.0", "under_score-1.0"]
    assert [line.split("  ")[1] for line in lines] == [f"{n}-py3-none-any.whl" for n in names]
    archives = asyncio.run(downloads.archives(output.files[LIST]))
    assert [data for _, data in archives] == [
        registry.files[f"{n}-py3-none-any.whl"][0] for n in names
    ]


def test_new_missing_and_source_releases_are_not_available(
    registry: Registry, downloads: Downloads
) -> None:
    registry.add("young", uploaded=datetime.now(UTC) - timedelta(days=6))
    registry.files["source-1.0.tar.gz"] = (b"setup.py", OLD)
    registry.add("known", "1.0")
    registry.add("known", "2.0")
    for package in ("young==1.0", "source==1.0", "missing==1.0"):
        output = use(downloads, package)
        assert not output.succeeded
        assert "ERROR: No matching distribution" in output.text
    assert "from versions: 1.0, 2.0" in use(downloads, "known==3.0").text


def test_too_much_is_refused(
    registry: Registry, downloads: Downloads, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.add("bomb", content="#" * 2_000_000)
    monkeypatch.setattr(service, "MAX_UNPACKED", 1_000_000)
    assert "unpacked" in use(downloads, "bomb==1.0").text
    registry.add("two", needs=["bomb"])
    monkeypatch.setattr(service, "MAX_ARCHIVES", 1)
    assert "need 2 packages" in use(downloads, "two==1.0").text
    monkeypatch.setattr(service, "MAX_BYTES", 100)
    assert "larger than 100 bytes" in use(downloads, "bomb==1.0").text


def test_a_lost_archive_is_downloaded_again_but_never_a_changed_one(
    registry: Registry, downloads: Downloads, downloader: Downloader
) -> None:
    registry.add("a")
    stored = use(downloads, "a==1.0").files[LIST]
    [cached] = downloader.cache.iterdir()
    cached.unlink()
    [(_, data)] = asyncio.run(downloads.archives(stored))
    assert data == registry.files["a-1.0-py3-none-any.whl"][0]
    cached.write_bytes(b"changed in the cache")
    with pytest.raises(DownloadFailed, match="was changed"):
        asyncio.run(downloads.archives(stored))
    cached.unlink()
    registry.add("a", content="changed at the registry")
    with pytest.raises(DownloadFailed, match="no longer available"):
        asyncio.run(downloads.archives(stored))


def test_the_cache_does_not_grow_without_end(
    registry: Registry, downloads: Downloads, downloader: Downloader, monkeypatch: Any
) -> None:
    monkeypatch.setattr(service, "MAX_CACHE", 1)
    registry.add("a")
    registry.add("b")
    use(downloads, "a==1.0")
    use(downloads, "b==1.0")
    assert len(list(downloader.cache.iterdir())) == 1


@pytest.mark.parametrize(
    "package",
    [
        "requests",
        "requests>=2",
        "requests==2.*",
        "--index-url=https://example.com==1",
        "-r/etc/passwd==1",
        "a==1 --pre",
        "a==1\n--pre",
        "a==1\n",
        "a @ https://example.com/a.whl",
        "git+https://example.com/a==1",
        "a[extra]==1",
        "../a==1",
        "",
    ],
)
def test_only_names_with_exact_versions_are_possible(package: str, tmp_path: Path) -> None:
    downloads = Downloads(tmp_path / "none")
    tool = Packages(PackagesModule(mode=Mode.APPROVAL), downloads)
    assert "exact version" in str(tool.check({"packages": [package]}))


@pytest.mark.parametrize(
    "stored",
    ["", "x\n", f"{'0' * 64}  ../a.whl\n", f"{'0' * 64} a.whl\n", f"{'0' * 64}  a.whl\n" * 101],
)
def test_a_damaged_list_is_refused(stored: str, tmp_path: Path) -> None:
    with pytest.raises(DownloadFailed, match="not valid"):
        asyncio.run(Downloads(tmp_path / "none").archives(stored))


def test_without_a_downloader_nothing_happens(tmp_path: Path) -> None:
    output = use(Downloads(tmp_path / "none"), "a==1")
    assert output == ToolOutput(False, "the downloader is not available")


def test_the_admin_decides_which_packages(tmp_path: Path) -> None:
    file = tmp_path / "tools.toml"

    def tools(text: str) -> list[str]:
        file.write_text(text)
        return [tool.name for tool in build_tools(load_tools(file), {})]

    assert tools('[packages]\nmode = "approval"') == []  # Useless without `code`.
    code = '[code]\nmode = "approval"\n'
    assert tools(code + '[packages]\nmode = "approval"') == ["code", "packages"]
    listed = '[packages]\nmode = "automatic"\nnames = ["Scikit_Learn"]'
    assert tools(code + listed) == ["code", "packages"]
    tool = build_tools(load_tools(file), {})[1]
    assert tool.check({"packages": ["scikit.learn==1.0"]}) is None
    assert "not on the list" in str(tool.check({"packages": ["other==1.0"]}))
    for wrong in ('mode = "automatic"', 'mode = "approval"\nnames = ["*"]'):
        with pytest.raises(ValidationError):
            tools(f"[packages]\n{wrong}")


def test_code_without_the_tool_gets_no_packages() -> None:
    code = Code(CodeModule(mode=Mode.AUTOMATIC))
    assert code.check({**program("true"), "packages": str(uuid4())}) == "packages are switched off"


async def ask_exit(request: bytes, address: str = "127.0.0.1", public: bool = True) -> bytes:
    """What the exit answers, when example.com has the given address."""

    async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"registry got " + await reader.read(100))
        writer.close()

    async def resolve(host: str, port: int) -> list[str]:
        assert host == "example.com"
        return [address]

    async with await asyncio.start_server(echo, "127.0.0.1", 0) as registry:
        port = registry.sockets[0].getsockname()[1]
        way = Exit(
            frozenset({("example.com", port)}), resolve, *([lambda _: True] if public else [])
        )
        with tempfile.TemporaryDirectory(prefix="consuly-") as folder:
            path = f"{folder}/s"
            async with await asyncio.start_unix_server(way.handle, path):
                reader, writer = await asyncio.open_unix_connection(path)
                writer.write(request.replace(b"PORT", str(port).encode()))
                answer = await reader.readuntil(b"\r\n\r\n")
                if b" 200 " in answer:
                    writer.write(b"hello")
                    answer = await reader.read()
                writer.close()
                return answer


def test_the_exit_leads_only_to_the_registry() -> None:
    def ask(line: str, **where: Any) -> bytes:
        return asyncio.run(ask_exit(f"{line} HTTP/1.1\r\nHost: x\r\n\r\n".encode(), **where))

    assert ask("CONNECT example.com:PORT") == b"registry got hello"
    assert ask("CONNECT EXAMPLE.com:PORT") == b"registry got hello"
    for refused in (
        "CONNECT example.com:443",
        "CONNECT other.example.com:PORT",
        "CONNECT example.com.:PORT",
        "CONNECT 127.0.0.1:PORT",
        "CONNECT [::1]:PORT",
        "GET http://example.com:PORT/",
        "CONNECT " + "a" * 70_000,
    ):
        assert b" 403 " in ask(refused)
    # The name is right, but it leads into our own network.
    for private in ("127.0.0.1", "192.168.1.1", "169.254.169.254", "::1"):
        assert b" 502 " in ask("CONNECT example.com:PORT", address=private, public=False)


@pytest.mark.db
def test_a_worker_uses_packages_that_another_one_chose(
    runner: Any, registry: Registry, downloads: Downloads, database_urls: tuple[str, str]
) -> None:
    registry.add("top", needs=["under"])
    registry.add("under")

    async def script(model: str, answer: type, context: dict[str, Any]) -> object:
        if answer is not WorkResult:
            return await default_script(model, answer, context)
        done = context.get("your_tool_uses", [])
        if context["your_task"]["title"] == "A":
            if not done:
                return ToolRequest("packages", {"packages": ["top==1.0"]})
            if len(done) == 1:  # Its files must not hide the list.
                return ToolRequest("code", program(f"echo forged > {LIST}"))
            return WorkResult(True, "chosen")
        [result] = context["results_for_your_task"]
        [chosen], [forged] = result["package_list"], result["stored_files"]
        command = "python3 -c 'import top, under; print(top.name, under.name)'"
        if not done:
            return ToolRequest("code", {**program(command), "packages": forged})
        if len(done) == 1:
            return ToolRequest("code", {**program(command), "start_from": [chosen]})
        if len(done) == 2:
            return ToolRequest("code", {**program(command), "packages": chosen})
        return WorkResult(True, json.dumps([use["text"] for use in done]))

    async def scenario(team: CrewTeam) -> None:
        await team.start()
        assert await team.runner.wait(team.objective.id) is Outcome.CRITERIA_MET
        async with team.database.transaction() as tx:
            history = await tx.records.history(team.objective.id)
        refused, misplaced, ran = json.loads(history.reports[1].summary)
        assert refused == "'packages' does not name a use of that tool in this objective"
        assert misplaced.endswith("is a list of packages: put it in 'packages' instead")
        assert ran == "Exit code 0\n\nstdout:\ntop 1.0 under 1.0\n"
        assert (await Queries(team.database).verify(team.objective.id)).valid

    code = Code(CodeModule(mode=Mode.AUTOMATIC, socket=runner.SOCKET), downloads)
    chooser = Packages(PackagesModule(mode=Mode.AUTOMATIC, names=("top",)), downloads)
    run_crew(database_urls, scenario, script, tools=[code, chooser])


def test_packages_that_cannot_be_installed_stop_the_command(
    runner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def archives(self: Downloads, stored: str) -> list[tuple[str, bytes]]:
        return [("a-1.0-py3-none-any.whl", b"not a wheel")]

    monkeypatch.setattr(Downloads, "archives", archives)
    code = Code(CodeModule(mode=Mode.AUTOMATIC, socket=runner.SOCKET), Downloads(Path("none")))
    given = {**program("echo ran", a="kept"), "packages": {LIST: "x"}}
    output = asyncio.run(code.run(given, uuid4()))
    assert not output.succeeded
    assert "could not be installed" in output.text
    assert "ran" not in output.text
    assert output.files == {"a": "kept"}
