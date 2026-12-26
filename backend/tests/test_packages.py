"""Packages for agent code: the tool, the downloader with the real pip, and its way out.

The registry is a small one on this computer. Nothing here reaches PyPI.
"""

import asyncio
import base64
import hashlib
import io
import json
import shutil
import sys
import tarfile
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

needs_npm = pytest.mark.skipif(shutil.which("npm") is None, reason="npm is not installed")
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


def node_archive(name: str, version: str, files: dict[str, str], **about: Any) -> bytes:
    files = {"package.json": json.dumps({"name": name, "version": version, **about}), **files}
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        for path, text in files.items():
            item = tarfile.TarInfo(f"package/{path}")
            item.size = len(text.encode())
            archive.addfile(item, io.BytesIO(text.encode()))
    return data.getvalue()


@dataclass
class Registry:
    files: dict[str, tuple[bytes, datetime]] = field(default_factory=dict)
    node: dict[str, dict[str, Any]] = field(default_factory=dict)
    node_files: dict[str, bytes] = field(default_factory=dict)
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

    def add_node(
        self,
        name: str,
        version: str = "1.0.0",
        files: dict[str, str] | None = None,
        uploaded: datetime = OLD,
        **about: Any,
    ) -> None:
        """`about` goes into its package.json, and into what the registry says about it."""
        data = node_archive(name, version, files or {}, **about)
        path = f"/npm/{name}/-/{name.split('/')[-1]}-{version}.tgz"
        self.node_files[path] = data
        known = self.node.setdefault(name, {"name": name, "versions": {}, "time": {}})
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
        dist = {"tarball": self.url.removesuffix("/simple") + path, "integrity": integrity}
        known["versions"][version] = {"name": name, "version": version, "dist": dist, **about}
        known["time"][version] = uploaded.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        known["dist-tags"] = {"latest": version}

    def answer(self, path: str) -> tuple[str, bytes] | None:
        self.asked.append(path)
        if path in self.node_files:
            return "application/octet-stream", self.node_files[path]
        if path.startswith("/npm/"):
            about = self.node.get(path.removeprefix("/npm/").replace("%2f", "/"))
            return ("application/json", json.dumps(about).encode()) if about else None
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
    npm = registry.url.replace("/simple", "/npm")
    return Downloader(cache, registry.url, npm, (python, "-I", "-m", "pip"))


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


def use(downloads: Downloads, *packages: str, node: Sequence[str] = ()) -> ToolOutput:
    tool = Packages(PackagesModule(mode=Mode.APPROVAL), downloads)
    arguments = {"packages": list(packages), "node": list(node)}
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


@needs_npm
def test_it_lists_node_packages_beside_python_ones(
    registry: Registry, downloads: Downloads
) -> None:
    registry.add("python_one")
    registry.add_node("top", dependencies={"@scope/shared": "1.0.0", "middle": "*"})
    registry.add_node("middle", dependencies={"@scope/shared": "2.0.0"})
    registry.add_node("@scope/shared")
    registry.add_node("@scope/shared", "2.0.0")
    registry.add_node("mac", os=["darwin"])
    registry.add_node("not-linux", os=["!linux"])
    registry.add_node("here", os=["linux"], cpu=["x64"], libc=["glibc"])
    optional = {"mac": "1.0.0", "not-linux": "1.0.0", "here": "1.0.0"}
    registry.add_node("chooser", optionalDependencies=optional, scripts={"install": "exit 1"})
    output = use(downloads, "python_one==1.0", node=["top@1.0.0", "chooser@1.0.0"])
    assert output.succeeded, output.text
    names = [line.split("  ", 1)[1] for line in output.files[LIST].splitlines()]
    assert names == [
        "python_one-1.0-py3-none-any.whl",
        "node_modules/@scope/shared  @scope/shared@1.0.0",
        "node_modules/chooser  chooser@1.0.0",
        "node_modules/here  here@1.0.0",
        "node_modules/middle  middle@1.0.0",
        "node_modules/middle/node_modules/@scope/shared  @scope/shared@2.0.0",
        "node_modules/top  top@1.0.0",
    ]
    archives = dict(asyncio.run(downloads.archives(output.files[LIST])))
    assert archives["node_modules/top"] == registry.node_files["/npm/top/-/top-1.0.0.tgz"]


@needs_npm
def test_node_packages_outside_the_rules_are_not_available(
    registry: Registry, downloads: Downloads, downloader: Downloader
) -> None:
    def why(package: str) -> str:
        output = use(downloads, node=[package])
        assert not output.succeeded
        return output.text

    young = datetime.now(UTC) - timedelta(days=6)
    registry.add_node("young", uploaded=young)
    registry.add_node("needs-young", dependencies={"young": "1.0.0"})
    for package in ("young@1.0.0", "needs-young@1.0.0"):
        assert "No matching version found for young@1.0.0" in why(package)
    assert "404" in why("missing@1.0.0")
    registry.add_node("git", dependencies={"x": "git+https://127.0.0.1:1/x.git"})
    assert "npm error" in why("git@1.0.0")
    registry.add_node("mac", os=["darwin"])
    assert "npm error" in why("mac@1.0.0") or "does not work" in why("mac@1.0.0")
    registry.add_node("elsewhere")
    dist = registry.node["elsewhere"]["versions"]["1.0.0"]["dist"]
    dist["tarball"] = dist["tarball"].replace("elsewhere-", "other-")
    assert "not an ordinary package" in why("elsewhere@1.0.0")
    registry.add_node("swapped")
    registry.node_files["/npm/swapped/-/swapped-1.0.0.tgz"] = b"other"
    assert "damaged archive" in why("swapped@1.0.0")
    assert list(downloader.cache.glob("*.tgz")) == []


@needs_npm
def test_large_node_packages_are_refused(
    registry: Registry, downloads: Downloads, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.add_node("bomb", files={"a.js": " " * 2_000_000})
    monkeypatch.setattr(service, "MAX_UNPACKED", 1_000_000)
    assert "unpacked" in use(downloads, node=["bomb@1.0.0"]).text
    monkeypatch.setattr(service, "MAX_BYTES", 100)
    assert "larger than 100 bytes" in use(downloads, node=["bomb@1.0.0"]).text


@needs_npm
def test_a_lost_node_archive_is_downloaded_again_but_never_a_changed_one(
    registry: Registry, downloads: Downloads, downloader: Downloader
) -> None:
    registry.add_node("@s/a")
    stored = use(downloads, node=["@s/a@1.0.0"]).files[LIST]
    [cached] = downloader.cache.iterdir()
    cached.unlink()
    [(name, _)] = asyncio.run(downloads.archives(stored))
    assert name == "node_modules/@s/a"
    cached.unlink()
    registry.add_node("@s/a", files={"new.js": ""})
    with pytest.raises(DownloadFailed, match="no longer available"):
        asyncio.run(downloads.archives(stored))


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
    "package",
    [
        "express",
        "express@latest",
        "express@^5.0.0",
        "express@5",
        "express@5.0.0 --global",
        "express@5.0.0\n",
        "--global@5.0.0/x",
        "express@npm:other@5.0.0",
        "express@https://example.com/a.tgz",
        "github:a/b@5.0.0",
        "../a@5.0.0",
        "@scope@5.0.0",
        ".bin@5.0.0",
        "",
    ],
)
def test_only_node_names_with_exact_versions_are_possible(package: str, tmp_path: Path) -> None:
    tool = Packages(PackagesModule(mode=Mode.APPROVAL), Downloads(tmp_path / "none"))
    assert "exact version" in str(tool.check({"node": [package]}))
    assert tool.check({"node": ["@types/node@26.0.0-rc.1", "express@5.1.0"]}) is None
    assert "at least one" in str(tool.check({}))
    assert "only once" in str(tool.check({"node": ["a@1.0.0", "a@2.0.0"]}))


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "x\n",
        f"{'0' * 64}  node_modules/a\n",
        f"{'0' * 64}  node_modules/../a  a@1.0.0\n",
        f"{'0' * 64}  ../a.whl\n",
        f"{'0' * 64} a.whl\n",
        f"{'0' * 64}  a.whl\n" * 401,
    ],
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
    assert "not on the list" in str(tool.check({"node": ["express@5.1.0"]}))
    assert tools(code + '[packages]\nmode = "automatic"\nnode_names = ["@types/node"]')
    tool = build_tools(load_tools(file), {})[1]
    assert tool.check({"node": ["@types/node@26.0.0"]}) is None
    assert "not on the list" in str(tool.check({"packages": ["requests==1.0"]}))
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


def test_node_packages_are_in_place_for_the_command(
    runner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    hello = node_archive(
        "@s/hello", "1.0.0", {"cli.sh": "#!/bin/sh\necho hello $1", "lib/a.js": "x"}, bin="cli.sh"
    )
    nested = node_archive("in", "2.0.0", {"a.js": "nested"}, bin={"in": "missing.js"})
    given_archives = [
        ("node_modules/a/node_modules/in", nested),
        ("node_modules/a", node_archive("a", "1.0.0", {})),
        ("node_modules/@s/hello", hello),
        ("py-1.0-py3-none-any.whl", wheel("py", "1.0")),
    ]

    async def archives(self: Downloads, stored: str) -> list[tuple[str, bytes]]:
        return given_archives

    monkeypatch.setattr(Downloads, "archives", archives)
    code = Code(CodeModule(mode=Mode.AUTOMATIC, socket=runner.SOCKET), Downloads(Path("none")))
    command = (
        "hello you; cat node_modules/a/node_modules/in/a.js; "
        "LC_ALL=C ls node_modules node_modules/@s/hello;"
        "python3 -c 'import py; print(py.name)'"
    )
    given = {**program(command), "packages": {LIST: "x"}}
    output = asyncio.run(code.run(given, uuid4()))
    assert output.succeeded, output.text
    listed = "node_modules:\n@s\na\n\nnode_modules/@s/hello:\ncli.sh\nlib\npackage.json\n"
    assert output.text == f"Exit code 0\n\nstdout:\nhello you\nnested{listed}py 1.0\n"
    assert output.files == {}  # They are not the agent's own files.
    given_archives[0] = ("node_modules/bad", b"not an archive")
    output = asyncio.run(code.run(given, uuid4()))
    assert "could not be installed" in output.text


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
