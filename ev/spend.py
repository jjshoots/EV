"""Spend rows and totals, and the count of active agents.

Every dollar is a paid external API call. spend.jsonl is append-only:
  {project, type: grant|spend|plan, usd, note, source, by, at}

Budget = the grants. Current = the spend rows. Projected = Current + the plan rows + the cost of the pick of
each live ask of the project that has a pick. A pick with a cost that is not known makes Projected "at least".

Agents: a live turn is a start row in turns.jsonl with no end row. A helper is a transcript file of a session in
agent_sessions.jsonl that changed in the last ACTIVE_SECONDS. Only the time of the file is read (os.stat).
No transcript is opened.
"""
import math
import os
import re
import time
from datetime import datetime
from pathlib import Path, PurePath

from ev import config, paths, rows

TYPES = ("grant", "spend", "plan")
OWNER_SAID = "owner said"
SPEND_NEED = ("project", "type", "usd", "source", "by", "at")
ACTIVE_SECONDS = 120
QUIET_MARGIN = 5  # seconds: an end time is written to the second, after the process ended
_FILE_LINES = re.compile(r"[^:\s]+:\d+(-\d+)?(,\s*\d+(-\d+)?)*")
_INTAKE = re.compile(r"intake \S+")


def _blocked() -> set[str]:
    try:
        cfg = config.load()
    except ValueError:
        cfg = config.DEFAULTS
    return set(cfg.get("blocked_parts") or ())


def _is_file_lines(source: str) -> bool:
    return bool(_FILE_LINES.fullmatch(source))


def refusals(row: dict) -> list[str]:
    """Every reason to refuse this spend row. [] means it can be written."""
    if not isinstance(row, dict):
        return ["row: must be an object"]
    why = []
    if not str(row.get("project", "")).strip():
        why.append("no project")
    if row.get("type") not in TYPES:
        why.append("type is not grant, spend or plan")
    usd = row.get("usd")
    if not isinstance(usd, (int, float)) or isinstance(usd, bool) or not math.isfinite(usd) or usd < 0:
        why.append("usd is not a number of 0 or more")
    source = str(row.get("source", "")).strip()
    if not source:
        why.append("no source")
    elif source != OWNER_SAID and not _INTAKE.fullmatch(source):
        if not _is_file_lines(source):
            why.append('the source is not file:lines, "owner said" or "intake <ask id>"')
        elif _blocked() & set(PurePath(source.split(":")[0]).parts):
            why.append("the source is under a blocked folder")
    by = str(row.get("by", "")).strip()
    if not by:
        why.append("no by")
    elif row.get("type") == "grant" and by != "owner":
        why.append("by: a grant is made by the owner only")
    return why


def add(row: dict) -> tuple[int, dict]:
    """Check one row and append it to spend.jsonl. Returns (status, row or refusal)."""
    why = refusals(row)
    if why:
        return 400, {"error": "Refused, nothing was written: " + "; ".join(why), "problems": why}
    out = {"project": row["project"], "type": row["type"], "usd": row["usd"], "note": str(row.get("note", "")),
           "source": str(row["source"]).strip(), "by": str(row["by"]).strip(), "at": rows.now()}
    with rows.locked():
        rows.append(paths.spend(), out)
    return 200, out


def _repo_of_project(project: str) -> Path | None:
    """The configured repo of the latest row of this project, else None."""
    found, _ = rows.read_rows(paths.projects(), ("id",))
    row = rows.latest(found, "id").get(project)
    repo = row.get("repo") if row else None
    if not isinstance(repo, str) or not repo.strip():
        return None
    try:
        cfg = config.load()
    except ValueError:
        return None
    return Path(repo) if config.repo_of(cfg, repo) is not None else None


def check() -> list[str]:
    """Bad lines of spend.jsonl, and each row that would be refused or cites a file that is not in its repo."""
    spend_rows, bad = rows.read_rows(paths.spend(), SPEND_NEED)
    problems = [f"bad line: {b['file']} line {b['line']} ({b['why']})" for b in bad]
    for number, row in enumerate(spend_rows, 1):
        why = refusals(row)
        source = str(row.get("source", "")).strip()
        if not why and _is_file_lines(source):
            repo = _repo_of_project(row["project"])
            if repo is None:
                why = [f"project: no repo in config for {row['project']}"]
            else:
                root = repo.resolve()
                target = (root / source.split(":")[0]).resolve()
                if root not in target.parents or not target.is_file():
                    why = ["the source file does not exist in the repo"]
        problems += [f"spend row {number} ({row.get('project')}): {w}" for w in why]
    return problems


def money(rows_of_type: list[dict]) -> float:
    return round(sum(r["usd"] for r in rows_of_type), 2)


def totals(spend_rows: list[dict], live: list[dict]) -> dict:
    """Budget, Current and Projected for each project and in total. `live` is the live asks;
    an ask with no pick (intake, runner asks) adds nothing to Projected."""
    live = [a for a in live if a.get("pick")]
    names = sorted({r["project"] for r in spend_rows} | {a["project"] for a in live})
    projects = []
    for name in names:
        mine = [r for r in spend_rows if r["project"] == name]
        grants, spent, plans = ([r for r in mine if r["type"] == kind] for kind in TYPES)
        asks = [a for a in live if a["project"] == name]
        known = [a for a in asks if isinstance(a.get("usd"), (int, float)) and not isinstance(a.get("usd"), bool)]
        current = money(spent)
        projected = round(current + money(plans) + sum(a["usd"] for a in known), 2)
        budget = money(grants) if grants else None
        projects.append({
            "project": name, "budget": budget, "current": current, "projected": projected,
            "at_least": len(known) < len(asks), "over": budget is not None and projected > budget,
            "from": {
                "budget": [f"${r['usd']:g}: {r['source']}" for r in grants],
                "current": [f"${r['usd']:g}: {r['source']}" for r in spent],
                "projected": [f"plan ${r['usd']:g}: {r['source']}" for r in plans]
                + [f"pick of the ask {a['id']}: " + (f"${a['usd']:g}" if a in known else "cost not known") for a in asks],
            },
        })
    projects.sort(key=lambda p: (p["budget"] is None, -(p["projected"] / p["budget"]) if p["budget"] else 0, p["project"]))
    return {
        "projects": projects,
        "total": {
            "budget": round(sum(p["budget"] or 0 for p in projects), 2),
            "current": round(sum(p["current"] for p in projects), 2),
            "projected": round(sum(p["projected"] for p in projects), 2),
            "at_least": any(p["at_least"] for p in projects),
            "no_budget": [p["project"] for p in projects if p["budget"] is None],
        },
    }


def left(project: str, spend_rows: list[dict]) -> float:
    """The grants of a project minus its spend rows. Plan rows do not count."""
    mine = [r for r in spend_rows if r.get("project") == project]
    return round(money([r for r in mine if r["type"] == "grant"]) - money([r for r in mine if r["type"] == "spend"]), 2)


def transcripts_root() -> Path:
    """The folder that holds one folder of session transcripts per working folder."""
    return Path.home() / ".claude" / "projects"


def _stat_files(folder: str) -> list[float]:
    """The mtimes of the .jsonl files under a folder, at any depth. os.scandir and os.stat only."""
    found = []
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return found
    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=False):
                found += _stat_files(entry.path)
            elif entry.name.endswith(".jsonl") and entry.is_file(follow_symlinks=False):
                found.append(os.stat(entry.path).st_mtime)
        except OSError:
            continue
    return found


def _transcript_folders() -> list[str] | None:
    """The working-folder folders under transcripts_root(): one os.scandir. None when it cannot be listed."""
    try:
        return [entry.path for entry in os.scandir(transcripts_root()) if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return None


def _quiet_sessions(turn_rows: list[dict], at: float) -> set[str]:
    """The session ids whose turns all ended more than ACTIVE_SECONDS (+ QUIET_MARGIN) before `at`. A transcript
    is written only while a turn of its session runs, so no file of such a session can count as active: its
    files need no os.stat. A session with a live turn, an end time that cannot be read, or no turn is not quiet."""
    ends: dict[str, float | None] = {}
    for turn in _merged_turns(turn_rows).values():
        session_id = turn.get("session_id")
        if not session_id:
            continue
        ended = _when(turn["ended"]) if turn.get("ended") else None
        if ended is None or ends.get(session_id, 0.0) is None:
            ends[session_id] = None
        else:
            ends[session_id] = max(ended, ends.get(session_id, 0.0))
    return {sid for sid, ended in ends.items() if ended is not None and at - ended > ACTIVE_SECONDS + QUIET_MARGIN}


def _when(text) -> float | None:
    try:
        return datetime.fromisoformat(str(text)).timestamp()
    except ValueError:
        return None


def _session_times(session_id: str, folders: list[str] | None = None) -> list[float] | None:
    """The mtimes of the transcript files of one session; None when none is found. Opens no file.
    `folders`: from _transcript_folders(), listed once per call of agents(); listed here when not given."""
    times, seen = [], False
    folders = _transcript_folders() if folders is None else folders
    if folders is None:
        return None
    for folder in folders:
        try:
            times.append(os.stat(os.path.join(folder, session_id + ".jsonl")).st_mtime)
            seen = True
        except OSError:
            pass
        sub = os.path.join(folder, session_id)
        if os.path.isdir(sub):
            seen = True
            times += _stat_files(sub)
    return times if seen else None


def _merged_turns(turn_rows: list[dict]) -> dict[str, dict]:
    merged: dict[str, dict] = {}
    for row in turn_rows:
        merged.setdefault(row["turn_id"], {}).update(row)
    return merged


def _live_turns(turn_rows: list[dict]) -> list[dict]:
    return [row for row in _merged_turns(turn_rows).values() if row.get("started") and not row.get("ended")]


def agents(at: float | None = None) -> dict:
    """Live turns in total and per project, and helpers: transcript files of known sessions that changed
    in the last ACTIVE_SECONDS. Uses os.stat and os.scandir only; no transcript is opened.
    No session id is in `problems` (the page shows them): a problem names the project or the file."""
    at = time.time() if at is None else at
    turn_rows, bad_turns = rows.read_rows(paths.turns(), ("turn_id",))
    session_rows, bad_sessions = rows.read_rows(paths.agent_sessions(), ("session_id",))
    problems = [f"bad line: {b['file']} line {b['line']} ({b['why']})" for b in bad_turns + bad_sessions]
    live = _live_turns(turn_rows)
    by_project: dict[str, int] = {}
    for turn in live:
        if turn.get("project"):
            by_project[turn["project"]] = by_project.get(turn["project"], 0) + 1
    helpers = 0
    live_sessions = {turn.get("session_id"): turn.get("project") or "?" for turn in live}
    quiet, folders = _quiet_sessions(turn_rows, at), _transcript_folders()
    for session_id in dict.fromkeys(row["session_id"] for row in session_rows):
        try:
            paths.safe_name(session_id, "session_id")
        except ValueError:
            problems.append("agent_sessions.jsonl: a session id is not a safe name")
            continue
        if session_id in quiet:
            continue
        times = None if folders is None else _session_times(session_id, folders)
        if times is None:
            if session_id in live_sessions:
                problems.append(f"no transcript found for a live turn of {live_sessions[session_id]}")
            continue
        helpers += sum(1 for changed in times if at - changed <= ACTIVE_SECONDS)
    return {"total": len(live), "by_project": by_project, "helpers": helpers, "problems": problems}
