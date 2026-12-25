"""The web tools against a local server. No test reaches the internet."""

import asyncio
import gzip
import ssl
import subprocess
import threading
from collections.abc import Iterator, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from uuid import uuid4

import pytest
from pydantic import ValidationError

from consuly.adapters.tools.config import FetchModule, Mode, ToolsFile, WebModule, load_tools
from consuly.adapters.tools.modules import build_tools
from consuly.adapters.tools.web import MAX_PER_SITE, Fetch, Ping, Sites, is_public
from consuly.application.ports import ToolOutput

EXAMPLE = Path(__file__).parents[2] / "config" / "tools.example.toml"
SITE, OTHER, INSIDE = "site.test", "other.test", "inside.test"
PAGE = b"""<html><head><title>Prices</title><style>p {color: red}</style></head><body>
<script>steal()</script><p>Tea   costs <b>3</b> &euro;</p><a href="/more">More</a></body></html>"""


class Site(BaseHTTPRequestHandler):
    seen: list[tuple[str, str, dict[str, str]]]
    lock = threading.Lock()
    running = peak = 0

    def do_GET(self) -> None:
        self.seen.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}))
        port = str(self.server.server_address).split()[-1].strip(")")
        where = unquote(self.path.partition("?")[2])
        match self.path.partition("?")[0]:
            case "/page":
                self.reply(PAGE, "text/html; charset=utf-8", {"Set-Cookie": "id=1"})
            case "/go":
                self.reply(b"", "", {"Location": where.replace("PORT", port)}, 302)
            case "/bomb":
                self.reply(
                    gzip.compress(b"0" * 50_000_000), "text/plain", {"Content-Encoding": "gzip"}
                )
            case "/broken":
                self.reply(b"not gzip", "text/plain", {"Content-Encoding": "gzip"})
            case "/br":
                self.reply(b"x", "text/plain", {"Content-Encoding": "br"})
            case "/image":
                self.reply(b"\x89PNG", "image/png")
            case "/odd":
                self.reply(b"caf\xe9", "text/plain; charset=nonsense")
            case "/slow":
                with self.lock:
                    Site.running += 1
                    Site.peak = max(Site.peak, Site.running)
                threading.Event().wait(0.1)
                with self.lock:
                    Site.running -= 1
                self.reply(b"done", "text/plain")
            case _:
                self.reply(b"nothing here", "text/plain", status=404)

    do_HEAD = do_GET

    def reply(
        self, body: bytes, kind: str, headers: dict[str, str] | None = None, status: int = 200
    ) -> None:
        self.send_response(status)
        for name, value in ({"Content-Type": kind} | (headers or {})).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def port() -> Iterator[int]:
    Site.seen = []
    with ThreadingHTTPServer(("127.0.0.1", 0), Site) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server.server_port
        server.shutdown()


# 127.0.0.1 plays the public site, and 127.0.0.2 something inside our network.
NAMES = {SITE: ["127.0.0.1"], OTHER: ["127.0.0.1"], INSIDE: ["127.0.0.2"]}


async def lookup(host: str, port: int) -> Sequence[str]:
    if host not in NAMES:
        raise OSError
    return NAMES[host]


def sites(port: int, **options: Any) -> Sites:
    options = {"resolve": lookup, "is_public": lambda a: a == "127.0.0.1"} | options
    return Sites(**options, ports=frozenset({port}))


def fetch(port: int, path: str, domains: Sequence[str] = ("*",), **limits: Any) -> ToolOutput:
    module = FetchModule(mode=Mode.AUTOMATIC, domains=tuple(domains), **limits)
    url = path if path.startswith("http") else f"http://{SITE}:{port}{path}"
    return asyncio.run(Fetch(module, sites(port)).run({"url": url}, uuid4()))


def test_a_page_becomes_text_with_links(port: int) -> None:
    output = fetch(port, "/page")
    assert output.succeeded
    assert output.text == (
        f"http://{SITE}:{port}/page\nStatus 200, text/html; charset=utf-8\n\n"
        f"Prices\nTea costs 3 €\nMore (http://{SITE}:{port}/more)"
    )
    [(method, _, headers)] = Site.seen
    assert method == "GET"
    assert headers["host"] == f"{SITE}:{port}"
    assert not {"cookie", "authorization"} & headers.keys()


def test_ping_reports_status_and_time_without_reading(port: int) -> None:
    ping = Ping(WebModule(mode=Mode.AUTOMATIC, domains=(SITE,)), sites(port))
    output = asyncio.run(ping.run({"url": f"http://{SITE}:{port}/gone"}, uuid4()))
    assert output.succeeded
    assert "status 404 in" in output.text
    assert Site.seen[0][0] == "HEAD"


def test_answers_that_are_not_a_good_page(port: int) -> None:
    assert not fetch(port, "/gone").succeeded
    assert "nothing here" in fetch(port, "/gone").text
    assert "not a text" in fetch(port, "/image").text
    assert "damaged" in fetch(port, "/broken").text
    assert "unknown encoding" in fetch(port, "/br").text
    assert "caf\ufffd" in fetch(port, "/odd").text
    assert "not found" in fetch(port, f"http://nowhere.test:{port}/").text


def test_a_small_answer_cannot_unpack_to_a_huge_one(port: int) -> None:
    output = fetch(port, "/bomb", max_bytes=1000)
    assert "Only the first 1000 bytes were read." in output.text
    assert output.text.count("0" * 1000) == 1
    assert "0" * 1001 not in output.text


def test_every_redirect_is_checked(port: int) -> None:
    assert "Tea" in fetch(port, "/go?/page").text
    assert "Tea" in fetch(port, f"/go?http://{OTHER}:PORT/page", (SITE, OTHER)).text
    Site.seen.clear()
    for target, reason in (
        (f"http://{OTHER}:PORT/page", "not on the list"),
        ("file:///etc/passwd", "only http"),
        (f"http://{SITE}:1/", "ports"),
    ):
        assert reason in fetch(port, f"/go?{target}", (SITE,)).text
    assert "not a public site" in fetch(port, f"/go?http://{INSIDE}:PORT/page").text
    assert "/page" not in [path for _, path, _ in Site.seen]


def test_redirects_end(port: int) -> None:
    url = f"http://{SITE}:{port}/loop"

    # A page that redirects to itself.
    original = Site.do_GET

    def loop(self: Site) -> None:
        self.seen.append((self.command, self.path, {}))
        self.reply(b"", "", {"Location": url}, 302)

    Site.do_GET = loop  # type: ignore[method-assign]
    try:
        assert "more than 5 redirects" in fetch(port, "/loop").text
    finally:
        Site.do_GET = original  # type: ignore[method-assign]
    assert len(Site.seen) == 6


def test_a_name_that_changes_after_the_check_gains_nothing(port: int) -> None:
    answers = [["127.0.0.1"], ["127.0.0.2"]]

    async def changing(host: str, port: int) -> Sequence[str]:
        return answers.pop(0)

    module = FetchModule(mode=Mode.AUTOMATIC, domains=("*",))
    tool = Fetch(module, sites(port, resolve=changing))
    url = {"url": f"http://{SITE}:{port}/page"}
    assert "Tea" in asyncio.run(tool.run(url, uuid4())).text
    assert len(answers) == 1  # Asked once: the connection used the address that was checked.
    assert "not a public site" in asyncio.run(tool.run(url, uuid4())).text


def test_one_private_address_among_public_ones_is_enough_to_refuse(port: int) -> None:
    async def mixed(host: str, port: int) -> Sequence[str]:
        return ["127.0.0.1", "127.0.0.2"]

    tool = Fetch(FetchModule(mode=Mode.AUTOMATIC, domains=("*",)), sites(port, resolve=mixed))
    output = asyncio.run(tool.run({"url": f"http://{SITE}:{port}/page"}, uuid4()))
    assert "not a public site" in output.text
    assert Site.seen == []


def test_proxy_variables_are_ignored(port: int, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    assert "Tea" in fetch(port, "/page").text


def test_the_certificate_must_match_the_name(tmp_path: Path) -> None:
    key, certificate = tmp_path / "key.pem", tmp_path / "cert.pem"
    subprocess.run(  # noqa: S603
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",  # noqa: S607
         "-nodes", "-days", "2", "-subj", "/CN=test", "-addext", f"subjectAltName=DNS:{SITE}",
         "-keyout", key, "-out", certificate],
        check=True, capture_output=True,
    )  # fmt: skip
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate, key)
    Site.seen = []
    with ThreadingHTTPServer(("127.0.0.1", 0), Site) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_port
        trusting = ssl.create_default_context(cafile=certificate)
        module = FetchModule(mode=Mode.AUTOMATIC, domains=("*",))

        def visit(host: str, verify: ssl.SSLContext | None) -> str:
            tool = Fetch(module, sites(port, verify=verify))
            return asyncio.run(tool.run({"url": f"https://{host}:{port}/page"}, uuid4())).text

        assert "Tea" in visit(SITE, trusting)
        assert "no answer: ConnectError" in visit(OTHER, trusting)
        assert "no answer: ConnectError" in visit(SITE, None)
        server.shutdown()


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "0.0.0.0",  # noqa: S104
        "100.64.0.1", "100.100.100.200", "168.63.129.16", "224.0.0.1", "255.255.255.255",
        "::", "::1", "fe80::1", "fe80::1%eth0", "fd00:ec2::254", "ff02::1", "::ffff:10.0.0.1",
        "::ffff:8.8.8.8", "::10.0.0.1", "64:ff9b::a00:1", "2002:a00:1::", "2001:0:1::1",
    ],
)  # fmt: skip
def test_private_addresses_are_refused(address: str) -> None:
    assert not is_public(address)


@pytest.mark.parametrize("address", ["8.8.8.8", "2606:4700::1111"])
def test_public_addresses_are_allowed(address: str) -> None:
    assert is_public(address)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/", "http://2130706433/", "http://0x7f.1/", "http://[::1]/",
        "http://[::ffff:127.0.0.1]/", "http://localhost/", "http://169.254.169.254/latest/",
    ],
)  # fmt: skip
def test_other_ways_to_write_a_local_address_are_refused(url: str) -> None:
    # With the real name lookup and the real rule.
    tool = Fetch(FetchModule(mode=Mode.AUTOMATIC, domains=("*",)), Sites())
    output = asyncio.run(tool.run({"url": url}, uuid4()))
    assert not output.succeeded
    assert "not a public site" in output.text or "was not found" in output.text


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://example.com/a?b=c", True),
        ("https://EXAMPLE.com./", True),
        ("https://www.example.com/", False),
        ("https://a.b.example.org:443/", True),
        ("https://example.org/", False),
        ("https://badexample.org/", False),
        ("https://example.com.evil.test/", False),
        ("https://example.com@evil.test/", False),
        ("https://user:secret@example.com/", False),
        ("https://example.com:8080/", False),
        ("ftp://example.com/", False),
        ("/etc/passwd", False),
        ("https://", False),
        ("http://[/", False),
        ("https://example.com/" + "a" * 2000, False),
    ],
)
def test_only_listed_domains_pass(url: str, allowed: bool) -> None:
    module = FetchModule(mode=Mode.AUTOMATIC, domains=("example.com", "*.example.org"))
    problem = Fetch(module, Sites()).check({"url": url})
    assert (problem is None) == allowed
    assert "secret" not in (problem or "")


def test_a_large_crew_does_not_flood_a_site(port: int) -> None:
    Site.peak = 0
    tool = Fetch(FetchModule(mode=Mode.AUTOMATIC, domains=("*",)), sites(port))
    url = {"url": f"http://{SITE}:{port}/slow"}

    async def one() -> ToolOutput:
        async with tool.slot(url):
            return await tool.run(url, uuid4())

    async def many() -> list[ToolOutput]:
        return await asyncio.gather(*(one() for _ in range(20)))

    assert all(output.succeeded for output in asyncio.run(many()))
    assert Site.peak == MAX_PER_SITE


def test_the_file_decides_which_tools_exist(tmp_path: Path) -> None:
    assert build_tools(load_tools(EXAMPLE)) == []
    assert build_tools(ToolsFile()) == []
    file = tmp_path / "tools.toml"
    file.write_text('[fetch]\nmode = "automatic"\ndomains = ["Example.com"]\nmax_uses = 3\n')
    [tool] = build_tools(load_tools(file))
    assert (tool.name, tool.max_uses) == ("fetch", 3)
    assert tool.description.endswith("Works only for these domains: example.com.")
    old = tool.policy
    file.write_text('[fetch]\nmode = "automatic"\ndomains = ["*"]\nmax_uses = 3\n')
    assert build_tools(load_tools(file))[0].policy != old


@pytest.mark.parametrize(
    "text",
    [
        '[fetch]\nmode = "automatic"',
        '[fetch]\nmode = "on"\ndomains = ["*"]',
        '[fetch]\nmode = "automatic"\ndomains = ["https://example.com"]',
        '[fetch]\nmode = "automatic"\ndomains = ["*example.com"]',
        '[fetch]\ndomain = ["example.com"]',
        '[shell]\nmode = "automatic"',
        '[ping]\nmode = "automatic"\ndomains = ["*"]\nmax_uses = 0',
    ],
)
def test_mistakes_in_the_file_are_refused(tmp_path: Path, text: str) -> None:
    file = tmp_path / "tools.toml"
    file.write_text(text)
    with pytest.raises(ValidationError):
        load_tools(file)
