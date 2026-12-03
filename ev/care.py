"""Context care: when a PI's context is stashed and compacted, and the stash-compact-regain sequence.

read_status     the PI's status.json, checked, or None.
blocked         a live `care` ask of the project exists; `due` is false while it does.
due             the last turn is above `compact_at_tokens` at a step boundary, no care in progress.
verify_handoff  the problems of a hand-off file; [] when good.
step            one send per call, in the project's own session; advances the project's `care` field
                "" -> "stash" -> "compact" -> "regain" -> "". State is read from the project row and
                turns.jsonl at each call, so a call after a kill at any point is safe.

A fresh session is never started in place of the compact (ruling D15): this module never calls `start`.
"""
import json
import logging
import math
import time
from datetime import datetime
from pathlib import Path

from ev import asks, driver as driver_module, items, paths, rows

STATES = ("working", "waiting", "done")
NEXT_ACTION = "Next action:"
MAX_FAILS = 2
log = logging.getLogger("ev.care")


def read_status(project: str) -> dict | None:
    """The PI's status.json with `step_boundary` a strict bool and `_mtime`; None when missing or not valid."""
    path = paths.status(project)
    try:
        mtime = path.stat().st_mtime
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("state") not in STATES:
        return None
    return {**data, "step_boundary": data.get("step_boundary") is True, "_mtime": mtime}


def blocked(project: str) -> bool:
    """True when a live `care` ask of the project exists, or the ask files cannot be read."""
    found, decisions, bad = rows.read_all()
    if bad:
        return True
    return any(a.get("project") == project and a.get("kind") == "care" for a in rows.live_asks(found, decisions))


def due(project_row: dict, last_turn: dict | None, status: dict | None, cfg: dict) -> bool:
    """True only when no care is in progress, the last turn ended ok above the limit, and the PI is at a
    step boundary; and no live `care` ask of the project exists."""
    if project_row.get("care", "") != "":
        return False
    if not last_turn or "ended" not in last_turn or last_turn.get("ok") is not True:
        return False
    tokens = last_turn.get("tokens")
    if isinstance(tokens, bool) or not isinstance(tokens, (int, float)):
        return False
    if not tokens > cfg["compact_at_tokens"]:
        return False
    if status is None or status.get("step_boundary") is not True:
        return False
    if status.get("_mtime", 0.0) <= _last_care_end(project_row["id"]) + 1.0:  # turn times are whole seconds
        return False
    return not blocked(project_row["id"])


def verify_handoff(path: Path, since: float) -> list[str]:
    """The problems of the hand-off file: missing, older than `since`, empty, no `Next action:` line."""
    path = Path(path)
    try:
        stat = path.stat()
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [f"hand-off: {path.name} does not exist"]
    problems = []
    if stat.st_mtime < since:
        problems.append(f"hand-off: {path.name} is older than the start of the stash")
    if not text.strip():
        problems.append(f"hand-off: {path.name} is empty")
    elif not any(line.startswith(NEXT_ACTION) for line in text.splitlines()):
        problems.append(f"hand-off: {path.name} has no line that starts `{NEXT_ACTION}`")
    return problems


def _epoch(stamp) -> float:
    try:
        return datetime.fromisoformat(str(stamp)).timestamp()
    except ValueError:
        return 0.0


def _last_care_end(project: str) -> float:
    """When the latest ended care turn of this project ended (epoch), or 0. A step boundary that was written
    before that moment was already served by that care sequence: care is due again only for a newer one."""
    ends = [_epoch(row.get("ended")) for row in driver_module.turns().values()
            if row.get("project") == project and str(row.get("purpose", "")).startswith("care:") and "ended" in row]
    return max(ends, default=0.0)


def _care_turns(project: str, purpose: str, since: float) -> list[dict]:
    """The turns of this project and purpose that started at or after `since` (to the second), in order."""
    floor = math.floor(since)
    return [row for row in driver_module.turns().values()
            if row.get("project") == project and row.get("purpose") == purpose
            and _epoch(row.get("started")) >= floor]


def _care_turn(project: str, purpose: str, since: float) -> dict | None:
    """The latest turn of this project and purpose that started at or after `since`."""
    found = _care_turns(project, purpose, since)
    return found[-1] if found else None


def _progress(project: str, purpose: str, since: float) -> str:
    """"live" (a turn runs), "ok" (one ended ok), "failed" (MAX_FAILS ended not ok), else "send"."""
    found = _care_turns(project, purpose, since)
    if any("ended" not in row for row in found):
        return "live"
    if any(row.get("ok") is True for row in found):
        return "ok"
    if len(found) >= MAX_FAILS:
        return "failed"
    return "send"


def _send(project_row: dict, driver, cfg: dict, prompt: str, purpose: str):
    """One send in the project's own session. None when it was refused (the session is busy)."""
    turn = driver.send(project_row["id"], project_row["session_id"], Path(project_row["repo"]), prompt, purpose,
                       driver_module.pi_opts(cfg, project_row))
    if turn.refused:
        return None
    return turn


def _stop(project: str, ask: str, why_now: str) -> None:
    """One `care` interrupt ask (keyed by project and kind), then the care field back to "".
    When the ask cannot be written, log it and leave the care field: the next step tries again."""
    status, body = items.raise_ask(asks.runner_ask(project, "care", ask, why_now), items.RUNNER, once=True)
    if status != 200:
        log.error("care ask of project %s not written (%s): %s", project, status, body.get("error", body))
        return
    items.set_project(project, care="")


def _compacted(ok, compacted) -> bool:
    return ok is True and compacted is True


def _after_compact(project: str, ok, compacted) -> None:
    if _compacted(ok, compacted):
        items.set_project(project, care="regain")
    else:
        _stop(project, "Context care stopped: the compact did not happen. Continue without it?",
              "The compact turn came back without a compact.")


def _stash_prompt(project: str) -> str:
    return (f"Write the hand-off to {paths.handoff(project)} now, also when the file looks current: it is checked "
            f"to be newer than this message. Use the repo's stash skill if it has one, else these "
            f"sections: Goal, State, Decisions, Open questions, Files, and a last line that starts `{NEXT_ACTION}`.")


def _compact_prompt(project: str) -> str:
    return f"/compact Keep the path {paths.handoff(project)} and the next action."


def _regain_prompt(project: str) -> str:
    return f"Read {paths.handoff(project)} (use the repo's regain skill if it has one), then continue."


def step(project_row: dict, driver, cfg: dict) -> None:
    """Advance context care by at most one send. Never starts a session."""
    project = project_row["id"]
    row = items.projects().get(project, project_row)
    care = row.get("care", "")
    if care == "":
        items.set_project(project, care="stash", care_since=time.time())
        _send(row, driver, cfg, _stash_prompt(project), "care:stash")
        return
    since = row.get("care_since")
    if isinstance(since, bool) or not isinstance(since, (int, float)):
        since = 0.0
    if care == "stash":
        stash = _progress(project, "care:stash", since)
        if stash == "live":
            return
        if stash == "failed":
            _stop(project, "Context care stopped: the agent did not write the hand-off. Continue without a compact?",
                  f"The stash turn ended not ok {MAX_FAILS} times.")
            return
        if stash == "send":
            _send(row, driver, cfg, _stash_prompt(project), "care:stash")
            return
        problems = verify_handoff(paths.handoff(project), since)
        if problems:
            _stop(project, "Context care stopped: the hand-off is not good. Continue without a compact?",
                  "; ".join(problems))
            return
        row = items.set_project(project, care="compact")
        care = "compact"
    if care == "compact":
        done = _care_turn(project, "care:compact", since)
        if done is not None:
            if "ended" in done:
                _after_compact(project, done.get("ok"), done.get("compacted"))
            return
        turn = _send(row, driver, cfg, _compact_prompt(project), "care:compact")
        if turn is not None:
            _after_compact(project, turn.ok, turn.compacted)
        return
    if care == "regain":
        regain = _progress(project, "care:regain", since)
        if regain == "live":
            return
        if regain == "ok":
            items.set_project(project, care="")
            return
        if regain == "failed":
            _stop(project, "Context care stopped: the agent did not read the hand-off back. Continue?",
                  f"The regain turn ended not ok {MAX_FAILS} times.")
            return
        turn = _send(row, driver, cfg, _regain_prompt(project), "care:regain")
        if turn is not None and turn.ok:
            items.set_project(project, care="")
