"""Runs one command inside the VM: a request on stdin, a result on stdout, both JSON.

It protects nothing, because the command runs beside it. The VM and the runner do that.
"""

import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import IO

KEPT = 100_000
"""Bytes kept of the start and of the end of each output."""
MAX_FILES = 200
MAX_FILES_SIZE = 1_000_000
"""As JSON, for all files together."""
SKIPPED = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "node_modules",
}


def text_of(path: str, room: int) -> str | None:
    """None for anything but a text file that fits."""
    try:
        status = os.lstat(path)
        if not stat.S_ISREG(status.st_mode) or status.st_size > room:
            return None
        text = Path(path).read_bytes().decode()
    except (OSError, ValueError):
        return None
    return None if "\0" in text or len(json.dumps(text)) > room else text


def folder() -> tuple[list[dict[str, str]], int]:
    """The text files in the working folder, and how many others there are."""
    files: list[dict[str, str]] = []
    left_out, room = 0, MAX_FILES_SIZE
    for place, folders, names in os.walk("."):
        folders[:] = sorted(set(folders) - SKIPPED)
        for name in sorted(names):
            path = os.path.normpath(os.path.join(place, name))
            fits = len(files) < MAX_FILES and len(path) <= 200 and path.isprintable()
            text = text_of(path, room) if fits else None
            if text is None:
                left_out += 1
            else:
                room -= len(json.dumps(text))
                files.append({"path": path, "text": text})
    return files, left_out


def kept(output: IO[bytes]) -> str:
    size = output.seek(0, os.SEEK_END)
    output.seek(0)
    if size <= 2 * KEPT:
        return output.read().decode("utf-8", "replace")
    start = output.read(KEPT)
    output.seek(-KEPT, os.SEEK_END)
    cut = f"\n[{size - 2 * KEPT} bytes left out]\n".encode()
    return (start + cut + output.read()).decode("utf-8", "replace")


def main() -> None:
    request = json.load(sys.stdin)
    for file in request["files"]:
        path = Path(file["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(file["text"], "utf-8")
    # Files, not pipes: a flood fills the VM's small /tmp instead of our memory, and a process
    # that stays behind cannot keep us waiting.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(  # noqa: S603
            ["bash", "-c", request["command"]],  # noqa: S607
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        exit_code: int | None
        try:
            exit_code = process.wait(request["seconds"])
        except subprocess.TimeoutExpired:
            exit_code = None
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        files, left_out = folder()
        result = {
            "exit_code": exit_code,
            "stdout": kept(out),
            "stderr": kept(err),
            "files": files,
            "left_out": left_out,
        }
    json.dump(result, sys.stdout)


main()
