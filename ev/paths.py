"""Where the state dir and its files are. The only module that builds a state path.

The state dir is env `EV_HOME` when set, else `~/.ev`. It is read at each call. Its folders are mode 0700 and the
files EV makes in it 0600 (`private`): it is an approved place for PHI copies (owner ruling 2026-12-03).
The CLI's own config folder (claude_dir) is env `CLAUDE_CONFIG_DIR` when set, else `~/.claude`.
"""
import os
import re
from pathlib import Path

_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
# The env names that make a process an EV agent: its project and its tokens. A process of EV's own never gets them.
AGENT_ENV = ("EV_PROJECT", "EV_TOKEN", "EV_DESK_TOKEN")
_FOLDERS = ("chat", "handoff", "sessions", "run", "desk")


def home() -> Path:
    """The state dir."""
    value = os.environ.get("EV_HOME", "")
    return Path(value) if value else Path.home() / ".ev"


def claude_dir() -> Path:
    """The CLI's config folder: env `CLAUDE_CONFIG_DIR` when set, else ~/.claude. Read at each call."""
    value = os.environ.get("CLAUDE_CONFIG_DIR", "")
    return Path(value) if value else Path.home() / ".claude"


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


def private(path: Path) -> Path:
    """Create the file with mode 0600 when it does not exist (one that exists keeps its mode). Returns the path.
    The state dir holds PHI copies (owner ruling 2026-12-03, review call 10), so a file EV makes there is
    the owner's only."""
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
    return path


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


def checkpoints() -> Path:
    """The checkpoint reviews: one row per ask (writer: checkpoint.run)."""
    return home() / "checkpoints.jsonl"


def checkpoint_dir(ask_id: str) -> Path:
    """The snapshot folder of one ask's checkpoint review (writer: checkpoint.run; removed after its row)."""
    return home() / "checkpoint" / safe_name(ask_id, "ask")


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


def desk(project: str) -> Path:
    """The front desk's messages of one project (latest row per id wins)."""
    return home() / "desk" / f"{safe_name(project, 'project')}.jsonl"


def desk_dir(project: str) -> Path:
    """The front desk's working folder of one project; its `records/` holds the snapshot of EV's records."""
    return home() / "desk" / safe_name(project, "project")


def heartbeat() -> Path:
    return home() / "heartbeat.json"


def pause() -> Path:
    """The Claude limit pause (design section 22): present only while EV is paused."""
    return home() / "pause.json"


def config() -> Path:
    return home() / "config.json"


def cursors() -> Path:
    return home() / "cursors.json"


def runner_lock() -> Path:
    return home() / "runner.lock"


def handoff_dir(project: str) -> Path:
    return home() / "handoff" / safe_name(project, "project")


def files(project: str) -> Path:
    """The folder of the files people posted in the project's thread (design 3.5, F1)."""
    return handoff_dir(project) / "files"


_FILE_ID = re.compile(r"[A-Za-z0-9]{1,40}")
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")
MAX_FILE_NAME = 80


def saved_file(project: str, file_id: str, name: str) -> Path:
    """Where a thread file is saved: `files(project)/<file id>_<safe name>`. The safe name is the basename, each
    character outside [A-Za-z0-9._-] replaced by `_`, at most 80 characters, so it never leaves the folder. A file
    id that is not letters and digits is a ValueError naming the field."""
    if not isinstance(file_id, str) or not _FILE_ID.fullmatch(file_id):
        raise ValueError(f"file id: not a Slack file id: {file_id!r}")
    base = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    safe = _UNSAFE.sub("_", base)[:MAX_FILE_NAME].strip(".") or "file"
    return files(project) / f"{file_id}_{safe}"


def handoff(project: str) -> Path:
    return handoff_dir(project) / "handoff.md"


def status(project: str) -> Path:
    return handoff_dir(project) / "status.json"


def session_lock(session_id: str) -> Path:
    return home() / "sessions" / f"{safe_name(session_id, 'session_id')}.lock"


def slack_bot_token() -> Path:
    """The default place of the Slack bot token file (config `slack_bot_token_file` may name another)."""
    return home() / "slack_bot_token"


def page_token() -> Path:
    return home() / "page_token"


def live_record(project: str) -> Path:
    """The record of a project's live `claude` process (pid, session id), while the process runs."""
    return home() / "run" / f"live-{safe_name(project, 'project')}.json"


def live_records() -> list[Path]:
    """Every live process record."""
    folder = home() / "run"
    return sorted(folder.glob("live-*.json")) if folder.is_dir() else []


def pid_file(name: str) -> Path:
    return home() / "run" / f"{safe_name(name, 'name')}.pid"


def log_file(name: str) -> Path:
    return home() / "run" / f"{safe_name(name, 'name')}.log"
