"""Takes a picture of one page inside the VM: screenshot.py FOLDER PAGE WIDTH HEIGHT SECONDS

Leaves the picture as base64 text in screenshot.txt, because only text leaves the VM. Prints what
the page wrote to its console, and which of its files are missing.

Like entry.py, it protects nothing: the page is agent code and runs beside it.
"""

import base64
import functools
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

MAX_PICTURE = 740_000
"""As base64 it must fit into the text that a use can leave behind, see entry.py."""
MAX_LOG = 1_000_000
MAX_LINES = 50
CONSOLE = re.compile(r"^\[[^\]]*:CONSOLE:\d+\] (.*)$", re.MULTILINE)

missing: list[str] = []


class Files(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        if code == HTTPStatus.NOT_FOUND and self.path != "/favicon.ico":
            missing.append(f"not found: {self.path[:200]}")


def main() -> None:
    folder, page, width, height, seconds = sys.argv[1:]
    # Over HTTP, because pages cannot load JavaScript modules from files.
    files = functools.partial(Files, directory=folder)
    server = ThreadingHTTPServer(("127.0.0.1", 0), files)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{server.server_port}"
    with tempfile.TemporaryDirectory() as scratch:
        picture, log = Path(scratch, "picture.png"), Path(scratch, "log")
        with log.open("wb") as output:
            browser = subprocess.Popen(  # noqa: S603
                [  # noqa: S607
                    "chromium-headless-shell",
                    "--no-sandbox",  # It cannot start here. The VM is the sandbox.
                    "--disable-gpu",
                    "--disable-dev-shm-usage",
                    "--hide-scrollbars",
                    "--enable-logging=stderr",
                    f"--user-data-dir={scratch}/profile",
                    "--virtual-time-budget=5000",
                    f"--window-size={width},{height}",
                    f"--screenshot={picture}",
                    f"{site}/{quote(page)}",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=output,
                start_new_session=True,
            )
            ended = True
            try:
                browser.wait(int(seconds))
            except subprocess.TimeoutExpired:  # A script that never ends, or a full memory.
                ended = False
                os.killpg(browser.pid, signal.SIGKILL)
                browser.wait()
        with log.open("rb") as written:
            text = written.read(MAX_LOG).decode("utf-8", "replace")
        lines = [line.replace(site, "")[:500] for line in CONSOLE.findall(text)]
        print("\n".join((missing + lines)[:MAX_LINES]))
        if not ended:
            sys.exit(f"the page was not ready after {seconds} seconds")
        if not picture.exists():
            sys.exit("the browser broke down")
        data = picture.read_bytes()
    if len(data) > MAX_PICTURE:
        sys.exit("the picture is too large: choose a smaller width or height")
    Path("screenshot.txt").write_bytes(base64.b64encode(data))


main()
