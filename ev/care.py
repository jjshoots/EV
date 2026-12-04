"""Context care: EV suggests a compact; the agent decides when; EV runs it when the agent asks.

Owner ruling 2026-12-03 (verbatim): "compaction should allow the main agent to decide, we only suggest."

read_status      the PI's status.json, checked, or None. The runner reads it for the `step` event and to choose
                 the next turn. `step_boundary: true` means a milestone closed (owner ruling 2026-12-03, review
                 call 7): a step of the work is finished and its findings are recorded; the runner then posts
                 that step's findings in the thread. Context care is tied to it: the suggestion tells the agent
                 to compact at or after such a boundary, never in the middle of a step.
blocked          a live `care` ask of the project exists; no suggestion while it does.
hint             the suggestion text to add to the next prompt EV sends anyway, or "": the last turn is above
                 `compact_at_tokens`, and this is the first prompt above it since the last compact, or
                 HINT_EVERY_TURNS turns passed since the last suggestion. Never an order and never a turn of
                 its own.
request_compact  the agent's ping (`ev pi compact`): the hand-off must be written in the current turn and
                 have a `Next action:` line; then the project's `care` field becomes "compact".
verify_handoff   the problems of a hand-off file; [] when good.
step             one send per call, in the project's own session; advances the `care` field
                 "compact" -> "regain" -> "". State is read from the project row and turns.jsonl at each
                 call, so a call after a kill at any point is safe.

EV never forces a stash or a compact. The CLI's own compact near 367k tokens is the only fallback.
A fresh session is never started in place of the compact (ruling D15): this module never calls `start`.
"""
import json
import logging
import math
import time
from pathlib import Path

from ev import asks, config, driver as driver_module, items, pause, paths, rows

STATES = ("working", "waiting", "background", "done")
NEXT_ACTION = "Next action:"
MAX_FAILS = 2
# After a suggestion, EV suggests again only after this many more turns of the project (above the mark).
HINT_EVERY_TURNS = 5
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


def hint(project_row: dict, cfg: dict) -> str:
    """The compact suggestion for the next prompt, or "". Due when no care is in progress, the project's last
    turn ended ok above `compact_at_tokens`, no live `care` ask exists, and either no suggestion was made since
    the last compact or HINT_EVERY_TURNS turns started since the last one. The caller records `hint_mark`
    when it sends the prompt."""
    project = project_row["id"]
    if project_row.get("care", "") != "":
        return ""
    last = driver_module.last_turn(project)
    if not last or last.get("ok") is not True:
        return ""
    tokens = last.get("tokens")
    if isinstance(tokens, bool) or not isinstance(tokens, (int, float)) or not tokens > cfg["compact_at_tokens"]:
        return ""
    at, count = project_row.get("care_hint_at"), project_row.get("care_hint_n")
    if (isinstance(at, (int, float)) and not isinstance(at, bool) and at >= _last_care_end(project)
            and isinstance(count, int) and _turn_count(project) - count < HINT_EVERY_TURNS):
        return ""
    if blocked(project):
        return ""
    return _hint_text(project_row, cfg, int(tokens))


def _turn_count(project: str) -> int:
    return sum(1 for row in driver_module.turns().values() if row.get("project") == project)


def hint_mark(project: str) -> dict:
    """The project fields that record a suggestion as sent now (set them when the prompt goes out)."""
    return {"care_hint_at": time.time(), "care_hint_n": _turn_count(project)}


def _hint_text(row: dict, cfg: dict, tokens: int) -> str:
    project = row["id"]
    skill = repo_skill(cfg, "stash_skill", row.get("repo"))
    save = (f"run the skill `{skill}` (the Skill tool, or `/{skill}`), then write" if skill else "write")
    return (f"EV note (a suggestion, not an order): your context is {tokens:,} tokens, above EV's mark of "
            f"{cfg['compact_at_tokens']:,}. At a point you judge good (at or after a step boundary: a milestone "
            f"closed; not in the middle of a task), {save} the hand-off to {paths.handoff(project)} (sections "
            f"Goal, State, Decisions, Open questions, Files, and a last line that starts `{NEXT_ACTION}`), then "
            "run `ev pi compact` and end "
            "the turn. EV then compacts this session and sends a regain prompt. You decide when; until then, "
            "go on with the work.")


def request_compact(project: str) -> list[str]:
    """The agent asks EV to compact its session after the current turn. [] when recorded; else the problems
    (nothing is written): no running project, care already in progress, no live turn, or a hand-off that was
    not written in this turn or has no `Next action:` line."""
    row = items.projects().get(project)
    if row is None or row.get("state") not in ("start", "run"):
        return ["project: only a running project can be compacted."]
    if row.get("care"):
        return [f"care: a compact is already in progress ({row['care']})."]
    live = [t for t in driver_module.live_turns() if t.get("project") == project]
    if not live:
        return ["turn: no live turn of this project; run ev pi compact inside your turn."]
    started = max(rows.epoch(t.get("started")) for t in live)
    problems = verify_handoff(paths.handoff(project), math.floor(started))
    if problems:
        return problems
    items.set_project(project, care="compact", care_since=time.time())
    return []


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
        problems.append(f"hand-off: {path.name} is older than the start of this turn")
    if not text.strip():
        problems.append(f"hand-off: {path.name} is empty")
    elif not any(line.startswith(NEXT_ACTION) for line in text.splitlines()):
        problems.append(f"hand-off: {path.name} has no line that starts `{NEXT_ACTION}`")
    return problems


def _last_care_end(project: str) -> float:
    """When the latest ended care turn of this project ended (epoch), or 0. hint() counts a suggestion made
    before this moment as spent: a compact resets the suggestion."""
    ends = [rows.epoch(row.get("ended")) for row in driver_module.turns().values()
            if row.get("project") == project and str(row.get("purpose", "")).startswith("care:") and "ended" in row]
    return max(ends, default=0.0)


def _care_turns(project: str, purpose: str, since: float) -> list[dict]:
    """The turns of this project and purpose that started at or after `since` (to the second), in order. A turn
    that failed on the Claude limit is left out (section 22): it is no care failure, and the step is sent again
    after the pause."""
    floor = math.floor(since)
    return [row for row in driver_module.turns().values()
            if row.get("project") == project and row.get("purpose") == purpose
            and rows.epoch(row.get("started")) >= floor
            and not (row.get("ok") is False and pause.limited(row.get("error")))]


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


def repo_skill(cfg: dict, key: str, repo) -> str:
    """The skill named by config `key` (`stash_skill`, `regain_skill`) as the PI calls it: the plain name when
    the repo has it as a project skill (`<repo>/.claude/skills/<name>/SKILL.md`), else `<plugin>:<name>` when a
    resolved `pi_plugins` entry has `skills/<name>/SKILL.md`; else "". The repo's own copy wins."""
    name = cfg.get(key) or ""
    if not isinstance(name, str) or not name:
        return ""
    if repo and (Path(repo) / ".claude" / "skills" / name / "SKILL.md").is_file():
        return name
    for entry, folder in config.plugin_dirs(cfg):
        if (folder / "skills" / name / "SKILL.md").is_file():
            return f"{config.plugin_name(entry, folder)}:{name}"
    return ""


def _compact_prompt(project: str) -> str:
    return f"/compact Keep the path {paths.handoff(project)} and the next action."


def _regain_prompt(row: dict, cfg: dict) -> str:
    """The regain turn. With the repo's regain skill named in config, the PI runs it on the hand-off."""
    project = row["id"]
    skill = repo_skill(cfg, "regain_skill", row.get("repo"))
    if skill:
        return (f"Read {paths.handoff(project)}, then run the skill `{skill}` (the Skill tool, or `/{skill}`) on "
                f"this project and the documents the hand-off names, then continue with its next action.")
    return f"Read {paths.handoff(project)} (use the repo's regain skill if it has one), then continue."


def step(project_row: dict, driver, cfg: dict) -> None:
    """Advance context care by at most one send, after the agent asked for it. Never starts a session."""
    project = project_row["id"]
    row = items.projects().get(project, project_row)
    care = row.get("care", "")
    if care not in ("compact", "regain"):
        if care:  # "stash" of EV 0.3: that order is gone; the agent decides when to compact
            items.set_project(project, care="")
        return
    since = row.get("care_since")
    if isinstance(since, bool) or not isinstance(since, (int, float)):
        since = 0.0
    if care == "compact":
        _step_compact(row, driver, cfg, since)
    else:
        _step_regain(row, driver, cfg, since)


def _step_compact(row: dict, driver, cfg: dict, since: float) -> None:
    """The compact: one try; a compact turn that did not compact gives one care ask."""
    project = row["id"]
    done = _care_turn(project, "care:compact", since)
    if done is not None:
        if "ended" in done:
            _after_compact(project, done.get("ok"), done.get("compacted"))
        return
    turn = _send(row, driver, cfg, _compact_prompt(project), "care:compact")
    if turn is not None and not (not turn.ok and pause.limited(turn.error)):
        _after_compact(project, turn.ok, turn.compacted)


def _step_regain(row: dict, driver, cfg: dict, since: float) -> None:
    """The regain: sent again until MAX_FAILS turns ended not ok, then one care ask."""
    project = row["id"]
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
    turn = _send(row, driver, cfg, _regain_prompt(row, cfg), "care:regain")
    if turn is not None and turn.ok:
        items.set_project(project, care="")
