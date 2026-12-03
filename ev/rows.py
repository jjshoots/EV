"""The shared row functions. Every state file is read and written through this module.

Two files hold the truth of the asks, both append-only:
  asks.jsonl       the only place an ask exists
  decisions.jsonl  the only place an end of an ask exists (an answer, or a withdraw)

read_rows   reads one file and returns (rows, bad lines).
epoch       an ISO time in epoch seconds; merged_turns folds the rows of turns.jsonl by turn_id.
locked      the one lock of the state dir; re-entrant in one thread.
end_ask     appends an answer or a withdraw under the lock, and holds every refusal. An answer to an ask of
            kind `question` is a free text (`text`, no key); every other kind takes a choice key and no text.
add_ask     appends a new ask under the lock (and, for a replacement, the withdraw row of the old ask; a refused
            withdraw writes nothing).
"""
import fcntl
import json
import math
import os
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from ev import paths

ASK_NEED = ("id", "project", "kind", "level", "ask", "choices", "rests_on", "by", "at")
DECISION_NEED = ("ask_id", "end", "by", "at")
ENDS = ("answer", "withdrawn")
DECISION_BY = ("owner", "person", "rule", "proxy", "pi", "runner", "agent")
MIN_REASON_WORDS = 3
QUESTION = "question"
MAX_ANSWER_TEXT = 4000
EXTRA_KEYS = ("budget_usd", "repo", "title")

_local = threading.local()


def now() -> str:
    """Local time with its zone offset, to the second."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def epoch(stamp: Any, default: float | None = 0.0) -> float | None:
    """An ISO time (as `now()` writes it) in epoch seconds, or `default` when it cannot be read."""
    try:
        return datetime.fromisoformat(str(stamp)).timestamp()
    except (TypeError, ValueError):
        return default


def merged_turns(found: list[dict]) -> dict[str, dict]:
    """The rows of turns.jsonl folded by turn_id in file order (start, pid, end): {turn_id: merged row}.
    Rows without a turn_id are skipped."""
    merged: dict[str, dict] = {}
    for row in found:
        turn_id = row.get("turn_id")
        if turn_id:
            merged.setdefault(turn_id, {}).update(row)
    return merged


def read_rows(path: Path, need: tuple = ()) -> tuple[list[dict], list[dict]]:
    """Rows of one .jsonl file, and its bad lines as {file, line, why}. A missing file is an empty file.
    A field is missing only when it is absent, None or ""; an empty list is present."""
    rows, bad = [], []
    if not path.exists():
        return rows, bad
    for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            bad.append({"file": path.name, "line": number, "why": "not JSON"})
            continue
        if not isinstance(row, dict):
            bad.append({"file": path.name, "line": number, "why": "not a row"})
            continue
        missing = [key for key in need if row.get(key) is None or row.get(key) == ""]
        if missing:
            bad.append({"file": path.name, "line": number, "why": "no " + ", ".join(missing)})
            continue
        rows.append(row)
    return rows, bad


def latest(rows: list[dict], key: str) -> dict:
    """{value of key: the latest row with it}. The whole later row wins. Rows without the key are skipped."""
    out: dict = {}
    for row in rows:
        if row.get(key) in (None, ""):
            continue
        out[row[key]] = row
    return out


@contextmanager
def locked() -> Iterator[None]:
    """The one lock of the state dir. Blocking. Re-entrant within one thread."""
    depth = getattr(_local, "depth", 0)
    if depth:
        _local.depth = depth + 1
        try:
            yield
        finally:
            _local.depth -= 1
        return
    paths.ensure()
    with open(paths.lock(), "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        _local.depth = 1
        try:
            yield
        finally:
            _local.depth = 0
            fcntl.flock(handle, fcntl.LOCK_UN)


def append(path: Path, row: dict) -> None:
    """Append one JSON line under the lock, then flush and fsync. A new file is made with mode 0600. When the file
    ends in a partial line (a kill in the middle of an append), a newline goes first, so that only the partial
    row is a bad line."""
    with locked():
        path.parent.mkdir(parents=True, exist_ok=True)
        paths.private(path)
        lead = ""
        if path.exists() and path.stat().st_size:
            with path.open("rb") as tail:
                tail.seek(-1, os.SEEK_END)
                if tail.read(1) != b"\n":
                    lead = "\n"
        with path.open("a", encoding="utf-8") as out:
            out.write(lead + json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            os.fsync(out.fileno())


def read_json(path: Path, default: Any) -> Any:
    """The JSON of an overwritten file, or `default` when it is missing. Not JSON: ValueError naming the file."""
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{path.name}: not JSON ({error.msg}, line {error.lineno})") from error


def write_json(path: Path, obj: Any) -> None:
    """Overwrite one JSON file under the lock: a temp file in the same folder, then os.replace. Mode 0600."""
    with locked():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
                out.flush()
                os.fsync(out.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def read_all() -> tuple[list[dict], list[dict], list[dict]]:
    """(asks, decisions, bad lines of both files)."""
    asks, bad_asks = read_rows(paths.asks(), ASK_NEED)
    decisions, bad_decisions = read_rows(paths.decisions(), DECISION_NEED)
    return asks, decisions, bad_asks + bad_decisions


def live_asks(asks: list[dict], decisions: list[dict]) -> list[dict]:
    """An ask is live when it has no end row."""
    ended = {row["ask_id"] for row in decisions}
    return [ask for ask in asks if ask["id"] not in ended]


def _bad_lines(bad: list[dict]) -> dict:
    return {"error": "Cannot tell what is live: " + "; ".join(f"{b['file']} line {b['line']}" for b in bad)}


def _check_extra(extra: Any) -> str:
    """The refusal of an intake answer's extra fields, or ""."""
    if not isinstance(extra, dict):
        return "extra: must be an object."
    for name, value in extra.items():
        if name not in EXTRA_KEYS:
            return f"extra.{name}: not an allowed field (allowed: {', '.join(EXTRA_KEYS)})."
        if name == "budget_usd" and (isinstance(value, bool) or not isinstance(value, (int, float))
                                     or not math.isfinite(value) or value < 0):
            return "extra.budget_usd: must be a number of 0 or more."
        if name == "repo" and (not isinstance(value, str) or not value.strip()):
            return "extra.repo: must be a non-empty string."
        if name == "title" and (not isinstance(value, str) or not value.strip()):
            return "extra.title: must be a non-empty string."
    return ""


def _end_row(ask_id: str, end: str, key: str, reason: str, by: str, via: str = "",
             author_id: str = "", author: str = "", extra: dict | None = None, text: str = "",
             reply_ref: str = "") -> tuple[int, dict]:
    """Check one end row: (200, the row with no `at`) or the refusal. Writes nothing. The caller holds the lock."""
    asks, decisions, bad = read_all()
    if bad:
        return 503, _bad_lines(bad)
    if end not in ENDS:
        return 400, {"error": f"end: {end!r} is not on the list ({', '.join(ENDS)})."}
    if by not in DECISION_BY:
        return 400, {"error": f"by: {by!r} is not on the list ({', '.join(DECISION_BY)})."}
    author_id = str(author_id or "").strip()
    if by == "person" and not author_id:
        return 400, {"error": "author_id: an answer by a person needs the author's id."}
    reply_ref = str(reply_ref or "").strip()
    if by == "agent" and (end != "answer" or not reply_ref):
        return 400, {"error": "reply_ref: an answer by the agent names the owner's reply it rests on."}
    if by != "agent" and reply_ref:
        return 400, {"error": "reply_ref: only an answer by the agent names a reply."}
    ask = next((a for a in asks if a["id"] == ask_id), None)
    if ask is None:
        return 404, {"error": f"No ask with the id {ask_id}."}
    first = next((d for d in decisions if d["ask_id"] == ask_id), None)
    if first is not None:
        return 409, {"error": "This ask already ended. The first end row stays.", "first": first}
    reason = str(reason or "").strip()
    short = len(reason.split()) < MIN_REASON_WORDS
    if not isinstance(text, str):
        return 400, {"error": "text: must be a string."}
    text = text.strip()
    free = end == "answer" and ask.get("kind") == QUESTION
    if text and not free:
        return 400, {"error": "text: only an answer to a question carries a text; any other ask takes a choice key."}
    if free:
        if key:
            return 400, {"error": "key: a question takes no key; it takes a text."}
        if not text.split():
            return 400, {"error": "text: a question needs a reply of at least one word."}
        if len(text) > MAX_ANSWER_TEXT:
            return 400, {"error": f"text: {len(text)} characters; the limit is {MAX_ANSWER_TEXT}."}
    elif end == "answer":
        if key not in [choice.get("key") for choice in ask["choices"]]:
            return 400, {"error": "key: this is not one of the choices of the ask."}
        if ask["level"] == "interrupt" and short:
            return 400, {"error": "reason: say why, in a few words. An interrupt needs a reason."}
    else:
        key = ""
        if short:
            return 400, {"error": "reason: a withdraw needs a reason of a few words."}
    if extra not in (None, {}):
        if end != "answer" or ask.get("kind") != "intake":
            return 400, {"error": "extra: only an answer to an intake ask carries extra fields."}
        refusal = _check_extra(extra)
        if refusal:
            return 400, {"error": refusal}
    row = {"ask_id": ask_id, "end": end, "key": key, "reason": reason, "by": by, "via": str(via or "")}
    if free:
        row["text"] = text
    if by == "person":
        row.update(author_id=author_id, author=str(author or ""))
    if reply_ref:
        row["reply_ref"] = reply_ref
    for name in EXTRA_KEYS:
        if extra and name in extra:
            row[name] = extra[name]
    return 200, row


def _end(ask_id: str, end: str, key: str, reason: str, by: str, via: str = "",
         author_id: str = "", author: str = "", extra: dict | None = None, text: str = "",
         reply_ref: str = "") -> tuple[int, dict]:
    """Check and append one end row. The caller holds the lock."""
    status, row = _end_row(ask_id, end, key, reason, by, via, author_id, author, extra, text, reply_ref)
    if status != 200:
        return status, row
    row["at"] = now()
    append(paths.decisions(), row)
    return 200, row


def end_ask(ask_id: str, end: str, key: str = "", reason: str = "", by: str = "", via: str = "",
            author_id: str = "", author: str = "", extra: dict | None = None, text: str = "",
            reply_ref: str = "") -> tuple[int, dict]:
    """Append an answer or a withdraw for one live ask. Returns (status, the row or the refusal).
    `text` is the reply to an ask of kind `question` (required there, with no key; refused for any other kind).
    `reply_ref` is the owner's thread reply that an answer `by: agent` rests on: required for that, refused for
    any other `by` (the caller, `ev pi begin|answer`, checks that the reply is a real one of the owner)."""
    with locked():
        return _end(ask_id, end, key, reason, by, via, author_id, author, extra, text, reply_ref)


def add_ask(ask: dict, replaces: str = "") -> tuple[int, dict]:
    """Append an ask. This function makes the id `<project>-<kind>-<n>`, and no id comes back a second time.
    With `replaces`, the old ask gets its withdraw row under the same lock. Content is checked by `asks.add`."""
    for field in ("project", "kind"):
        value = ask.get(field)
        if not isinstance(value, str) or not value.strip():
            return 400, {"error": f"{field}: an ask needs a {field}; its id is made from it."}
    with locked():
        asks, decisions, bad = read_all()
        if bad:
            return 503, _bad_lines(bad)
        if replaces and replaces not in [a["id"] for a in live_asks(asks, decisions)]:
            return 409, {"error": f"replaces: {replaces} is not a live ask. Nothing was written."}
        stem = f"{ask['project']}-{ask['kind']}-"
        used = [int(a["id"][len(stem):]) for a in asks if a["id"].startswith(stem) and a["id"][len(stem):].isdigit()]
        row = {**ask, "id": f"{stem}{max(used, default=0) + 1}", "at": now()}
        withdraw = None
        if replaces:
            row["replaces"] = replaces
            by = ask.get("by") if ask.get("by") in DECISION_BY else "runner"
            status, withdraw = _end_row(replaces, "withdrawn", "", f"Replaced by {row['id']}.", by, "")
            if status != 200:
                return status, withdraw
        append(paths.asks(), row)
        if withdraw is not None:
            withdraw["at"] = now()
            append(paths.decisions(), withdraw)
        return 200, row
