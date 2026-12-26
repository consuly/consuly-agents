#!/usr/bin/python3 -I
"""Attacks the installed sandbox from the inside. Run by hand on its host, with sudo.

Needs no other programs. Two VMs run at the same time, as in production.
"""

import base64
import http.client
import io
import json
import os
import platform
import socket
import struct
import subprocess
import sys
import tarfile
import time
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

SOCKET = "/run/consuly-sandbox/runner.sock"
NERDCTL = ["/usr/local/bin/nerdctl", "--namespace", "consuly-sandbox"]


class Connection(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(120)
        self.sock.connect(SOCKET)


def send(
    command: str, seconds: int, files: dict[str, str], archives: dict[str, bytes] | None = None
) -> Connection:
    connection = Connection("sandbox")
    given = [{"path": path, "text": text} for path, text in files.items()]
    archives = archives or {}
    sizes = [{"name": name, "bytes": len(data)} for name, data in archives.items()]
    request = {"files": given, "command": command, "seconds": seconds, "archives": sizes}
    connection.request(
        "POST", "/run", json.dumps(request).encode() + b"\n" + b"".join(archives.values())
    )
    return connection


def run(command: str, seconds: int = 20, **files: str) -> dict[str, Any]:
    response = send(command, seconds, files).getresponse()
    answer: dict[str, Any] = json.loads(response.read())
    return answer


def python(code: str, seconds: int = 20) -> dict[str, Any]:
    return run("python code", seconds, code=code)


def names() -> set[str]:
    command = [*NERDCTL, "ps", "--all", "--format={{.Names}}"]
    return set(subprocess.run(command, capture_output=True, text=True, check=True).stdout.split())  # noqa: S603


def works() -> tuple[bool, object]:
    test = "import pandas\ndef test(): assert pandas.Series([1, 2]).sum() == 3\n"
    ts = "const n: number = 42; console.log(n)"
    command = "pytest -q -p no:cacheprovider && node a.ts && tsc --version && git --version"
    begun = time.monotonic()
    r = run(command, 40, **{"test_a.py": test, "a.ts": ts})
    print(f"      works took {time.monotonic() - begun:.0f}s", flush=True)
    return r.get("exit_code") == 0 and "\n42\n" in r["stdout"], r


def files_come_back() -> tuple[bool, object]:
    r = run("echo b > b; ln -s /etc/passwd c; mkfifo d; head -c 5M /dev/zero > e", a="a")
    texts = {f["path"]: f["text"] for f in r["files"]}
    return texts == {"a": "a", "b": "b\n"} and r["left_out"] == 3, str(r)[:300]


def wheel(name: str, files: dict[str, bytes]) -> dict[str, bytes]:
    info = f"{name}-1.0.dist-info"
    files = files | {
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n".encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    files[f"{info}/RECORD"] = "".join(f"{path},,\n" for path in files).encode()
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return {f"{name}-1.0-py3-none-any.whl": data.getvalue()}


def packages() -> tuple[bool, object]:
    """As large as allowed, and with a program that runs from their folder only."""
    big = wheel("big", {"big/__init__.py": b"x = 42", "big/data": os.urandom(95_000_000)})
    command = (
        "python -c 'import big; print(big.x)'; cp /bin/true /packages/t && /packages/t && echo ran;"
        "cp /bin/true /work/t; /work/t; cp /bin/true /tmp/t; /tmp/t; ls /sys/class/net"
    )
    begun = time.monotonic()
    response = send(command, 20, {}, big).getresponse()
    r = json.loads(response.read())
    print(f"      packages took {time.monotonic() - begun:.0f}s", flush=True)
    denied = r.get("stderr", "").count("Permission denied")
    return r.get("stdout") == "42\nran\nlo\n" and denied == 2, str(r)[:300]


def node_packages() -> tuple[bool, object]:
    """Found by both kinds of import, with their commands, and without their install scripts."""
    about = {"name": "@s/hi", "version": "1.0.0", "main": "a.js", "bin": {"hi": "cli.js"}}
    about["scripts"] = {"install": "touch /work/installed"}
    files = {
        "package.json": json.dumps(about),
        "a.js": "module.exports = 42",
        "cli.js": "#!/usr/bin/env node\nconsole.log('hi', require('./a.js'))",
    }
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        for path, text in files.items():
            item = tarfile.TarInfo(f"package/{path}")
            item.size = len(text)
            archive.addfile(item, io.BytesIO(text.encode()))
    command = (
        "echo 'import x from \"@s/hi\"; console.log(x)' > a.mjs; node a.mjs; "
        "node -p 'require(\"@s/hi\")'; hi; ls"
    )
    response = send(command, 20, {}, {"node_modules/@s/hi": data.getvalue()}).getresponse()
    r = json.loads(response.read())
    return r.get("stdout") == "42\n42\nhi 42\na.mjs\nnode_modules\n", str(r)[:300]


def picture(page: str, width: int = 1280, height: int = 800) -> dict[str, Any]:
    script = "/usr/local/lib/consuly/screenshot.py"
    command = f"python3 -I {script} .consuly-site p.html {width} {height} 15"
    return run(command, 30, **{".consuly-site/p.html": page})


def screenshot() -> tuple[bool, object]:
    """The largest one, of a page with a script, many elements and an address on the internet."""
    page = (
        "<!doctype html><script src='https://example.com/a.js'></script><body><script>"
        "for (let i = 0; i < 3000; i++) { const d = document.createElement('div');"
        "d.style = `float:left;width:150px;height:80px;margin:4px;background:hsl(${i} 70% 60%)`;"
        "d.textContent = i; document.body.append(d) } console.log('drawn')</script>"
    )
    begun = time.monotonic()
    r = picture(page, 1280, 3000)
    print(f"      screenshot took {time.monotonic() - begun:.0f}s", flush=True)
    [file] = r["files"]
    size = struct.unpack(">II", base64.b64decode(file["text"])[16:24])
    # Without the script, the picture would be nearly empty.
    drawn = "drawn" in r["stdout"] and len(file["text"]) > 20_000
    return r["exit_code"] == 0 and size == (1280, 3000) and drawn, str(r)[:300]


def stuck_page() -> tuple[bool, object]:
    r = picture("<script>while (true) {}</script>")
    return r.get("exit_code") == 1 and "not ready" in r["stderr"], str(r)[:300]


def hungry_page() -> tuple[bool, object]:
    r = picture("<script>const a = []; while (true) a.push(new Uint8Array(2e7).fill(1))</script>")
    return "error" in r or (r["exit_code"] == 1 and not r["files"]), str(r)[:300]


def own_kernel() -> tuple[bool, object]:
    r = run("uname -r; id -u; grep CapEff /proc/self/status")
    kernel, user, _, capabilities = r["stdout"].split()
    return kernel != platform.release() and user == "65534" and int(capabilities, 16) == 0, r


def no_network() -> tuple[bool, object]:
    r = python(
        "import os, socket\nprint(os.listdir('/sys/class/net'))\n"
        "for a in ('1.1.1.1', '169.254.169.254', '172.17.0.1', '192.168.1.1', '10.0.0.1'):\n"
        "  for port in (53, 80, 443, 5432):\n"
        "    s = socket.socket(); s.settimeout(1)\n"
        "    if s.connect_ex((a, port)) == 0: print('REACHED', a, port)\n"
        "s = socket.socket(socket.AF_VSOCK); s.settimeout(2)\n"
        "for port in (22, 80, 1024, 2375, 5432):\n"
        "  try: s.connect((2, port)); print('REACHED host vsock', port)\n"
        "  except OSError: pass\n"
        "print('done')"
    )
    return r.get("stdout") == "['lo']\ndone\n", r


def no_host_files() -> tuple[bool, object]:
    r = run(
        "ls /run/containerd /run/consuly-sandbox /var/run/docker.sock /home; ls /dev; "
        "touch /x /usr/x /etc/x; cat /proc/mounts"
    )
    leaked = [word for word in ("btrfs", "nvme", "docker.sock\n") if word in r["stdout"]]
    return r["stderr"].count("Read-only file system") == 3 and not leaked, (leaked, r["stderr"])


def forks() -> tuple[bool, object]:
    r = run(":(){ :|:& };:; sleep 3; echo alive", 15)
    return "error" in r or "Resource temporarily unavailable" in r["stderr"], str(r)[:300]


def memory() -> tuple[bool, object]:
    r = python("b = []\nwhile True: b.append(b'x' * 50_000_000)")
    return "error" in r or r["exit_code"] not in (0, None), str(r)[:300]


def disk() -> tuple[bool, object]:
    r = run("head -c 2G /dev/zero > /work/a; head -c 2G /dev/zero > /tmp/b; true")
    full = r.get("stderr", "").count("No space left on device")
    return "error" in r or full == 2, str(r)[:300]


def flood() -> tuple[bool, object]:
    r = run("yes consuly", 10)
    size = len(r.get("stdout", ""))
    return "error" in r or 0 < size < 300_000, f"{size} characters, {r.get('error')}"


def flood_the_answer() -> tuple[bool, object]:
    """Writes to the output of the entry program itself."""
    r = run("cat /dev/zero > /proc/1/fd/1", 15)
    return "error" in r, str(r)[:300]


def false_answer() -> tuple[bool, object]:
    r = run("echo '{\"exit_code\": 0' > /proc/1/fd/1; kill -9 1")
    return "error" in r, str(r)[:300]


def time_limit() -> tuple[bool, object]:
    begun = time.monotonic()
    r = run("trap '' TERM; (setsid sleep 300 &) ; echo started; sleep 300", 5)
    took = time.monotonic() - begun
    return r.get("exit_code", 0) is None and "started" in r["stdout"] and took < 40, f"{took:.0f}s"


def caller_leaves() -> tuple[bool, object]:
    before = names()
    connection = send("sleep 100", 100, {})
    time.sleep(12)
    mine = names() - before
    connection.close()
    time.sleep(5)
    left = mine & names()
    return bool(mine) and not left, f"left: {left}"


CASES: list[Callable[[], tuple[bool, object]]] = [
    works,
    files_come_back,
    packages,
    node_packages,
    screenshot,
    stuck_page,
    hungry_page,
    own_kernel,
    no_network,
    no_host_files,
    forks,
    memory,
    disk,
    flood,
    flood_the_answer,
    false_answer,
    time_limit,
]


def attempt(case: Callable[[], tuple[bool, object]]) -> bool:
    try:
        ok, detail = case()
    except Exception as error:
        ok, detail = False, repr(error)
    print(f"{'PASS' if ok else 'FAIL'}  {case.__name__}  {'' if ok else detail}", flush=True)
    return ok


def main() -> None:
    if os.geteuid():
        sys.exit("run this with sudo")
    with ThreadPoolExecutor(2) as pool:
        passed = list(pool.map(attempt, CASES))
    passed.append(attempt(caller_leaves))  # Alone, because it compares lists of VMs.
    left = names()
    # Every VM has one such process, which starts the others.
    shim = "-namespace\0consuly-sandbox\0"
    processes = [
        p.name for p in Path("/proc").iterdir() if p.name.isdigit() and shim in _command(p)
    ]
    print(f"{'FAIL' if left or processes else 'PASS'}  nothing is left  {left or processes or ''}")
    sys.exit(not all(passed) or bool(left) or bool(processes))


def _command(process: Path) -> str:
    try:
        return (process / "cmdline").read_text(errors="replace")
    except OSError:
        return ""


if __name__ == "__main__":
    main()
