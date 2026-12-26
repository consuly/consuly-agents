"""The `screenshot` module: shows an agent how a page it built looks. See docs/adr/0014.

The browser runs in a VM of its own, like all agent code, because the page is agent code.
"""

import base64
import shlex
import struct
from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Annotated
from uuid import UUID

from pydantic import Field, TypeAdapter

from consuly.adapters.tools.config import Mode, ScreenshotModule
from consuly.adapters.tools.sandbox import File, Result, Sandbox, cut, problem_with
from consuly.application.ports import Picture, ToolOutput
from consuly.domain.redaction import Json

SCRIPT = "/usr/local/lib/consuly/screenshot.py"
FOLDER = ".consuly-site"
"""The sandbox does not send this folder back, which leaves all the room to the picture."""
PAGE_SECONDS = 15
MAX_PIXELS = 4_000_000
MAX_NOTES = 4_000
_SPARE_SECONDS = 15
"""For the browser to be ended and the picture to be written."""
_MARGIN_SECONDS = 60
"""For the VM to start and to be removed."""


@dataclass(frozen=True, slots=True)
class Page:
    """Arguments of the screenshot tool."""

    start_from: Annotated[
        list[str],
        Field(
            min_length=1,
            max_length=5,
            description="Identifiers from 'stored_files' that hold the page and what it needs",
        ),
    ]
    page: Annotated[
        str, Field(max_length=200, description="One of these files, such as dist/index.html")
    ]
    width: Annotated[int, Field(ge=320, le=1920, description="Such as 390 for a phone")] = 1280
    height: Annotated[int, Field(ge=320, le=3000, description="More shows more of the page")] = 800


_PAGE = TypeAdapter(Page)


@dataclass(frozen=True)
class Screenshot:
    limits: ScreenshotModule
    sandbox: Sandbox
    name: str = field(default="screenshot", init=False)
    arguments: type = field(default=Page, init=False)
    repeatable: bool = field(default=True, init=False)
    shows_images: bool = field(default=True, init=False)

    @property
    def description(self) -> str:
        wait = " A person decides about each use before it runs." if self.needs_approval else ""
        return (
            "Look at a web page that you or another agent built. Opens one of the stored files in "
            "Chromium, and gives you a picture, the messages of its console and the files that it "
            "did not find. There is no network: fonts, scripts and images from other sites are "
            "missing, so store what the page needs. Nothing is installed or built: use 'code' "
            f"for that first. The page has {PAGE_SECONDS} seconds. You see your last two "
            f"pictures. Other workers do not, so describe what they need to know.{wait}"
        )

    @property
    def needs_approval(self) -> bool:
        return self.limits.mode is Mode.APPROVAL

    @property
    def max_uses(self) -> int:
        return self.limits.max_uses

    @property
    def max_seconds(self) -> int:
        return PAGE_SECONDS + _SPARE_SECONDS + _MARGIN_SECONDS

    @property
    def policy(self) -> str:
        return self.limits.policy

    def check(self, arguments: Mapping[str, Json]) -> str | None:
        page = _PAGE.validate_python(arguments)
        if page.width * page.height > MAX_PIXELS:
            return f"width times height can be at most {MAX_PIXELS}"
        return problem_with([File(page.page, "")])

    def slot(self, arguments: Mapping[str, Json]) -> AbstractAsyncContextManager[None]:
        return self.sandbox.places

    async def run(self, arguments: Mapping[str, Json], call_id: UUID) -> ToolOutput:
        page = _PAGE.validate_python({**arguments, "start_from": ["stored"]})
        stored = arguments.get("start_from")
        texts = dict(stored) if isinstance(stored, Mapping) else {}
        if page.page not in texts:
            return ToolOutput(False, f"it did not run: {page.page} is not in the stored files")
        if problem := problem_with([File(path, str(text)) for path, text in texts.items()]):
            return ToolOutput(False, f"it did not run: with the stored files, {problem}")
        words = [SCRIPT, FOLDER, page.page, str(page.width), str(page.height), str(PAGE_SECONDS)]
        result = await self.sandbox.run(
            f"python3 -I {shlex.join(words)}",
            [File(f"{FOLDER}/{path}", str(text)) for path, text in texts.items()],
            PAGE_SECONDS + _SPARE_SECONDS,
            timeout=self.max_seconds,
        )
        if isinstance(result, str):
            return ToolOutput(False, result)
        notes = result.stdout.strip()
        console = f"\n\nConsole and missing files:\n{cut(notes, MAX_NOTES)}" if notes else ""
        if result.exit_code != 0:
            reason = cut(result.stderr.strip(), 500) or "the browser did not end"
            return ToolOutput(False, f"No picture: {reason}{console}")
        picture = _picture(result, page)
        if picture is None:
            return ToolOutput(False, f"No picture: the sandbox gave no valid one{console}")
        head = f"A picture of {page.page}, {page.width} by {page.height} pixels."
        return ToolOutput(True, head + console, image=picture)


def _picture(result: Result, page: Page) -> Picture | None:
    """Only a PNG of the size that was asked for: the page shares the VM and could forge it.

    We do not decode it. Only the header is read here.
    """
    try:
        [text] = [file.text for file in result.files if file.path == "screenshot.txt"]
        png = base64.b64decode(text, validate=True)
        size = struct.unpack(">II", png[16:24])
    except (ValueError, struct.error):
        return None
    if png[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" or size != (page.width, page.height):
        return None
    return Picture(png, page.width, page.height)
