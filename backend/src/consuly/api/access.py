"""One shared password for the whole application. See docs/adr/0006-access.md."""

import base64
import binascii
import hmac

from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

OPEN_PATHS = frozenset({"/healthz", "/readyz"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MAX_NAME_LENGTH = 64


class PasswordGate:
    """Refuses every request without the password, before any route or file is reached."""

    def __init__(self, app: ASGIApp, password: str) -> None:
        self._app = app
        self._password = password.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan" or (scope["type"] == "http" and scope["path"] in OPEN_PATHS):
            await self._app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return

        headers = Headers(scope=scope)
        person = self._person(headers.get("authorization", ""))
        if person is None:
            refusal = PlainTextResponse(
                "Enter your name and the Consuly password.\n",
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="Consuly", charset="UTF-8"'},
            )
            await refusal(scope, receive, send)
            return
        if scope["method"] not in SAFE_METHODS and _from_another_site(headers):
            refusal = PlainTextResponse("Refused: sent by another site.\n", status_code=403)
            await refusal(scope, receive, send)
            return
        # A claimed name, not a proven identity: everyone shares the password.
        scope.setdefault("state", {})["person"] = person
        await self._app(scope, receive, send)

    def _person(self, authorization: str) -> str | None:
        """The name given with the right password, or None."""
        scheme, _, encoded = authorization.partition(" ")
        if scheme.lower() != "basic":
            return None
        try:
            decoded = base64.b64decode(encoded, validate=True).decode()
        except (binascii.Error, ValueError):
            return None
        name, _, password = decoded.partition(":")
        if not hmac.compare_digest(password.encode(), self._password):
            return None
        name = name.strip()
        return name if name.isprintable() and 0 < len(name) <= MAX_NAME_LENGTH else None


def _from_another_site(headers: Headers) -> bool:
    """Browsers send the saved password by themselves, even for another site's form.

    They also name that site in Origin. Tools such as curl send no Origin.
    """
    origin = headers.get("origin")
    return origin is not None and origin.partition("://")[2] != headers.get("host")
