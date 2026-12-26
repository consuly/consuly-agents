"""Stands in for nerdctl: "runs a VM" by starting the image's own program here.

Usage: fake_nerdctl.py FOLDER run|ps|rm ... Each VM is a file in FOLDER with its process number.
"""

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ENTRY = Path(__file__).parents[2] / "deploy/sandbox/image/entry.py"


def end(process: int) -> None:
    """With everything it started, because nothing outlives a real VM."""
    with contextlib.suppress(OSError):
        started = Path(f"/proc/{process}/task/{process}/children").read_text().split()
        for child in started:
            end(int(child))
        os.kill(process, signal.SIGKILL)


def main() -> None:
    vms = Path(sys.argv[1])
    command, *arguments = sys.argv[2:]
    if command == "ps":
        print("\n".join(f"{vm.name} {vm.name}-id" for vm in vms.iterdir()))
    elif command == "rm":
        vm = vms / arguments[-1]
        if (vms.parent / "stuck").exists():
            time.sleep(60)  # As Kata did when nobody read the output.
        with contextlib.suppress(ProcessLookupError, FileNotFoundError):
            end(int(vm.read_text()))
        vm.unlink(missing_ok=True)
    elif command == "run":
        [name] = [a.removeprefix("--name=") for a in arguments if a.startswith("--name=")]
        with tempfile.TemporaryDirectory() as folder:
            packages = Path(folder, "packages")
            work = Path(folder, "work")
            packages.mkdir()
            work.mkdir()
            program = ENTRY.read_text().replace('"/packages"', repr(str(packages)))
            # Not our virtual environment, because that has no pip.
            python = getattr(sys, "_base_executable", sys.executable)
            process = subprocess.Popen([python, "-c", program], cwd=work, start_new_session=True)  # noqa: S603
            (vms / name).write_text(str(process.pid))
            code = process.wait()
        (vms / name).unlink(missing_ok=True)
        sys.exit(abs(code))


main()
