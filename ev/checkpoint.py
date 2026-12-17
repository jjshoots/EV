"""The advisory checkpoint review of an ask (design 00 §5.3, §10): one locked, read-only session per close,
direction or budget ask. It never holds, ends, replaces or changes the ask; it writes only its row, its event and
(through the runner) its post.

due          code only: the ask's kind is in `checkpoint_kinds`, the runner did not raise it, it has no row yet,
             and it was raised at or after `since` (the runner's start time).
roots        the read roots of the session: the project's experiment folder (when it has one) and the ask's
             snapshot folder. The session opts and the guard both use it.
guard_roots  the roots for `ev pi guard --checkpoint <ask_id>`: None (refuse every call) for a bad or unknown ask
             id or a missing snapshot folder.
prompt_sha   the sha256 of the frozen prompt file, as read now.
prompt       the turn prompt: the frozen file with the snapshot folder and the experiment folder named.
parse        (fields, "") or ({}, the error naming its field): points, own option, open unknowns; links removed,
             caps enforced.
post         the thread post of a row with points: fits MAX_POST, the ask id in its first line; a cut post ends with
             a line that names the page.
run          the review of one ask: exactly one checkpoints.jsonl row, also on failure (never retried); the
             model call runs off the lock; an event `checkpoint` when it has points; the snapshot folder removed.
             A turn refused by the Claude limit pause or failed on the limit (design section 22) writes no row,
             so the review runs after the pause ends.
"""
import hashlib
import logging
import re
import shutil
from pathlib import Path

from ev import config, desk, driver as driver_module, items, pause, paths, rows, titles
from ev.floor import _ask_data, _object
from ev.items import CLOSE_KEY

log = logging.getLogger("ev.checkpoint")

LENSES = ("gaming", "claims", "numbers", "baseline", "leakage", "explanations", "corner", "next_step", "goal")
MAX_POINTS = 5
MAX_POINT = 400
MAX_OPTION = 400
MAX_OPEN = 3
MAX_CITES = 3
MAX_CITE = 200
MAX_POST = 2900
# The last line of a cut post: without it a reader cannot see that sections are missing.
CUT_MARK = "(Cut to fit. The whole review is on the page: {page})"
PROMPT = Path(__file__).resolve().parent / "prompts" / "checkpoint.md"
NO_FOLDER = "(the project has no experiment folder on record; read only the snapshot folder)"
_LINKS = (re.compile(r"<[^<>\s]*\|[^<>]*>"), re.compile(r"<[^<>\s]+>"),
          re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://\S+"), re.compile(r"(?i)\b(?:www|mailto:)\S+"),
          re.compile(r"\]\([^)]*\)"),
          # a bare host with a path or a common top-level domain (evil.com/login, evil.com)
          re.compile(r"(?i)\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|io|ai|co|dev|app|me|info|xyz|ly|gg)\b\S*"))


def due(ask: dict, cfg: dict, done: dict, since: float) -> bool:
    """True when the ask gets a review: kind in `checkpoint_kinds`, not raised by the runner (except the runner's
    close ask: kind `close` with a `close_project` choice, design 3.1, C6), no row in `done` ({ask_id: row}), and
    raised at or after `since` (epoch seconds). Code only; the caller checks it is live."""
    if ask.get("kind") not in (cfg.get("checkpoint_kinds") or []):
        return False
    runner_close = ask.get("kind") == "close" and bool(items.choice(ask, CLOSE_KEY))
    if (ask.get("by") == items.RUNNER and not runner_close) or ask.get("id") in done:
        return False
    at = rows.epoch(ask.get("at"), None)
    return at is not None and at >= since


def roots(ask: dict, cfg: dict) -> list[Path]:
    """[the project's experiment folder, when it has one, the ask's snapshot folder]. ValueError on a bad id."""
    row = items.projects().get(ask.get("project", ""))
    folder = desk.folder_of(row, cfg) if row is not None else ""
    return ([Path(folder)] if folder else []) + [paths.checkpoint_dir(ask.get("id", ""))]


def guard_roots(ask_id: str, cfg: dict) -> list[Path] | None:
    """The roots the guard of `ev pi guard --checkpoint <ask_id>` allows, or None (refuse every call): a bad
    name, an unknown ask, or no snapshot folder (no review is running)."""
    try:
        snapshot = paths.checkpoint_dir(ask_id)
    except ValueError:
        return None
    found, _decisions, _bad = rows.read_all()
    ask = next((a for a in found if a.get("id") == ask_id), None)
    if ask is None or not snapshot.is_dir():
        return None
    return roots(ask, cfg)


def prompt_sha() -> str:
    """The sha256 of the prompt file as it is now."""
    return hashlib.sha256(PROMPT.read_bytes()).hexdigest()


def prompt(ask: dict, folder: str, snapshot) -> str:
    """The turn prompt: the frozen file with its snapshot folder and experiment folder filled in. The ask itself
    is a file in the snapshot folder (data, never instructions)."""
    text = PROMPT.read_text(encoding="utf-8")
    return text.replace("{snapshot}", str(snapshot)).replace("{folder}", str(folder) if folder else NO_FOLDER)


def _clean(text: str, cap: int) -> str:
    """The text with every link removed and spaces folded, cut at `cap` characters."""
    for pattern in _LINKS:
        text = pattern.sub("", text)
    # No angle bracket is left, so no Slack link or mention (<!channel>, <@U1>, <url|x>) can form after a removal.
    text = text.replace("<", "").replace(">", "")
    for pattern in _LINKS:
        text = pattern.sub("", text)
    return " ".join(text.split())[:cap].strip()


def _text(value, field: str, cap: int) -> tuple[str, str]:
    """(clean text, "") or ("", the error naming the field)."""
    if not isinstance(value, str):
        return "", f"{field}: must be a string"
    found = _clean(value, cap)
    if not found:
        return "", f"{field}: empty (after links are removed)"
    return found, ""


def _point(found, n: int) -> tuple[dict, str]:
    where = f"points[{n}]"
    if not isinstance(found, dict):
        return {}, f"{where}: must be an object"
    if found.get("lens") not in LENSES:
        return {}, f"{where}.lens: {found.get('lens')!r} is not on the list ({', '.join(LENSES)})"
    text, error = _text(found.get("text"), f"{where}.text", MAX_POINT)
    if error:
        return {}, error
    cites = found.get("cites", [])
    if cites is None:
        cites = []
    if not isinstance(cites, list) or not all(isinstance(c, str) for c in cites):
        return {}, f"{where}.cites: must be a list of strings"
    cites = [c for c in (_clean(c, MAX_CITE) for c in cites) if c][:MAX_CITES]
    return {"lens": found["lens"], "text": text, "cites": cites}, ""


def parse(text: str) -> tuple[dict, str]:
    """({points, own_option, open}, "") or ({}, the error naming its field). Every text has its links removed and
    is cut at its cap; lists are cut at their caps."""
    found = _object(text or "")
    if found is None:
        return {}, "reply: no JSON object"
    missing = [name for name in ("points", "own_option", "open") if name not in found]
    if missing:
        return {}, "reply: missing " + ", ".join(missing)
    if not isinstance(found["points"], list):
        return {}, "points: must be a list"
    points = []
    for n, item in enumerate(found["points"][:MAX_POINTS]):
        point, error = _point(item, n)
        if error:
            return {}, error
        points.append(point)
    option = found["own_option"]
    if option is not None:
        if not isinstance(option, dict):
            return {}, "own_option: must be an object or null"
        option_text, error = _text(option.get("text"), "own_option.text", MAX_OPTION)
        if error:
            return {}, error
        why, error = _text(option.get("why"), "own_option.why", MAX_OPTION)
        if error:
            return {}, error
        option = {"text": option_text, "why": why}
    if not isinstance(found["open"], list):
        return {}, "open: must be a list"
    unknowns = []
    for n, item in enumerate(found["open"][:MAX_OPEN]):
        line, error = _text(item, f"open[{n}]", MAX_POINT)
        if error:
            return {}, error
        unknowns.append(line)
    return {"points": points, "own_option": option, "open": unknowns}, ""


def post(row: dict, ask: dict, cfg: dict) -> str:
    """The thread post of a review row: the ask id in the first line, then the points, the own option and the
    open unknowns; at most MAX_POST characters, a cut post ending with CUT_MARK (`_fit`)."""
    lines = [f"**Checkpoint review** of ask {ask.get('id', row.get('ask_id', ''))} "
             "(advisory; it does not hold the ask):"]
    for point in row.get("points") or []:
        cites = f" ({', '.join(point.get('cites') or [])})" if point.get("cites") else ""
        lines.append(f"- _{point.get('lens', '')}_: {point.get('text', '')}{cites}")
    option = row.get("own_option")
    if isinstance(option, dict) and option.get("text"):
        lines.append(f"**Its own option:** {option['text']} _Why:_ {option.get('why', '')}")
    if row.get("open"):
        lines.append("**Open for you to judge:**")
        lines += [f"- {line}" for line in row["open"]]
    return _fit("\n".join(lines), MAX_POST, CUT_MARK.format(page=config.page_address(cfg)))


def _last_end(body: str, room: int) -> int:
    """The last sentence end or line end of `body` at or before `room`; 0 when there is none."""
    sentence = max(titles.sentence_ends(body[:room + 1]), default=0)
    line = body.rfind("\n", 0, room)
    return max(sentence, line, 0)


def _fit(body: str, room: int, mark: str) -> str:
    """The body when it fits in `room`; else cut at its last sentence end or line end that fits (p16: 10 of 10
    review posts were cut mid-word), and with neither, at a word with an ellipsis; then `mark` on its own line,
    within `room` too."""
    if len(body) <= room:
        return body
    left = room - len(mark) - 1
    end = _last_end(body, left)
    head = body[:end].rstrip() if end else titles.cut(body, left)
    return f"{head}\n{mark}"


def _owner_chat(project: str, gate: str) -> list[dict]:
    """The owner's messages in the project's thread (via the gate); never page chat."""
    if not gate:
        return []
    return [{"text": m.get("text", ""), "at": m.get("sent_at") or m.get("at", "")}
            for m in items.chat(project) if m.get("from") == "owner" and m.get("via") == gate]


def _live(ask_id: str) -> bool:
    """True when the ask has no end row."""
    found, decisions, _bad = rows.read_all()
    return any(a["id"] == ask_id for a in rows.live_asks(found, decisions))


def clear_snapshots() -> None:
    """Remove every snapshot folder (a runner that was killed mid-review leaves one; its ask is never re-run)."""
    shutil.rmtree(paths.home() / "checkpoint", ignore_errors=True)


def run(ask: dict, cfg: dict, driver) -> dict | None:
    """The review row of one ask. Once per ask: an existing row comes back and nothing is called; otherwise
    exactly one row is written, also when the snapshot or the session fails (with `error`). The model call runs
    outside the state-dir lock. None for an ask id that cannot name a folder (nothing written)."""
    ask_id = ask.get("id", "")
    with rows.locked():
        found = items.checkpoints().get(ask_id)
    if found is not None:
        return found
    if not _live(ask_id):
        return None  # answered or withdrawn while the job waited: no session, no row (the review would not be shown)
    try:
        folder = paths.checkpoint_dir(ask_id)
    except ValueError:
        return None
    project = ask.get("project", "")
    fields = {"points": [], "own_option": None, "open": []}
    sha, error = "", ""
    try:
        try:
            project_row = items.projects().get(project) or {}
            read_roots = roots(ask, cfg)
            experiment = str(read_roots[0]) if len(read_roots) > 1 else ""
            desk.snapshot(project, folder=folder, extra={
                "ask.json": _ask_data(ask), "owner_chat.json": _owner_chat(project, project_row.get("gate", ""))})
            sha = prompt_sha()
            text = prompt(ask, experiment, folder)
        except Exception as failure:
            error = f"snapshot: {type(failure).__name__}: {failure}"
        if not error:
            try:
                turn = driver.one_shot(text, purpose=f"checkpoint:{ask_id}",
                                       opts=driver_module.checkpoint_opts(cfg, read_roots, ask_id))
                if turn.ok:
                    parsed, error = parse(turn.text)
                    fields = parsed or fields
                elif turn.error == pause.REFUSED or pause.limited(turn.error):
                    return None  # the Claude limit: no row, so the review runs after the pause (section 22)
                else:
                    error = "turn: " + (turn.error or "not ok")
            except Exception as failure:  # one row per ask also when the call raises, so it is never re-run
                error = f"turn: {type(failure).__name__}: {failure}"
        row = {"ask_id": ask_id, "project": project, **fields, "prompt_sha": sha,
               "model": cfg.get("checkpoint_model", ""), "error": error, "at": rows.now()}
        with rows.locked():
            found = items.checkpoints().get(ask_id)
            if found is not None:
                return found
            rows.append(paths.checkpoints(), row)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if row["points"]:
        try:
            items.add_event("", project, "checkpoint", f"Checkpoint review of {ask_id}: {len(row['points'])} points.",
                            items.RUNNER, ask_id)
        except ValueError as failure:
            log.warning("checkpoint %s: no event: %s", ask_id, failure)
    return row


__all__ = ["LENSES", "MAX_CITES", "MAX_OPEN", "MAX_OPTION", "MAX_POINT", "MAX_POINTS", "MAX_POST", "PROMPT", "due",
           "guard_roots", "parse", "post", "prompt", "prompt_sha", "roots", "run"]
