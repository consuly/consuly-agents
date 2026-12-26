"""Downloads Python and Node packages. It never installs or runs them.

pip and npm read files that strangers wrote, so this runs in a container without a network, keys or
a database. The app reaches it over one Unix socket, and it reaches the registry over another
(see exit.py). The app checks every archive again.

POST /resolve  {"packages": ["name==1.0"], "node": ["name@1.0.0"]}
               the archives of these and of all they need
POST /archive  {"sha256", "file", "package"}   one of them, downloaded again if it is gone
"""

import asyncio
import contextlib
import hashlib
import json
import os
import shutil
import signal
import tarfile
import tempfile
import zipfile
import zlib
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import FastAPI, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, ValidationError

from consuly.adapters.downloads.exit import relay
from consuly.adapters.downloads.node import REGISTRY, Item, NotUsable, is_intact, items, url
from consuly.adapters.tools.packages import (
    MAX_ARCHIVES,
    MAX_BYTES,
    MAX_REQUESTED,
    NODE_PACKAGE,
    PACKAGE,
    Archive,
)

CACHE = Path("/var/cache/consuly-packages")
EXIT = Path("/run/consuly-exit/exit.sock")
MIN_AGE = timedelta(days=7)
"""Most malicious releases are found within hours. The same rule as for our own packages."""
MAX_UNPACKED = 350_000_000
"""The VM keeps them in its memory."""
MAX_CACHE = 2_000_000_000
MAX_SECONDS = 120


class Failed(Exception):
    """The message is written for the agent. It can quote the registry."""


class Request(BaseModel):
    packages: Annotated[
        list[Annotated[str, Field(pattern=PACKAGE)]], Field(max_length=MAX_REQUESTED)
    ] = []
    node: Annotated[
        list[Annotated[str, Field(pattern=NODE_PACKAGE)]], Field(max_length=MAX_REQUESTED)
    ] = []


@dataclass
class Downloader:
    cache: Path = CACHE
    index: str = "https://pypi.org/simple"
    registry: str = REGISTRY
    # The image's own Python. The app's environment has no pip.
    pip: Sequence[str] = ("/usr/local/bin/python", "-I", "-m", "pip")
    npm: Sequence[str] = ("npm",)
    proxy: str | None = None
    _places: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(2))

    async def resolve(self, packages: Sequence[str], node: Sequence[str] = ()) -> list[Archive]:
        async with self._folder() as folder:
            found: list[tuple[Path, str, str]] = []
            if packages:
                await self._pip(folder, packages)
                found = [(file, file.name, "") for file in sorted((folder / "out").iterdir())]
            if node:
                items = await self._npm(folder, node)
                _check_count(len(found) + len(items))
                files = await self._fetch(folder, {item.package: item for item in items})
                found += [(files[item.package], item.folder, item.package) for item in items]
            _check_count(len(found))
            return await asyncio.to_thread(self._keep, found)

    async def find(self, wanted: Archive) -> Path:
        path = self._place(wanted)
        if not path.exists():
            if wanted.package:
                async with self._folder() as folder:
                    [file] = (await self._fetch(folder, {wanted.package: None})).values()
                    await asyncio.to_thread(self._keep, [(file, wanted.file, wanted.package)])
            else:
                name, version = wanted.file.split("-")[:2]
                await self.resolve([f"{name}=={version}"])
        if not path.exists():
            raise Failed(f"{wanted.file} is no longer available with the same content")
        path.touch()
        return path

    def _place(self, archive: Archive) -> Path:
        return self.cache / f"{archive.sha256}.{'tgz' if archive.package else 'whl'}"

    @asynccontextmanager
    async def _folder(self) -> AsyncIterator[Path]:
        async with self._places:
            with tempfile.TemporaryDirectory(dir=self.cache) as name:
                folder = Path(name)
                (folder / "out").mkdir()
                (folder / "tmp").mkdir()
                yield folder

    async def _pip(self, folder: Path, packages: Sequence[str]) -> None:
        options = [
            "--isolated",
            "--disable-pip-version-check",
            "--no-input",
            "--no-cache-dir",
            "--progress-bar=off",
            # Building a source package would run its code.
            "--only-binary=:all:",
            f"--uploaded-prior-to={_newest()}",
            f"--index-url={self.index}",
            f"--dest={folder / 'out'}",
        ]
        if self.proxy:
            options.append(f"--proxy={self.proxy}")
        await self._run(folder, [*self.pip, "download", *options, "--", *packages], "ERROR:")

    async def _npm(self, folder: Path, packages: Sequence[str]) -> list[Item]:
        project = folder / "project"
        project.mkdir()
        wanted = dict(package.rsplit("@", 1) for package in packages)
        (project / "package.json").write_text(json.dumps({"private": True, "dependencies": wanted}))
        options = [
            # Only resolves the versions. It downloads and runs no package.
            "--package-lock-only",
            "--ignore-scripts",
            "--allow-git=none",
            "--allow-remote=none",
            "--no-audit",
            "--no-fund",
            "--no-update-notifier",
            f"--before={_newest()}",
            f"--registry={self.registry}",
            f"--cache={folder / 'tmp'}",
            f"--prefix={project}",
        ]
        if self.proxy:
            options += [f"--proxy={self.proxy}", f"--https-proxy={self.proxy}"]
        await self._run(folder, [*self.npm, "install", *options], "npm error")
        try:
            return items(json.loads((project / "package-lock.json").read_bytes()), self.registry)
        except NotUsable as error:
            raise Failed(str(error)) from None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise Failed("npm gave no valid list") from None

    async def _fetch(self, folder: Path, wanted: Mapping[str, Item | None]) -> dict[str, Path]:
        """The archive of each Node package. The caller checks those without an item."""
        places, size = asyncio.Semaphore(8), 0
        files = {package: folder / "out" / f"{n}.tgz" for n, package in enumerate(wanted)}

        async def one(client: httpx.AsyncClient, package: str, item: Item | None) -> None:
            nonlocal size
            content = bytearray()
            async with places, client.stream("GET", url(self.registry, package)) as response:
                if response.status_code != httpx.codes.OK:
                    raise Failed(f"the registry answered {response.status_code} for {package}")
                async for part in response.aiter_raw():
                    content += part
                    size += len(part)
                    if size > MAX_BYTES:
                        raise Failed(f"the archives are larger than {MAX_BYTES} bytes together")
            if item and not is_intact(item, bytes(content)):
                raise Failed(f"the registry sent a damaged archive for {package}")
            await asyncio.to_thread(files[package].write_bytes, content)

        try:
            async with (
                asyncio.timeout(MAX_SECONDS),
                httpx.AsyncClient(proxy=self.proxy, trust_env=False, timeout=30) as client,
                asyncio.TaskGroup() as tasks,
            ):
                for package, item in wanted.items():
                    tasks.create_task(one(client, package, item))
        except (ExceptionGroup, TimeoutError) as error:
            cause = _first(error)
            if isinstance(cause, httpx.HTTPError | TimeoutError):
                cause = Failed(f"the registry was lost: {type(cause).__name__}")
            raise cause from None
        return files

    async def _run(self, folder: Path, command: Sequence[str], error_mark: str) -> None:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=folder,
            env={
                "HOME": str(folder),
                "TMPDIR": str(folder / "tmp"),
                "LC_ALL": "C.UTF-8",
                "PATH": os.environ["PATH"],
            },
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        ended = asyncio.create_task(process.communicate())
        try:
            async with asyncio.timeout(MAX_SECONDS):
                while not (await asyncio.wait([ended], timeout=0.2))[0]:
                    # Twice, because pip copies each archive when it is complete.
                    if await asyncio.to_thread(_size, folder) > 2 * MAX_BYTES:
                        raise Failed(f"the archives are larger than {MAX_BYTES} bytes together")
        except TimeoutError:
            raise Failed(f"the download took longer than {MAX_SECONDS} seconds") from None
        finally:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
            _, errors = await ended
        if process.returncode:
            raise Failed(_errors(errors.decode("utf-8", "replace"), error_mark))

    def _keep(self, files: Sequence[tuple[Path, str, str]]) -> list[Archive]:
        """Check the archives, then move them into the cache."""
        if sum(file.stat().st_size for file in {file for file, *_ in files}) > MAX_BYTES:
            raise Failed(f"the archives are larger than {MAX_BYTES} bytes together")
        room = MAX_UNPACKED
        found = []
        for file, name, package in files:
            try:
                for size in _sizes(file):
                    room -= size
                    if room < 0:
                        raise Failed(
                            f"unpacked, they are larger than {MAX_UNPACKED} bytes together"
                        )
            except (zipfile.BadZipFile, tarfile.TarError, zlib.error, EOFError, OSError):
                raise Failed("the registry sent a damaged archive") from None
            with file.open("rb") as data:
                sha256 = hashlib.file_digest(data, "sha256").hexdigest()
            try:
                found.append(Archive(sha256=sha256, file=name, package=package))
            except ValidationError:
                raise Failed(f"{name[:200]} has an unusual name") from None
        for (file, *_), archive in zip(files, found, strict=True):
            if file.exists():  # Node can need the same archive in several folders.
                file.replace(self._place(archive))
        self._prune({self._place(archive) for archive in found})
        return found

    def _prune(self, keep: set[Path]) -> None:
        files = [file for file in self.cache.iterdir() if file.is_file()]
        room = MAX_CACHE
        for file in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True):
            room -= file.stat().st_size
            if room < 0 and file not in keep:
                file.unlink(missing_ok=True)


def _newest() -> str:
    return (datetime.now(UTC) - MIN_AGE).isoformat(timespec="seconds")


def _check_count(count: int) -> None:
    if count > MAX_ARCHIVES:
        raise Failed(f"these need {count} packages, but {MAX_ARCHIVES} are allowed")


def _sizes(archive: Path) -> Iterator[int]:
    """Of each file in it."""
    if archive.suffix == ".whl":
        with zipfile.ZipFile(archive) as wheel:
            yield from (item.file_size for item in wheel.infolist())
    else:
        with tarfile.open(archive, "r:gz") as package:
            yield from (item.size for item in package)


def _first(error: Exception) -> Exception:
    while isinstance(error, ExceptionGroup):
        error = error.exceptions[0]
    return error


def _sweep() -> None:
    """Remove downloads that a restart interrupted."""
    for left in CACHE.iterdir():
        if left.is_dir():
            shutil.rmtree(left, ignore_errors=True)


def _size(folder: Path) -> int:
    size = 0
    for file in folder.rglob("*"):
        with contextlib.suppress(OSError):  # pip removes files meanwhile.
            size += file.lstat().st_size
    return size


def _errors(text: str, mark: str) -> str:
    """What pip or npm says is wrong. A list of versions can be long, and its end is useful."""
    lines = [line for line in text.splitlines() if line.startswith(mark)][:5]
    short = [line if len(line) <= 1000 else f"{line[:200]} [cut] {line[-800:]}" for line in lines]
    return "\n".join(short) or "the download failed without a reason"


def create_app(downloader: Downloader) -> FastAPI:
    app = FastAPI(openapi_url=None)

    @app.post("/resolve")
    async def resolve(request: Request) -> list[Archive]:
        return await downloader.resolve(request.packages, request.node)

    @app.post("/archive")
    async def archive(wanted: Archive) -> Response:
        return FileResponse(await downloader.find(wanted))

    @app.exception_handler(Failed)
    async def failed(_: object, error: Failed) -> JSONResponse:
        return JSONResponse({"error": str(error)}, 409)

    return app


def app() -> FastAPI:
    """For uvicorn. pip and npm need a proxy with a port, so this gives them one, on loopback."""
    downloader = Downloader()

    async def connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            out_reader, out_writer = await asyncio.open_unix_connection(EXIT)
            await relay(reader, writer, out_reader, out_writer)
            out_writer.close()
        writer.close()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await asyncio.to_thread(_sweep)
        async with await asyncio.start_server(connect, "127.0.0.1", 0) as server:
            downloader.proxy = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            yield

    service = create_app(downloader)
    service.router.lifespan_context = lifespan
    return service
