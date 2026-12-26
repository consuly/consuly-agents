"""The `email` module: plain text to people on the admin's list. See docs/adr/0010."""

import asyncio
import smtplib
import ssl
from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import format_datetime, localtime
from typing import Annotated
from uuid import UUID

from pydantic import Field, TypeAdapter

from consuly.adapters.tools.config import EmailModule, Mode, is_address, may_receive
from consuly.application.ports import ToolOutput
from consuly.domain.redaction import Json

IMPLICIT_TLS_PORT = 465
_STEP_SECONDS = 15
_MAX_PARALLEL = 4


@dataclass(frozen=True, slots=True)
class Letter:
    """Arguments of the email tool."""

    to: Annotated[list[str], Field(min_length=1, max_length=10, description="Plain addresses")]
    subject: Annotated[str, Field(min_length=1, max_length=200)]
    body: Annotated[str, Field(min_length=1, max_length=20_000, description="Plain text")]


_LETTER = TypeAdapter(Letter)


@dataclass(frozen=True)
class Email:
    limits: EmailModule
    password: str | None = field(default=None, repr=False)
    tls: ssl.SSLContext = field(default_factory=ssl.create_default_context, repr=False)
    name: str = field(default="email", init=False)
    arguments: type = field(default=Letter, init=False)
    max_seconds: int = field(default=60, init=False)
    repeatable: bool = field(default=False, init=False)
    shows_images: bool = field(default=False, init=False)
    _places: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(_MAX_PARALLEL), init=False, repr=False
    )

    @property
    def description(self) -> str:
        who = "anyone" if "*" in self.limits.recipients else ", ".join(self.limits.recipients)
        wait = " A person decides about each email before it goes." if self.needs_approval else ""
        return (
            f"Send an email in plain text, without attachments. Possible recipients: {who}.{wait}"
        )

    @property
    def needs_approval(self) -> bool:
        return self.limits.mode is Mode.APPROVAL

    @property
    def max_uses(self) -> int:
        return self.limits.max_uses

    @property
    def policy(self) -> str:
        return self.limits.policy

    def check(self, arguments: Mapping[str, Json]) -> str | None:
        letter = _LETTER.validate_python(arguments)
        for address in letter.to:
            if not is_address(address):
                return "each recipient must be one plain address, such as ana@example.com"
            if not may_receive(address, self.limits.recipients):
                return f"{address} is not on the list of allowed recipients"
        # A line break could add headers, such as another recipient.
        if not letter.subject.isprintable():
            return "the subject must be one line of ordinary text"
        return None

    def slot(self, arguments: Mapping[str, Json]) -> AbstractAsyncContextManager[None]:
        return self._places

    async def run(self, arguments: Mapping[str, Json], call_id: UUID) -> ToolOutput:
        letter = _LETTER.validate_python(arguments)
        domain = self.limits.sender.rpartition("@")[2]
        message = EmailMessage()
        message["From"] = self.limits.sender
        message["To"] = ", ".join(letter.to)
        message["Subject"] = letter.subject
        message["Date"] = format_datetime(localtime())
        message["Message-ID"] = f"<{call_id}@{domain}>"
        message["Auto-Submitted"] = "auto-generated"
        message.set_content(letter.body)
        return await asyncio.to_thread(self._send, message, domain)

    def _send(self, message: EmailMessage, domain: str) -> ToolOutput:
        """Says that it failed only if nothing was sent. Raises if nobody can know."""
        try:
            server = self._connect(domain)
        except smtplib.SMTPAuthenticationError:
            return ToolOutput(False, "not sent: the mail server refused our login")
        except (smtplib.SMTPException, OSError) as error:
            return ToolOutput(False, f"not sent: no secure connection ({type(error).__name__})")
        try:
            refused = server.send_message(message)
        except smtplib.SMTPRecipientsRefused:
            return ToolOutput(False, "not sent: the mail server refused every recipient")
        except smtplib.SMTPResponseException as error:
            return ToolOutput(False, f"not sent: the mail server answered {error.smtp_code}")
        finally:
            # A problem while saying goodbye does not change what happened.
            with suppress(smtplib.SMTPException, OSError):
                server.quit()
            server.close()
        if refused:
            return ToolOutput(True, f"sent, but the server refused: {', '.join(refused)}")
        return ToolOutput(True, "sent: the mail server accepted it")

    def _connect(self, domain: str) -> smtplib.SMTP:
        host, port = self.limits.smtp_host, self.limits.smtp_port
        if port == IMPLICIT_TLS_PORT:
            server: smtplib.SMTP = smtplib.SMTP_SSL(
                host, port, domain, timeout=_STEP_SECONDS, context=self.tls
            )
        else:
            server = smtplib.SMTP(host, port, domain, timeout=_STEP_SECONDS)
        try:
            if port != IMPLICIT_TLS_PORT:
                server.starttls(context=self.tls)  # Raises if the server does not offer it.
            if self.limits.username is not None and self.password is not None:
                server.login(self.limits.username, self.password)
        except BaseException:
            server.close()
            raise
        return server
