"""The email tool against a local server. No test sends a real email."""

import asyncio
import socketserver
import ssl
import threading
from base64 import b64decode
from collections.abc import Iterator
from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from certificate import create
from consuly.adapters.tools.config import load_tools
from consuly.adapters.tools.email import Email
from consuly.adapters.tools.modules import ToolConfigError, build_tools
from consuly.application.ports import ToolOutput

PASSWORD = "a-mail-password"
FILE = """
[email]
mode = "{mode}"
recipients = [{recipients}]
from = "agents@example.com"
smtp_host = "localhost"
smtp_port = {port}
username = "agents"
password_env = "SMTP_PASSWORD"
"""


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    context: ssl.SSLContext

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Conversation)
        self.letters: list[EmailMessage] = []
        self.recipients: list[str] = []
        self.logins: list[str] = []
        self.offers_tls = True
        self.fails = ""


class Conversation(socketserver.StreamRequestHandler):
    server: Server

    def say(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self) -> None:
        server, secure = self.server, False
        self.say("220 test")
        while line := self.rfile.readline().decode().strip():
            verb = line.upper().split(" ")[0]
            if server.fails and line.upper().startswith(server.fails):
                self.say("550 no")
            elif verb == "EHLO":
                self.say("250-test")
                self.say("250 AUTH PLAIN" if secure else "250 STARTTLS" * server.offers_tls)
            elif verb == "STARTTLS":
                self.say("220 go")
                self.request = server.context.wrap_socket(self.request, server_side=True)
                self.setup()
                secure = True
            elif verb == "AUTH":
                assert secure
                server.logins.append(b64decode(line.split(" ")[2]).decode())
                self.say("235 welcome")
            elif verb == "RCPT":
                server.recipients.append(line.split("<")[1].split(">")[0])
                self.say("250 fine")
            elif verb == "DATA":
                self.say("354 go on")
                body = b""
                while (part := self.rfile.readline()) != b".\r\n":
                    body += part.removeprefix(b".")
                letter = message_from_bytes(body, policy=policy.default)
                assert isinstance(letter, EmailMessage)
                server.letters.append(letter)
                if server.fails == "SILENTLY":
                    return  # The email was taken, but the client never learns it.
                self.say("550 no" if server.fails == "CONTENT" else "250 taken")
            elif verb == "QUIT":
                return  # Rude, but this must not change the result.
            else:
                self.say("250 fine")


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    certificate, key = create(tmp_path, "localhost")
    with Server() as server:
        server.context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        server.context.load_cert_chain(certificate, key)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


def tool(tmp_path: Path, port: int = 587, recipients: str = '"*@example.com"') -> Email:
    file = tmp_path / "tools.toml"
    file.write_text(FILE.format(mode="automatic", recipients=recipients, port=port))
    certificate = tmp_path / "cert.pem"
    trust = ssl.create_default_context(cafile=certificate if certificate.exists() else None)
    return Email(load_tools(file).email, PASSWORD, trust)


def letter(**changes: Any) -> dict[str, Any]:
    return {"to": ["ana@example.com"], "subject": "Résumé 漢", "body": "Hi\n.\nBye"} | changes


def send(email: Email, **changes: Any) -> ToolOutput:
    arguments = letter(**changes)
    assert email.check(arguments) is None
    return asyncio.run(email.run(arguments, uuid4()))


def test_an_email_arrives_as_written(server: Server, tmp_path: Path) -> None:
    email = tool(tmp_path, server.server_address[1])
    id = uuid4()
    arguments = letter(to=["ana@example.com", "Bo@example.com"])
    output = asyncio.run(email.run(arguments, id))
    assert output == ToolOutput(True, "sent: the mail server accepted it")
    [received] = server.letters
    assert received["From"] == "agents@example.com"
    assert received["To"] == "ana@example.com, Bo@example.com"
    assert received["Subject"] == "Résumé 漢"
    assert received["Message-ID"] == f"<{id}@example.com>"
    assert received["Auto-Submitted"] == "auto-generated"
    assert received.get_content_type() == "text/plain"
    assert received.get_content().splitlines() == ["Hi", ".", "Bye"]
    assert server.recipients == ["ana@example.com", "Bo@example.com"]
    assert server.logins == [f"\0agents\0{PASSWORD}"]
    assert not email.repeatable
    assert PASSWORD not in repr(email)


@pytest.mark.parametrize("fails", ["AUTH", "MAIL", "RCPT", "DATA", "CONTENT", "STARTTLS"])
def test_a_refusal_means_that_nothing_was_sent(server: Server, tmp_path: Path, fails: str) -> None:
    server.fails = fails
    output = send(tool(tmp_path, server.server_address[1]))
    assert not output.succeeded
    assert output.text.startswith("not sent:")


def test_a_lost_answer_is_not_called_a_failure(server: Server, tmp_path: Path) -> None:
    server.fails = "SILENTLY"
    with pytest.raises(OSError, match="closed"):  # The run then records "unknown".
        send(tool(tmp_path, server.server_address[1]))
    assert len(server.letters) == 1


def test_no_password_or_email_without_a_trusted_connection(server: Server, tmp_path: Path) -> None:
    port = server.server_address[1]
    trusting = tool(tmp_path, port)
    stranger = Email(trusting.limits, PASSWORD, ssl.create_default_context())
    assert "no secure connection" in send(stranger).text
    server.offers_tls = False
    assert "no secure connection" in send(trusting).text
    server.shutdown()
    server.server_close()
    assert "no secure connection" in send(trusting).text
    assert server.logins == []
    assert server.letters == []


@pytest.mark.parametrize(
    ("changes", "allowed"),
    [
        ({}, True),
        ({"to": ["OPS@Partner.test"]}, True),
        ({"to": ["ana@example.com", "eve@evil.test"]}, False),
        ({"to": ["other@partner.test"]}, False),
        ({"to": ["ana@sub.example.com"]}, False),
        ({"to": ["ana@example.com, eve@evil.test"]}, False),
        ({"to": ["eve@evil.test,ana@example.com"]}, False),
        ({"to": ["Eve <eve@evil.test> ana@example.com"]}, False),
        ({"to": ["ana@example.com\nBcc: eve@evil.test"]}, False),
        ({"to": ["*@example.com"]}, False),
        ({"to": ["@example.com"]}, False),
        ({"subject": "Hi\r\nBcc: eve@evil.test"}, False),
        ({"subject": "Hi\u2028there"}, False),
    ],
)
def test_only_listed_people_and_plain_headers(
    tmp_path: Path, changes: dict[str, Any], allowed: bool
) -> None:
    email = tool(tmp_path, recipients='"*@example.com", "ops@partner.test"')
    assert (email.check(letter(**changes)) is None) == allowed


def test_the_admin_chooses_between_off_approval_and_automatic(tmp_path: Path) -> None:
    file = tmp_path / "tools.toml"
    env = {"SMTP_PASSWORD": PASSWORD}
    for mode, approval in (("approval", True), ("automatic", False)):
        file.write_text(FILE.format(mode=mode, recipients='"a@example.com"', port=587))
        [email] = build_tools(load_tools(file), env)
        assert email.needs_approval is approval
        assert email.max_uses == 20
    with pytest.raises(ToolConfigError, match="SMTP_PASSWORD"):
        build_tools(load_tools(file), {})
    file.write_text(FILE.format(mode="off", recipients="", port=587))
    assert build_tools(load_tools(file), {}) == []
    file.write_text(FILE.format(mode="approval", recipients='"*"', port=587))
    [email] = build_tools(load_tools(file), env)
    assert email.check(letter(to=["anyone@any.test"])) is None


@pytest.mark.parametrize(
    ("mode", "recipients", "extra"),
    [
        ("automatic", '"*"', ""),
        ("approval", "", ""),
        ("approval", '"example.com"', ""),
        ("approval", '"*@*"', ""),
        ("approval", '"a@example.com"', 'password = "pasted"'),
    ],
)
def test_unsafe_email_settings_are_refused(
    tmp_path: Path, mode: str, recipients: str, extra: str
) -> None:
    file = tmp_path / "tools.toml"
    file.write_text(FILE.format(mode=mode, recipients=recipients, port=587) + extra)
    with pytest.raises(ValidationError) as error:
        load_tools(file)
    assert "pasted" not in str(error.value)
