"""Runs one command inside the VM: a request on stdin, a result on stdout, both JSON.

Packages may follow the request, which is one line: Python wheels, and Node packages, which are
named after their folder in node_modules.

It protects nothing, because the command runs beside it. The VM and the runner do that.
"""

import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import IO

KEPT = 100_000
"""Bytes kept of the start and of the end of each output."""
PACKAGES = Path("/packages")
"""The only place where compiled code can run that is not in the image."""
MAX_FILES = 200
MAX_FILES_SIZE = 1_000_000
"""As JSON, for all files together."""
SKIPPED = {
    ".consuly-site",  # What screenshot.py shows. Only its picture goes back.
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "node_modules",
}


def install(archives: list[dict[str, str | int]], content: IO[bytes]) -> str | None:
    """Without a network and without running their code. Returns what went wrong."""
    folder = PACKAGES / "archives"
    folder.mkdir()
    wheels, node = [], {}
    for number, archive in enumerate(archives):
        name = str(archive["name"])
        if name.startswith("node_modules/"):
            path = node[name] = folder / f"{number}.tgz"
        else:
            path = folder / name
            wheels.append(path)
        with path.open("wb") as file:
            left = int(archive["bytes"])
            while left and (part := content.read(min(left, 1_000_000))):
                file.write(part)
                left -= len(part)
    if wheels and (problem := install_wheels(wheels)):
        return problem
    try:
        for name, path in node.items():
            unpack(name, path)
        if node:  # Node looks for packages beside the code, then in the folders above it.
            Path("node_modules").symlink_to(PACKAGES / "node_modules")
    except (OSError, tarfile.TarError, ValueError, AttributeError) as error:
        return f"{type(error).__name__}: {error}"
    shutil.rmtree(folder)
    return None


def install_wheels(wheels: list[Path]) -> str | None:
    options = ["--no-index", "--no-deps", "--no-compile", "--disable-pip-version-check"]
    options.append(f"--target={PACKAGES / 'site'}")
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-m", "pip", "--isolated", "install", *options, *wheels],
        env={**os.environ, "TMPDIR": str(PACKAGES)},  # /tmp is too small.
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    for wheel in wheels:
        wheel.unlink()
    return done.stderr[-2000:] if done.returncode else None


def unpack(name: str, archive: Path) -> None:
    """Does what npm does for one package, except for install scripts."""
    target = PACKAGES / name
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as package:
        for item in package:
            # Everything is in one folder, usually "package".
            path = PurePosixPath(*PurePosixPath(item.name).parts[1:])
            if item.isfile() and path.name:
                item.name = str(path)
                package.extract(item, target, filter="data")
    archive.unlink()
    commands = json.loads((target / "package.json").read_text("utf-8-sig")).get("bin") or {}
    if isinstance(commands, str):
        commands = {name: commands}
    folder = PACKAGES / name[: name.rindex("node_modules/")] / "node_modules/.bin"
    for command, path in commands.items():
        program, link = target / path, folder / PurePosixPath(command).name
        if program.is_file() and not link.exists():
            program.chmod(0o755)
            folder.mkdir(exist_ok=True)
            link.symlink_to(program)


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
    request = json.loads(sys.stdin.buffer.readline())
    for file in request["files"]:
        path = Path(file["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(file["text"], "utf-8")
    command, environment = request["command"], dict(os.environ)
    if request.get("archives"):
        if problem := install(request["archives"], sys.stdin.buffer):
            command = 'echo "The packages could not be installed: $PROBLEM" >&2; exit 1'
            environment["PROBLEM"] = problem
        site = PACKAGES / "site"
        environment |= {
            "PYTHONPATH": str(site),
            "PATH": f"{site}/bin:{PACKAGES}/node_modules/.bin:{os.environ['PATH']}",
        }
    # Files, not pipes: a flood fills the VM's small /tmp instead of our memory, and a process
    # that stays behind cannot keep us waiting.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(  # noqa: S603
            ["bash", "-c", command],  # noqa: S607
            env=environment,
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
