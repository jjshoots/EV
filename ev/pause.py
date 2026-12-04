"""The Claude limit pause (design section 22, owner ruling 2026-12-03, "Fix 1").

When the owner's Claude usage limit is reached, every turn fails with a text such as "You've hit your individual
spend limit · ... · your 5-hour limit resets 8:50pm (America/Los_Angeles)" (seen 2026-12-03 16:25: 16 failed turns
and 3 confusing asks). EV then pauses as a whole: it starts no turn, raises no ask for the failure and does not
count it against a project. The pause is kept in `pause.json` in the state dir, so a restart keeps it.

limited     the class of a turn's error: "limit" (hit your ... limit), "billing" (the older 403 "can't use your
            Claude subscription", no known reset time), or "".
reset_at    the reset time a limit error names ("resets 8:50pm (America/Los_Angeles)"), as epoch seconds, or None.
note        a failed turn's error: when it is of a limit class, enter (or extend) the pause. driver.end_turn calls it
            for every turn, so every kind of turn (PI, talk, desk, care, answer delivery, probe) is covered.
current     the pause, or None. `until` is the reset time (None: unknown); `next_probe` when it is unknown.
due         "resume" at the reset time, "probe" every PROBE_SECONDS when the reset time is unknown, else "".
line        the one line a thread gets: "The Claude limit is reached. EV continues at <time>."
"""
import math
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ev import paths, rows

# An engine limit: with no known reset time, one cheap probe turn this often.
PROBE_SECONDS = 600
# Resume this long after the named reset time (the clock of the limit and ours may differ a little).
RESUME_MARGIN_SECONDS = 60
PAUSED = "The Claude limit is reached."
# The purpose of the probe turn: the one turn the drivers let through while EV is paused.
PROBE = "probe"
# The refusal of every other turn while EV is paused (a refusal writes no turn row and raises no ask).
REFUSED = "paused: the Claude limit is reached"
RESUMED = "EV continues."
MAX_ERROR = 300

_LIMIT = re.compile(r"hit\s+your\b.*?\blimit", re.IGNORECASE | re.DOTALL)
_BILLING = re.compile(r"can(?:'|’|no)t\s+use\s+your\s+claude\s+subscription", re.IGNORECASE)
_RESET = re.compile(r"resets\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)?\s*(?:\(([^)]+)\))?", re.IGNORECASE)


def limited(error) -> str:
    """"limit", "billing" or "" for a turn's error text."""
    text = str(error or "")
    if _LIMIT.search(text):
        return "limit"
    if _BILLING.search(text):
        return "billing"
    return ""


def reset_at(error, now: float | None = None) -> float | None:
    """The next time (epoch seconds, at or after now) of the reset the error text names, in its time zone (the
    local zone when it names none or one that is not known); None when it names no clock time."""
    hit = _RESET.search(str(error or ""))
    if not hit:
        return None
    hour, minute, half, zone_name = int(hit.group(1)), int(hit.group(2) or 0), (hit.group(3) or "").lower(), hit.group(4)
    if half:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if half.startswith("p") else 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    try:
        zone = ZoneInfo(zone_name.strip()) if zone_name else None
    except (ZoneInfoNotFoundError, ValueError):
        zone = None
    now = time.time() if now is None else now
    here = datetime.fromtimestamp(now, zone) if zone else datetime.fromtimestamp(now).astimezone()
    when = here.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if when.timestamp() < now - RESUME_MARGIN_SECONDS:
        when += timedelta(days=1)
    return when.timestamp()


def current() -> dict | None:
    """The pause, or None. A file that cannot be read is no pause (logged by rows); the next limit error writes it
    again."""
    try:
        data = rows.read_json(paths.pause(), None)
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("since") else None


def note(error, now: float | None = None) -> dict | None:
    """Enter the pause when the error is of a limit class: write `pause.json` (since, until, kind, error,
    next_probe, told). A pause that exists is kept (its `since` and `told`), with the newest reset time. Returns
    the pause, or None when the error is not of a limit class."""
    kind = limited(error)
    if not kind:
        return None
    now = time.time() if now is None else now
    until = reset_at(error, now) if kind == "limit" else None
    with rows.locked():
        old = current() or {}
        row = {"since": old.get("since") or rows.now(), "kind": kind, "error": str(error or "")[:MAX_ERROR],
               "until": until + RESUME_MARGIN_SECONDS if until is not None else None,
               "next_probe": now + PROBE_SECONDS, "told": list(old.get("told") or [])}
        rows.write_json(paths.pause(), row)
        return row


def due(row: dict | None, now: float | None = None) -> str:
    """What the pause needs now: "resume" (the reset time passed), "probe" (no reset time known and the probe is
    due), else ""."""
    if not row:
        return ""
    now = time.time() if now is None else now
    until = row.get("until")
    if isinstance(until, (int, float)) and not isinstance(until, bool) and math.isfinite(until):
        return "resume" if now >= until else ""
    probe = row.get("next_probe")
    if not isinstance(probe, (int, float)) or isinstance(probe, bool) or not math.isfinite(probe):
        return "probe"
    return "probe" if now >= probe else ""


def update(**fields) -> dict | None:
    """Merge fields into the pause (under the lock); None when there is no pause."""
    with rows.locked():
        row = current()
        if row is None:
            return None
        row.update(fields)
        rows.write_json(paths.pause(), row)
        return row


def clear() -> dict | None:
    """End the pause. Returns the pause that ended, or None."""
    with rows.locked():
        row = current()
        paths.pause().unlink(missing_ok=True)
        return row


def when_text(row: dict) -> str:
    """The reset time of a pause in words, in the local zone ("8:51pm"), or "" when it is not known."""
    until = row.get("until") if row else None
    if not isinstance(until, (int, float)) or isinstance(until, bool) or not math.isfinite(until):
        return ""
    return datetime.fromtimestamp(until).astimezone().strftime("%-I:%M%p %Z").replace("AM", "am").replace("PM", "pm")


def line(row: dict) -> str:
    """The one line a thread, the page and `ev status` get while EV is paused."""
    at = when_text(row)
    if at:
        return f"{PAUSED} EV continues at {at}."
    return f"{PAUSED} EV continues when it resets; it checks every {PROBE_SECONDS // 60} minutes."


__all__ = ["PAUSED", "PROBE", "PROBE_SECONDS", "REFUSED", "RESUMED", "clear", "current", "due", "limited", "line", "note", "reset_at",
           "update", "when_text"]
