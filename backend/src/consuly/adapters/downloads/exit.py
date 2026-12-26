"""The only way out for the downloader: opens connections to the package registries, nowhere else.

It listens on a Unix socket, because the downloader has no network. What passes is encrypted
between the downloader and the registry, so this program cannot read or change it.
"""

import asyncio
import contextlib
import re
from collections.abc import Callable, Coroutine
from pathlib import Path

from consuly.adapters.tools.web import Resolve, is_public, resolve

SOCKET = Path("/run/consuly-exit/exit.sock")
ALLOWED = frozenset(
    {("pypi.org", 443), ("files.pythonhosted.org", 443), ("registry.npmjs.org", 443)}
)
MAX_SECONDS = 300
_REQUEST = re.compile(rb"CONNECT ([A-Za-z0-9.-]{1,253}):([0-9]{1,5}) HTTP/1\.[01]\r\n")


class Exit:
    def __init__(
        self,
        allowed: frozenset[tuple[str, int]] = ALLOWED,
        resolve: Resolve = resolve,
        is_public: Callable[[str], bool] = is_public,
    ) -> None:
        self._allowed = allowed
        self._resolve = resolve
        self._is_public = is_public

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError, TimeoutError, asyncio.IncompleteReadError):
            async with asyncio.timeout(MAX_SECONDS):
                await self._serve(reader, writer)
        writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(10):
                request = _REQUEST.match(await reader.readuntil(b"\r\n\r\n"))
        except asyncio.LimitOverrunError:
            request = None
        target = (request[1].decode().lower(), int(request[2])) if request else None
        if target not in self._allowed or target is None:
            print(f"refused: {target}", flush=True)
            writer.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
            await writer.drain()
            return
        try:
            out_reader, out_writer = await self._connect(*target)
        except OSError:
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            await writer.drain()
            return
        try:
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await relay(reader, writer, out_reader, out_writer)
        finally:
            out_writer.close()

    async def _connect(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """To the address that was checked. Asking the DNS again could give another one."""
        addresses = await self._resolve(host, port)
        if not addresses or not all(self._is_public(address) for address in addresses):
            print(f"refused: {host} is not at a public address", flush=True)
            raise OSError("not public")
        for address in addresses[:3]:
            with contextlib.suppress(OSError, TimeoutError):
                async with asyncio.timeout(10):
                    return await asyncio.open_connection(address, port)
        raise OSError("no answer")


async def relay(
    reader_1: asyncio.StreamReader,
    writer_1: asyncio.StreamWriter,
    reader_2: asyncio.StreamReader,
    writer_2: asyncio.StreamWriter,
) -> None:
    """Pass everything on in both directions, until both sides have ended."""

    async def copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        writer.write_eof()

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(_quiet(copy(reader_1, writer_2)))
        tasks.create_task(_quiet(copy(reader_2, writer_1)))


async def _quiet(copying: Coroutine[None, None, None]) -> None:
    with contextlib.suppress(OSError):
        await copying


async def main() -> None:
    server = await asyncio.start_unix_server(Exit().handle, SOCKET)
    print("ready", flush=True)
    await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
