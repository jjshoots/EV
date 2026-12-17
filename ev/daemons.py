"""EV's two long processes (`ev run`, `ev serve`): which pid is recorded, and whether it is EV's.

DAEMONS       their names.
recorded_pid  the pid in a pid file, or 0.
command_of    the command line of a process, or "".
is_ours       True when a pid is a live process that runs `-m ev`.
all_ours      True when the recorded pid of every daemon is ours.
"""
import os
import re
import subprocess

from ev import paths

DAEMONS = ("run", "serve")
_OURS = re.compile(r"(^|\s)-m ev(\s|$)")


def command_of(pid: int) -> str:
    """The command line of a process, or "" when it is gone or cannot be read."""
    try:
        done = subprocess.run(["ps", "-p", str(int(pid)), "-o", "command="], capture_output=True, text=True,
                              timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def is_ours(pid: int) -> bool:
    """True when pid is a live process whose command line runs `-m ev`."""
    if not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return bool(_OURS.search(command_of(pid)))


def recorded_pid(name: str) -> int:
    """The pid in a pid file, or 0."""
    try:
        text = paths.pid_file(name).read_text(encoding="utf-8").strip()
    except OSError:
        return 0
    return int(text) if text.isdigit() else 0


def all_ours() -> bool:
    """True when the runner and the page server both run as EV's processes."""
    return all(is_ours(recorded_pid(name)) for name in DAEMONS)
