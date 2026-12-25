"""Runs one command inside the VM: a request on stdin, a result on stdout, both JSON.

It protects nothing, because the command runs beside it. The VM and the runner do that.
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import IO

KEPT = 100_000
"""Bytes kept of the start and of the end of each output."""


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
        result = {"exit_code": exit_code, "stdout": kept(out), "stderr": kept(err)}
    json.dump(result, sys.stdout)


main()
