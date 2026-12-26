#!/usr/bin/python3 -I
"""Runs agent code in Kata VMs. A root service, reached only through its Unix socket.

It can start VMs, so it amounts to root. That is why it takes nothing from a caller but files, a
command, packages and a time limit, and why everything else is fixed here. See
docs/adr/0011-sandbox.md.

POST /run  {"files": [{"path", "text"}], "command", "seconds", "archives": [{"name", "bytes"}]}
           on one line, then the content of the archives. They are optional.
200        {"exit_code": number, or null after the time limit, "stdout", "stderr",
            "files": [{"path", "text"}] in the folder at the end, "left_out": number of others}
otherwise  {"error"}
"""

import contextlib
import grp
import json
import os
import platform
import re
import select
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import IO, Any

SOCKET = Path("/run/consuly-sandbox/runner.sock")
GROUP = "consuly-sandbox"
NERDCTL = ["/usr/local/bin/nerdctl", "--namespace", "consuly-sandbox"]
IMAGE = "consuly-sandbox:local"
FLAGS = [
    "--interactive",
    "--rm",
    "--pull=never",
    "--log-driver=none",
    "--runtime=io.containerd.kata.v2",
    "--network=none",
    "--read-only",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--user=65534:65534",
    "--memory=1g",
    "--cpus=2",
    # Kata ignores --pids-limit: kata-containers/kata-containers#13824.
    "--ulimit=nproc=256:256",
    # Both live in the VM's memory.
    "--tmpfs=/work:rw,size=256m,mode=1777",
    "--tmpfs=/tmp:rw,size=128m,mode=1777",
    # Packages contain compiled code, which the others do not let run.
    "--tmpfs=/packages:rw,exec,size=450m,mode=1777",
]
MAX_PARALLEL = 2
MAX_SECONDS = 300
START_SECONDS = 45
"""For the VM to start and to answer, beyond the time that the command gets."""
REMOVE_SECONDS = 15
MAX_REQUEST = 110_000_000
MAX_ARCHIVES = 400
ARCHIVE = re.compile(
    r"[A-Za-z0-9_][A-Za-z0-9._+!-]{0,190}\.whl"
    r"|(/?node_modules/(@[A-Za-z0-9~_-][A-Za-z0-9~._-]*/)?[A-Za-z0-9~_-][A-Za-z0-9~._-]*){1,10}"
)
MAX_RESULT = 4_000_000
MAX_NOTES = 10_000


class Failed(Exception):
    """The code did not run, or nobody knows how it ended. The message holds no content."""


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def nerdctl(*arguments: str) -> str:
    done = subprocess.run(  # noqa: S603
        [*NERDCTL, *arguments],
        capture_output=True,
        text=True,
        timeout=REMOVE_SECONDS,
        check=True,
    )
    return done.stdout


def vms() -> dict[str, str]:
    """The identifier of each VM by its name."""
    lines = nerdctl("ps", "--all", "--no-trunc", "--format={{.Names}} {{.ID}}").splitlines()
    return dict(line.split() for line in lines if line)


def kill(id: str) -> None:
    """End the processes of one VM, without asking Kata."""
    if len(id) != 64:
        return
    for process in Path("/proc").iterdir():
        with contextlib.suppress(OSError):
            if process.name.isdigit() and id.encode() in (process / "cmdline").read_bytes():
                program = (process / "exe").readlink()
                if program.is_relative_to("/opt/kata"):
                    os.kill(int(process.name), signal.SIGKILL)


def remove(name: str) -> None:
    """Returns only if this VM is gone."""
    for _ in range(3):
        with contextlib.suppress(subprocess.SubprocessError):
            id = vms().get(name)
            if id is None:
                return
            try:
                nerdctl("rm", "--force", name)
            except subprocess.SubprocessError:
                log(f"{name} does not stop, killing it")
                kill(id)
        time.sleep(0.2)
    with contextlib.suppress(subprocess.SubprocessError):
        if name not in vms():
            return
    log(f"cannot remove {name}, starting again to clean up")
    os._exit(1)


def sweep() -> None:
    """Remove what an earlier process left behind."""
    for name in vms():
        remove(name)


def run(
    request: dict[str, Any], archives: bytes = b"", caller: socket.socket | None = None
) -> dict[str, Any]:
    """One VM for one command. It is gone when this returns or raises."""
    name = f"run-{uuid.uuid4().hex}"
    deadline = time.monotonic() + request["seconds"] + START_SECONDS
    process = subprocess.Popen(  # noqa: S603
        [*NERDCTL, "run", f"--name={name}", *FLAGS, IMAGE],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        output = _exchange(
            process, json.dumps(request).encode() + b"\n" + archives, deadline, caller
        )
    finally:
        _end(process, name)
    return _result(output)


def _end(process: subprocess.Popen[bytes], name: str) -> None:
    if process.stdin:
        with contextlib.suppress(OSError):
            process.stdin.close()
    # Kata waits until somebody has read the output of a VM, even to remove it.
    readers = [
        threading.Thread(target=_discard, args=(pipe,), daemon=True)
        for pipe in (process.stdout, process.stderr)
        if pipe
    ]
    for reader in readers:
        reader.start()
    remove(name)
    process.kill()
    process.wait()
    remove(name)  # It may have been starting, and not there yet the first time.
    for reader in readers:
        reader.join(5)


def _discard(pipe: IO[bytes]) -> None:
    with pipe:
        while os.read(pipe.fileno(), 65536):
            pass


def _exchange(
    process: subprocess.Popen[bytes],
    data: bytes,
    deadline: float,
    caller: socket.socket | None,
) -> bytes:
    """Send the request and collect the answer. The VM is hostile: it may flood or hang."""
    assert process.stdin  # noqa: S101
    assert process.stdout  # noqa: S101
    assert process.stderr  # noqa: S101
    stdin, stdout, stderr = (p.fileno() for p in (process.stdin, process.stdout, process.stderr))
    os.set_blocking(stdin, False)
    waiting = memoryview(data)
    output, notes = bytearray(), bytearray()
    poll = select.poll()
    poll.register(stdin, select.POLLOUT)
    poll.register(stdout, select.POLLIN)
    poll.register(stderr, select.POLLIN)
    if caller:
        poll.register(caller, select.POLLRDHUP)
    reading = {stdout, stderr}
    while reading:
        left = deadline - time.monotonic()
        if left <= 0:
            raise Failed("the sandbox did not answer in time")
        for fd, _ in poll.poll(left * 1000):
            if fd == stdin:
                try:
                    waiting = waiting[os.write(stdin, waiting) :]
                except BlockingIOError:
                    continue
                except BrokenPipeError:
                    waiting = waiting[:0]
                if not waiting:
                    poll.unregister(stdin)
                    with contextlib.suppress(OSError):
                        process.stdin.close()
            elif fd in reading:
                part = os.read(fd, 65536)
                if not part:
                    poll.unregister(fd)
                    reading.discard(fd)
                elif fd == stdout:
                    output += part
                    if len(output) > MAX_RESULT:
                        raise Failed("the sandbox answered too much")
                else:
                    notes += part[: MAX_NOTES - len(notes)]
            else:
                raise Failed("the caller went away")
    try:
        code = process.wait(max(1, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        raise Failed("the sandbox did not end in time") from None
    if code:
        # Also written by agent code, so it is quoted and never part of an answer.
        log(f"nerdctl ended with {code}: {bytes(notes)!r}")
        raise Failed("the sandbox broke down, for example because its memory was full")
    return bytes(output)


def _result(output: bytes) -> dict[str, Any]:
    """Only the form that we promise, because agent code can write anything here."""
    try:
        result = json.loads(output)
        code, texts = result["exit_code"], (result["stdout"], result["stderr"])
        files = [{"path": f["path"], "text": f["text"]} for f in result["files"]]
        left_out = result["left_out"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise Failed("the sandbox gave no valid answer") from None
    if not (code is None or type(code) is int) or not all(type(t) is str for t in texts):
        raise Failed("the sandbox gave no valid answer")
    if type(left_out) is not int or not all(type(v) is str for f in files for v in f.values()):
        raise Failed("the sandbox gave no valid answer")
    return {
        "exit_code": code,
        "stdout": texts[0],
        "stderr": texts[1],
        "files": files,
        "left_out": left_out,
    }


def parse(body: bytes) -> tuple[dict[str, Any], bytes]:
    """The request and its archives. Raises ValueError.

    Paths are not checked: they only matter inside the VM.
    """
    try:
        line, _, content = body.partition(b"\n")
        request = json.loads(line)
        archives = [{"name": a["name"], "bytes": a["bytes"]} for a in request.get("archives", [])]
        files = [{"path": f["path"], "text": f["text"]} for f in request["files"]]
        command, seconds = request["command"], request["seconds"]
    except (KeyError, TypeError, AttributeError, RecursionError):
        raise ValueError("incomplete") from None
    if not all(type(value) is str for f in files for value in f.values()):
        raise ValueError("files must be text")
    if type(command) is not str or type(seconds) is not int or not 1 <= seconds <= MAX_SECONDS:
        raise ValueError("command or seconds")
    for archive in archives:
        name, size = archive["name"], archive["bytes"]
        if type(name) is not str or not ARCHIVE.fullmatch(name):
            raise ValueError("name of an archive")
        if type(size) is not int or size < 0:
            raise ValueError("size of an archive")
    if len(archives) > MAX_ARCHIVES or sum(a["bytes"] for a in archives) != len(content):
        raise ValueError("archives")
    request = {"files": files, "command": command, "seconds": seconds, "archives": archives}
    return request, content


def check_isolation() -> None:
    """A wrong runtime would run agent code on our own kernel, so ask a VM what it sees."""
    command = "cat /proc/sys/kernel/osrelease; ls /sys/class/net"
    result = run({"files": [], "command": command, "seconds": 10, "archives": []})
    kernel, *networks = result["stdout"].split() or [""]
    if result["exit_code"] != 0 or not kernel or kernel == platform.release():
        raise Failed("this is not a VM with its own kernel")
    if networks != ["lo"]:
        raise Failed("the VM has a network")
    log(f"ready: VMs run {kernel}, this computer runs {platform.release()}")


class Handler(BaseHTTPRequestHandler):
    server: "Server"
    timeout = 30

    def do_POST(self) -> None:
        length = self.headers.get("Content-Length", "")
        if self.path != "/run" or not (length.isascii() and length.isdigit()):
            return self._answer(400, {"error": "only POST /run with a length is possible"})
        if len(length) > 9 or int(length) > MAX_REQUEST:
            return self._answer(413, {"error": "the request is too large"})
        try:
            request, archives = parse(self.rfile.read(int(length)))
        except ValueError:
            return self._answer(400, {"error": "the request does not have the right form"})
        if not self.server.places.acquire(blocking=False):
            return self._answer(503, {"error": "every place in the sandbox is taken"})
        begun = time.monotonic()
        try:
            status, answer = 200, run(request, archives, self.connection)
        except Failed as error:
            status, answer = 502, {"error": str(error)}
        finally:
            self.server.places.release()
        log(f"{status} after {time.monotonic() - begun:.1f}s: {answer.get('error', 'done')}")
        self._answer(status, answer)

    def _answer(self, status: int, answer: dict[str, Any]) -> None:
        body = json.dumps(answer).encode()
        self.close_connection = True
        with contextlib.suppress(OSError):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """The default needs a caller with an IP address. We write our own lines."""


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path: Path) -> None:
        self.places = threading.BoundedSemaphore(MAX_PARALLEL)
        path.unlink(missing_ok=True)
        super().__init__(str(path), Handler)


def main() -> None:
    SOCKET.unlink(missing_ok=True)  # Whoever finds a socket can use it.
    sweep()
    try:
        check_isolation()
    except Failed as error:
        sys.exit(f"not started: {error}")
    before = os.umask(0o177)  # Nobody may connect before the group is set.
    with Server(SOCKET) as server:
        os.umask(before)
        os.chown(SOCKET, 0, grp.getgrnam(GROUP).gr_gid)
        SOCKET.chmod(0o660)
        server.serve_forever()


if __name__ == "__main__":
    main()
