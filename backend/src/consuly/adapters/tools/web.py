"""The `ping` and `fetch` modules: read-only requests to public sites on the admin's list.

Agents choose the URLs, and pages can trick agents, so every request is hostile until checked:
it must not reach anything inside our network. See docs/adr/0009-tools.md.
"""

import asyncio
import ipaddress
import re
import socket
import ssl
import time
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Annotated
from urllib.parse import urljoin
from uuid import UUID

import httpx
from pydantic import Field, TypeAdapter

from consuly.adapters.tools.config import FetchModule, Mode, WebModule, matches
from consuly.application.ports import ToolOutput
from consuly.domain.redaction import Json

MAX_REDIRECTS = 5
MAX_SECONDS = 30
MAX_PER_SITE = 4
"""Requests at the same time, so that a large crew does not flood a site."""
_MAX_URL = 2000
_TEXT = re.compile(r"text/|application/([a-z0-9.+-]+\+)?(json|xml)\b|application/javascript\b")
_REDIRECTS = frozenset({301, 302, 303, 307, 308})

type Resolve = Callable[[str, int], Awaitable[Sequence[str]]]


class Refused(Exception):
    """Outside the limits. The message is written for the agent."""


@dataclass(frozen=True, slots=True)
class Page:
    """Arguments of both modules."""

    url: Annotated[str, Field(description="A complete address that starts with https://")]


_PAGE = TypeAdapter(Page)


def is_public(address: str) -> bool:
    """Whether this is an ordinary address on the internet, and nothing of ours."""
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        # Only the range for ordinary hosts. Others can carry a private IPv4 address inside.
        return ip.is_global and ip in ipaddress.IPv6Network("2000::/3")
    # Azure serves its hosts' internals at one address that looks public.
    return ip.is_global and not ip.is_multicast and address != "168.63.129.16"


async def resolve(host: str, port: int) -> Sequence[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(address[0]) for *_, address in found))


class Sites:
    """Makes the requests. `ping` and `fetch` share it, and with it the places at each site."""

    def __init__(
        self,
        resolve: Resolve = resolve,
        is_public: Callable[[str], bool] = is_public,
        ports: frozenset[int] = frozenset({80, 443}),
        verify: ssl.SSLContext | None = None,
    ) -> None:
        self._resolve = resolve
        self._is_public = is_public
        self._ports = ports
        self._verify = verify or httpx.create_ssl_context(trust_env=False)
        self._places: dict[str, asyncio.Semaphore] = {}

    def slot(self, host: str) -> AbstractAsyncContextManager[None]:
        return self._places.setdefault(host, asyncio.Semaphore(MAX_PER_SITE))

    def check(self, url: str, domains: Sequence[str]) -> httpx.URL:
        """The parsed address, if the list allows it. Raises Refused."""
        try:
            parsed = httpx.URL(url)
        except (httpx.InvalidURL, ValueError):
            raise Refused("this is not a valid URL") from None
        if len(url) > _MAX_URL:
            raise Refused(f"a URL can have at most {_MAX_URL} characters")
        if parsed.scheme not in ("http", "https") or not parsed.host:
            raise Refused("only http:// and https:// addresses are possible")
        if parsed.userinfo:
            raise Refused("a URL cannot hold a name or password")
        if _port(parsed) not in self._ports:
            raise Refused("only the ports 80 and 443 are possible")
        host = _host(parsed)
        if not matches(host, domains):
            raise Refused(f"{host} is not on the list of allowed domains: {', '.join(domains)}")
        return parsed

    @asynccontextmanager
    async def open(
        self, method: str, url: str, domains: Sequence[str]
    ) -> AsyncIterator[tuple[str, httpx.Response]]:
        """The final address and its answer. Every redirect passes the same checks."""
        for _ in range(MAX_REDIRECTS + 1):
            parsed = self.check(url, domains)
            async with self._send(method, parsed) as response:
                target = response.headers.get("location")
                if response.status_code not in _REDIRECTS or not target:
                    yield url, response
                    return
            url = urljoin(url, target)
        raise Refused(f"more than {MAX_REDIRECTS} redirects")

    @asynccontextmanager
    async def _send(self, method: str, url: httpx.URL) -> AsyncIterator[httpx.Response]:
        host = _host(url)
        try:
            addresses = await self._resolve(host, _port(url))
        except (OSError, UnicodeError):
            raise Refused(f"the name {host} was not found") from None
        if not addresses or not all(self._is_public(address) for address in addresses):
            raise Refused(f"{host} is not a public site")
        # A new client each time: no cookies, and no connection shared between two names.
        # Environment variables such as HTTPS_PROXY are ignored.
        async with httpx.AsyncClient(verify=self._verify, trust_env=False) as client:
            tried = addresses[:3]
            for address in tried:
                # Connects to the address that was checked. Asking the DNS again could give
                # another one. The certificate is still checked against the name.
                request = client.build_request(
                    method,
                    url.copy_with(host=address),
                    headers={
                        "Host": url.netloc.decode("ascii"),
                        "User-Agent": "consuly-agent",
                        "Accept-Encoding": "gzip",
                    },
                    extensions={"sni_hostname": host},
                    timeout=10,
                )
                try:
                    response = await client.send(request, stream=True)
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    if address == tried[-1]:
                        raise
                    continue
                try:
                    yield response
                finally:
                    await response.aclose()
                return


@dataclass(frozen=True)
class _WebTool:
    limits: WebModule
    sites: Sites
    arguments: type = field(default=Page, init=False)
    max_seconds: int = field(default=MAX_SECONDS, init=False)
    repeatable: bool = field(default=True, init=False)
    shows_images: bool = field(default=False, init=False)

    @property
    def max_uses(self) -> int:
        return self.limits.max_uses

    @property
    def needs_approval(self) -> bool:
        return self.limits.mode is Mode.APPROVAL

    @property
    def policy(self) -> str:
        return self.limits.policy

    @property
    def _where(self) -> str:
        if "*" in self.limits.domains:
            return "Works for public sites only."
        return f"Works only for these domains: {', '.join(self.limits.domains)}."

    def check(self, arguments: Mapping[str, Json]) -> str | None:
        try:
            self.sites.check(_PAGE.validate_python(arguments).url, self.limits.domains)
        except Refused as error:
            return str(error)
        return None

    def slot(self, arguments: Mapping[str, Json]) -> AbstractAsyncContextManager[None]:
        return self.sites.slot(_host(httpx.URL(_PAGE.validate_python(arguments).url)))

    async def run(self, arguments: Mapping[str, Json], call_id: UUID) -> ToolOutput:
        try:
            return await self._visit(_PAGE.validate_python(arguments).url)
        except Refused as error:
            return ToolOutput(False, str(error))
        except httpx.HTTPError as error:
            return ToolOutput(False, f"no answer: {type(error).__name__}")

    async def _visit(self, url: str) -> ToolOutput:
        raise NotImplementedError


@dataclass(frozen=True)
class Ping(_WebTool):
    name: str = field(default="ping", init=False)

    @property
    def description(self) -> str:
        return f"Check whether a web address answers. Gives its status and time. {self._where}"

    async def _visit(self, url: str) -> ToolOutput:
        begun = time.monotonic()
        async with self.sites.open("HEAD", url, self.limits.domains) as (final, response):
            milliseconds = round((time.monotonic() - begun) * 1000)
            text = f"{final} answered with status {response.status_code} in {milliseconds} ms"
            return ToolOutput(True, text)


@dataclass(frozen=True)
class Fetch(_WebTool):
    limits: FetchModule
    name: str = field(default="fetch", init=False)

    @property
    def description(self) -> str:
        return (
            "Read a web page, or another text such as JSON. Gives its text and links. "
            f"It cannot sign in, send forms or run scripts. {self._where}"
        )

    async def _visit(self, url: str) -> ToolOutput:
        async with self.sites.open("GET", url, self.limits.domains) as (final, response):
            kind = response.headers.get("content-type", "").lower()
            head = f"{final}\nStatus {response.status_code}, {kind or 'no content type'}\n"
            if not _TEXT.match(kind):
                return ToolOutput(False, head + "This is not a text.")
            body, complete = await _read(response, self.limits.max_bytes)
            try:
                text = body.decode(response.charset_encoding or "utf-8", "replace")
            except LookupError:
                text = body.decode("utf-8", "replace")
            if "html" in kind:
                text = await asyncio.to_thread(_readable, text, final)
            if not complete:
                head += f"Only the first {self.limits.max_bytes} bytes were read.\n"
            return ToolOutput(response.is_success, f"{head}\n{text}")


def _host(url: httpx.URL) -> str:
    return url.raw_host.decode("ascii").lower().removesuffix(".")


def _port(url: httpx.URL) -> int:
    return url.port or (443 if url.scheme == "https" else 80)


async def _read(response: httpx.Response, limit: int) -> tuple[bytes, bool]:
    """At most `limit` bytes, and whether that is all.

    Unpacks by itself, because httpx has no limit and a small answer can unpack to gigabytes.
    """
    encoding = response.headers.get("content-encoding", "identity").lower()
    if encoding not in ("identity", "gzip"):
        raise Refused(f"the site answered in an unknown encoding: {encoding[:50]}")
    unpacker = zlib.decompressobj(wbits=31) if encoding == "gzip" else None
    body = b""
    async for chunk in response.aiter_raw():
        room = limit + 1 - len(body)
        try:
            body += unpacker.decompress(chunk, room) if unpacker else chunk[:room]
        except zlib.error:
            raise Refused("the answer is damaged") from None
        if len(body) > limit:
            return body[:limit], False
    return body, True


class _Reader(HTMLParser):
    """Keeps what a person would read, and where the links go."""

    HIDDEN = frozenset({"script", "style", "noscript", "template", "svg"})
    BLOCKS = re.compile(
        "address|article|aside|blockquote|br|d[dlt]|div|fieldset|figure|footer|form|h[1-6r]|header"
        "|li|main|nav|[ou]l|option|p|pre|section|table|tbody|title|tr"
    )

    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self._base = base
        self._hidden = 0
        self._link: str | None = None
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.HIDDEN:
            self._hidden += 1
        elif self.BLOCKS.fullmatch(tag):
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" | ")
        elif tag == "a":
            self._link = None
            href = dict(attrs).get("href")
            if href and not href.startswith(("#", "javascript:")):
                try:
                    self._link = urljoin(self._base, href)
                except ValueError:
                    return

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in self.HIDDEN:  # <svg/> hides nothing that follows.
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag in self.HIDDEN:
            self._hidden = max(0, self._hidden - 1)
        elif self.BLOCKS.fullmatch(tag):
            self.parts.append("\n")
        elif tag == "a" and self._link:
            self.parts.append(f" ({self._link})")
            self._link = None

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(re.sub(r"\s+", " ", data))


def _readable(html: str, base: str) -> str:
    reader = _Reader(base)
    reader.feed(html)
    reader.close()
    lines = (" ".join(line.split()) for line in "".join(reader.parts).splitlines())
    return "\n".join(line for line in lines if line)
