"""Where the state dir and its files are. The only module that builds a state path.

The state dir is env `EV_HOME` when set, else `~/.ev`. It is read at each call.
"""
import os
import re
from pathlib import Path

_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_FOLDERS = ("chat", "handoff", "sessions", "run")


def home() -> Path:
    """The state dir."""
    value = os.environ.get("EV_HOME", "")
    return Path(value) if value else Path.home() / ".ev"


def safe_name(text: str, field: str = "name") -> str:
    """The text, if it is a safe file name part; else ValueError that names the field."""
    if not isinstance(text, str) or not _SAFE.fullmatch(text) or ".." in text:
        raise ValueError(f"{field}: not a safe name: {text!r}")
    return text


def ensure() -> Path:
    """Make the state dir and its folders, mode 0700. Returns the state dir."""
    root = home()
    for folder in (root, *(root / name for name in _FOLDERS)):
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
    return root


def lock() -> Path:
    return home() / ".lock"


def asks() -> Path:
    return home() / "asks.jsonl"


def decisions() -> Path:
    return home() / "decisions.jsonl"


def spend() -> Path:
    return home() / "spend.jsonl"


def items() -> Path:
    return home() / "items.jsonl"


def projects() -> Path:
    return home() / "projects.jsonl"


def findings() -> Path:
    return home() / "findings.jsonl"


def events() -> Path:
    return home() / "events.jsonl"


def picks() -> Path:
    return home() / "picks.jsonl"


def feedback() -> Path:
    return home() / "feedback.jsonl"


def turns() -> Path:
    return home() / "turns.jsonl"


def posts() -> Path:
    return home() / "posts.jsonl"


def agent_sessions() -> Path:
    return home() / "agent_sessions.jsonl"


def chat(project: str) -> Path:
    return home() / "chat" / f"{safe_name(project, 'project')}.jsonl"


def heartbeat() -> Path:
    return home() / "heartbeat.json"


def config() -> Path:
    return home() / "config.json"


def cursors() -> Path:
    return home() / "cursors.json"


def runner_lock() -> Path:
    return home() / "runner.lock"


def handoff_dir(project: str) -> Path:
    return home() / "handoff" / safe_name(project, "project")


def handoff(project: str) -> Path:
    return handoff_dir(project) / "handoff.md"


def status(project: str) -> Path:
    return handoff_dir(project) / "status.json"


def session_lock(session_id: str) -> Path:
    return home() / "sessions" / f"{safe_name(session_id, 'session_id')}.lock"


def page_token() -> Path:
    return home() / "page_token"


def pid_file(name: str) -> Path:
    return home() / "run" / f"{safe_name(name, 'name')}.pid"


def log_file(name: str) -> Path:
    return home() / "run" / f"{safe_name(name, 'name')}.log"
