"""Downloads Python packages with pip. It never installs or runs them.

pip reads files that strangers wrote, so this runs in a container without a network, keys or a
database. The app reaches it over one Unix socket, and it reaches the registry over another
(see exit.py). The app checks every archive again.

POST /resolve  {"packages": ["name==1.0"]}   the archives of these and of all they need
POST /archive  {"sha256", "file"}            one of them, downloaded again if it is gone
"""

import asyncio
import contextlib
import hashlib
import os
import shutil
import signal
import tempfile
import zipfile
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from consuly.adapters.downloads.exit import relay
from consuly.adapters.tools.packages import (
    ARCHIVE,
    MAX_ARCHIVES,
    MAX_BYTES,
    MAX_REQUESTED,
    PACKAGE,
    SHA256,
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
        list[Annotated[str, Field(pattern=PACKAGE)]], Field(min_length=1, max_length=MAX_REQUESTED)
    ]


class Archive(BaseModel):
    sha256: Annotated[str, Field(pattern=SHA256)]
    file: Annotated[str, Field(pattern=ARCHIVE)]


@dataclass
class Downloader:
    cache: Path = CACHE
    index: str = "https://pypi.org/simple"
    # The image's own Python. The app's environment has no pip.
    pip: Sequence[str] = ("/usr/local/bin/python", "-I", "-m", "pip")
    proxy: str | None = None
    _places: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(2))

    async def resolve(self, packages: Sequence[str]) -> list[Archive]:
        async with self._places:
            with tempfile.TemporaryDirectory(dir=self.cache) as folder:
                await self._download(Path(folder), packages)
                return await asyncio.to_thread(self._keep, Path(folder) / "out")

    async def find(self, wanted: Archive) -> Path:
        path = self.cache / f"{wanted.sha256}.whl"
        if not path.exists():
            name, version = wanted.file.split("-")[:2]
            await self.resolve([f"{name}=={version}"])
        if not path.exists():
            raise Failed(f"{wanted.file} is no longer available with the same content")
        path.touch()
        return path

    async def _download(self, folder: Path, packages: Sequence[str]) -> None:
        (folder / "out").mkdir()
        (folder / "tmp").mkdir()
        before = (datetime.now(UTC) - MIN_AGE).isoformat(timespec="seconds")
        options = [
            "--isolated",
            "--disable-pip-version-check",
            "--no-input",
            "--no-cache-dir",
            "--progress-bar=off",
            # Building a source package would run its code.
            "--only-binary=:all:",
            f"--uploaded-prior-to={before}",
            f"--index-url={self.index}",
            f"--dest={folder / 'out'}",
        ]
        if self.proxy:
            options.append(f"--proxy={self.proxy}")
        process = await asyncio.create_subprocess_exec(
            *self.pip,
            "download",
            *options,
            "--",
            *packages,
            env={"HOME": str(folder), "TMPDIR": str(folder / "tmp"), "LC_ALL": "C.UTF-8"},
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
            raise Failed(_errors(errors.decode("utf-8", "replace")))

    def _keep(self, folder: Path) -> list[Archive]:
        """Check the archives, then move them into the cache."""
        files = sorted(folder.iterdir())
        if len(files) > MAX_ARCHIVES:
            raise Failed(f"these need {len(files)} packages, but {MAX_ARCHIVES} are allowed")
        if _size(folder) > MAX_BYTES:
            raise Failed(f"the archives are larger than {MAX_BYTES} bytes together")
        unpacked = 0
        found = []
        for file in files:
            try:
                with zipfile.ZipFile(file) as archive:
                    unpacked += sum(item.file_size for item in archive.infolist())
            except (zipfile.BadZipFile, OSError):
                raise Failed("the registry sent a damaged archive") from None
            with file.open("rb") as data:
                sha256 = hashlib.file_digest(data, "sha256").hexdigest()
            found.append(Archive(sha256=sha256, file=file.name))
        if unpacked > MAX_UNPACKED:
            raise Failed(f"unpacked, they are larger than {MAX_UNPACKED} bytes together")
        for file, item in zip(files, found, strict=True):
            file.replace(self.cache / f"{item.sha256}.whl")
        self._prune({item.sha256 for item in found})
        return found

    def _prune(self, keep: set[str]) -> None:
        kept = sorted(self.cache.glob("*.whl"), key=lambda f: f.stat().st_mtime, reverse=True)
        room = MAX_CACHE
        for file in kept:
            room -= file.stat().st_size
            if room < 0 and file.stem not in keep:
                file.unlink(missing_ok=True)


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


def _errors(text: str) -> str:
    """What pip says is wrong. A list of versions can be long, and its end is the useful part."""
    lines = [line for line in text.splitlines() if line.startswith("ERROR:")][:5]
    short = [line if len(line) <= 1000 else f"{line[:200]} [cut] {line[-800:]}" for line in lines]
    return "\n".join(short) or "pip failed without saying why"


def create_app(downloader: Downloader) -> FastAPI:
    app = FastAPI(openapi_url=None)

    @app.post("/resolve")
    async def resolve(request: Request) -> list[Archive]:
        return await downloader.resolve(request.packages)

    @app.post("/archive")
    async def archive(wanted: Archive) -> Response:
        return FileResponse(await downloader.find(wanted))

    @app.exception_handler(Failed)
    async def failed(_: object, error: Failed) -> JSONResponse:
        return JSONResponse({"error": str(error)}, 409)

    return app


def app() -> FastAPI:
    """For uvicorn. pip can only use a proxy with a port, so this gives it one, on loopback."""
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
