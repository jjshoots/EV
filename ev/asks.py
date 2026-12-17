"""What a valid ask is; copy and hash its cited source lines; write it.

refusals    every reason to refuse an ask, one line each, each naming its field.
prepare     the row to write: cited lines copied from the project's repo, with their sha256.
add         refusals, then prepare, then rows.add_ask. A refused ask writes nothing. A question over the cap
            of live questions (2 per project, 1 per item that is not accepted) is refused here. A scope question
            (`scope: true`) may be MAX_SCOPE_ASK long; one may be live per project, outside the cap of 2.
add_once    add, unless a live ask with the same project and kind exists (one lock).
runner_ask  a valid ask raised by the runner (no pick).
question_ask  a valid ask of kind `question`: a free-text follow-up question, no choices, no pick.
check       bad lines, and each claim of a live ask whose source changed since it was copied.
is_ev_repo  True when a repo is EV itself (its `.claude-plugin/plugin.json` has the name `ev`).
pull_request  (owner/repo, PR number) of a GitHub pull request link, or None.
origin_repo  the GitHub owner/repo of a repo's `origin` remote, or "".

Nothing here opens or stats a path under a blocked folder (config `blocked_parts`).
"""
import hashlib
import math
import re
from pathlib import Path, PurePath

import ev
from ev import config, paths, rows

KINDS = ("intake", "approve", "close", "budget", "stopped", "demo", "care", "direction", "question")
LEVELS = ("planned", "interrupt")
SURE = ("strong", "moderate", "weak")
PICK_BY = ("owner-skill proxy", "pi", "none")
NOT_KNOWN = "not known"
MAX_RESTS_ON = 5
INTAKE = "intake"
QUESTION = rows.QUESTION
MAX_QUESTION_ASK = 600
MAX_LIVE_QUESTIONS = 2
MAX_ITEM_QUESTIONS = 1
# The scope question (design 3.4, S5): the unknowns of a project with no talk before the start, in one question.
MAX_SCOPE_ASK = 2500
MAX_LIVE_SCOPE = 1
INTAKE_KEYS = ("accept", "drop")
# EV's own answer keys (design 3.1, C2): `stop` and items.CLOSE_KEY close a project, so only the runner's asks use
# them (asks cannot import items; tests check that the two agree).
EV_KEYS = ("stop", "close_project")
REQUEST_FIELDS = ("author", "author_id", "link")
UNTRUSTED = ("id", "at", "replaces")
# A self-update (design section 27, batch 3): an approve ask of EV's own repo carries `self_update` with the pull
# request, its approved head and the version it installs; the owner's answer `update` lets `ev pi update` run it.
SELF_UPDATE = "self_update"
SELF_UPDATE_KEY = "update"
SELF_UPDATE_FIELDS = ("pr", "head", "version")
_HEAD = re.compile(r"[0-9a-f]{40}")
_VERSION = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,4}")
_PR_LINK = re.compile(r"https://github\.com/(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(?P<pr>\d+)")
_ORIGIN = re.compile(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                     r"(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?")


def _blocked() -> set[str]:
    """The blocked folder names of the config (the defaults when config.json is not valid JSON)."""
    try:
        cfg = config.load()
    except ValueError:
        cfg = config.DEFAULTS
    return set(cfg.get("blocked_parts") or ())


def spans(lines: str) -> list[tuple[int, int]]:
    """'12-14, 20' -> [(12, 14), (20, 20)]. [] when any part is not a line or a range."""
    found = []
    for part in str(lines).split(","):
        hit = re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*", part)
        if not hit:
            return []
        first, last = int(hit.group(1)), int(hit.group(2) or hit.group(1))
        if first < 1 or last < first:
            return []
        found.append((first, last))
    return found


def under_blocked(path: str, blocked: set[str] | None = None) -> bool:
    """True when a part of the path is a blocked folder name. Text only: opens and stats nothing."""
    blocked = _blocked() if blocked is None else blocked
    return bool(blocked & set(PurePath(str(path)).parts))


def read_cited(repo: Path, path: str, lines: str, blocked: set[str] | None = None) -> list[dict] | None:
    """The cited lines as [{n, t}], or None when they cannot be read, the path leaves the repo,
    or it is under a blocked folder. The text guard runs before anything is opened."""
    blocked = _blocked() if blocked is None else blocked
    if not str(path).strip() or under_blocked(path, blocked):
        return None
    root = Path(repo).resolve()
    source = (root / path).resolve()
    if root not in source.parents or under_blocked(str(source.relative_to(root)), blocked) or not source.is_file():
        return None
    text = source.read_text(encoding="utf-8", errors="replace").splitlines()
    copied = []
    for first, last in spans(lines):
        if last > len(text):
            return None
        copied += [{"n": n, "t": text[n - 1]} for n in range(first, last + 1)]
    return copied or None


def digest(copied: list[dict]) -> str:
    return hashlib.sha256("\n".join(f"{c['n']}\t{c['t']}" for c in copied).encode()).hexdigest()


def source_changed(repo: Path, item: dict) -> bool:
    """True when the cited lines of a claim are not today what they were when the ask was written."""
    copied = read_cited(repo, item.get("path", ""), item.get("lines", ""))
    return copied is None or digest(copied) != item.get("sha256")


def bad_link(link: str, blocked: set[str] | None = None) -> bool:
    """A link must be http(s), or a local path that is not under a blocked folder."""
    link = str(link)
    if re.match(r"^https?://\S+$", link):
        return False
    return (bool(re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", link)) or link.startswith("//") or not link.strip()
            or under_blocked(link, blocked))


def project_repo(project: str) -> Path | None:
    """The `repo` of the latest row of this project, when it is in config `repos`; else None. None for intake."""
    if not project or project == INTAKE:
        return None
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


def _intake_refusals(ask: dict, keys: list[str]) -> list[str]:
    why = []
    if ask.get("project") != INTAKE:
        why.append(f"project: an intake ask has the project {INTAKE}")
    if sorted(keys) != sorted(INTAKE_KEYS):
        why.append("choices: an intake ask has the keys accept and drop")
    if ask.get("pick"):
        why.append("pick: an intake ask has no pick")
    if ask.get("pick_by", "none") != "none":
        why.append("pick_by: an intake ask has pick_by none")
    request = ask.get("request")
    if not isinstance(request, dict):
        return why + ["request: an intake ask needs a request object"]
    if not isinstance(request.get("text"), str) or not request["text"].strip():
        why.append("request.text: no text")
    for field in REQUEST_FIELDS:
        if not isinstance(request.get(field, ""), str):
            why.append(f"request.{field}: must be a string")
    if request.get("link") and bad_link(request["link"]):
        why.append("request.link: the link is not http(s) or a local path outside the blocked folders")
    return why


def _pick_refusals(ask: dict, keys: list[str]) -> list[str]:
    why = []
    pick_by = ask.get("pick_by")
    if pick_by not in PICK_BY:
        why.append("pick_by: not one of " + ", ".join(PICK_BY))
    if pick_by == "none":
        if ask.get("pick"):
            why.append("pick: must be empty when pick_by is none")
        return why
    if not ask.get("pick"):
        why.append("no pick")
    elif ask["pick"] not in keys:
        why.append("the pick is not one of the choices")
    for field in ("why", "would_change"):
        if ask.get("pick") and not str(ask.get(field, "")).strip():
            why.append(f"no {field} for the pick")
    return why


def _rests_refusals(ask: dict, low: int, blocked: set[str]) -> list[str]:
    why = []
    items = ask.get("rests_on") if isinstance(ask.get("rests_on"), list) else None
    if items is None or not low <= len(items) <= MAX_RESTS_ON:
        why.append(f"rests_on needs {low} to {MAX_RESTS_ON} items")
    for number, item in enumerate(items or [], 1):
        if not isinstance(item, dict) or item.get("type") not in ("claim", "open") or not str(item.get("text", "")).strip():
            why.append(f"rests_on {number}: needs type claim or open, and a text")
            continue
        if item["type"] == "claim":
            if not str(item.get("path", "")).strip() or not spans(item.get("lines", "")):
                why.append(f"rests_on {number}: a claim with no lines")
            elif under_blocked(item["path"], blocked):
                why.append(f"rests_on {number}: the path is under a blocked folder")
            if not str(item.get("gloss", "")).strip():
                why.append(f"rests_on {number}: a claim with no gloss")
    return why


def _question_refusals(ask: dict, blocked: set[str]) -> list[str]:
    """The refusals of an ask of kind `question`: one free-text question, no choices, no pick, planned. A scope
    question (`scope: true`, a project's only) may be MAX_SCOPE_ASK long, others MAX_QUESTION_ASK."""
    why = []
    text = ask.get("ask")
    scope = ask.get("scope", False)
    if scope not in (True, False):
        why.append("scope: must be true or false")
    elif scope and ask.get("project") == INTAKE:
        why.append(f"scope: a question with the project {INTAKE} is not a scope question")
    if not isinstance(text, str) or not text.strip():
        why.append("no ask")
    elif scope is True:
        if len(text.strip()) > MAX_SCOPE_ASK:
            why.append(f"ask: a scope question has at most {MAX_SCOPE_ASK} characters; this one has "
                       f"{len(text.strip())}")
    elif len(text.strip()) > MAX_QUESTION_ASK:
        why.append(f"ask: a question has at most {MAX_QUESTION_ASK} characters; this one has {len(text.strip())}")
    if not isinstance(ask.get("why_now"), str) or not ask["why_now"].strip():
        why.append("why_now: a question says what the answer changes")
    for field in ("project", "by"):
        if not str(ask.get(field, "")).strip():
            why.append(f"no {field}")
    if ask.get("free_text") is not True:
        why.append("free_text: a question has free_text true")
    if ask.get("choices") != []:
        why.append("choices: a question has no choices; its answer is a free text")
    if ask.get("pick") or ask.get("pick_by", "none") != "none":
        why.append("pick: a question has no pick")
    if ask.get("level") != "planned":
        why.append("level: a question is planned")
    if SELF_UPDATE in ask:
        why.append(f"{SELF_UPDATE}: only an approve ask carries a self-update")
    if ask.get("project") == INTAKE and not str(ask.get("item_id", "")).strip():
        why.append(f"item_id: a question with the project {INTAKE} names its item")
    return why + _rests_refusals(ask, 0, blocked)


def _self_update_refusals(ask: dict, keys: list[str]) -> list[str]:
    """The refusals of an ask that carries `self_update`: an approve ask, not reversible, its link the pull
    request, a choice `update`; `self_update` holds the PR number, the 40-hex head sha and the version."""
    update = ask[SELF_UPDATE]
    why = []
    if ask.get("kind") != "approve":
        why.append(f"{SELF_UPDATE}: only an approve ask carries a self-update")
    if not isinstance(update, dict) or sorted(update) != sorted(SELF_UPDATE_FIELDS):
        return why + [f"{SELF_UPDATE}: must be an object with exactly {', '.join(SELF_UPDATE_FIELDS)}"]
    pr = update["pr"]
    if isinstance(pr, bool) or not isinstance(pr, int) or pr < 1:
        why.append(f"{SELF_UPDATE}.pr: must be the pull request's number")
    if not isinstance(update["head"], str) or not _HEAD.fullmatch(update["head"]):
        why.append(f"{SELF_UPDATE}.head: must be the full 40-character sha of the approved head commit")
    if not isinstance(update["version"], str) or not _VERSION.fullmatch(update["version"]):
        why.append(f"{SELF_UPDATE}.version: must be the version the PR installs, like 0.4.7")
    if ask.get("reversible") != "no":
        why.append("reversible: a self-update is not reversible (the merge stays on main); write no")
    linked = pull_request(ask.get("link"))
    if linked is None or linked[1] != str(pr):
        why.append(f"link: a self-update links its pull request, https://github.com/<owner>/<repo>/pull/{pr}")
    if SELF_UPDATE_KEY not in keys:
        why.append(f"choices: a self-update has the choice key {SELF_UPDATE_KEY}")
    return why


def is_ev_repo(repo: Path | None) -> bool:
    """True when the repo is EV itself: its `.claude-plugin/plugin.json` has the name `ev`."""
    return repo is not None and ev.manifest(repo).get("name") == "ev"


def pull_request(link) -> tuple[str, str] | None:
    """(owner/repo, the PR number as text) of a GitHub pull request link; None for any other link."""
    hit = _PR_LINK.fullmatch(str(link or ""))
    return (hit["repo"], hit["pr"]) if hit else None


def _git_config(repo: Path) -> str:
    """The text of the repo's git config; "" when it cannot be read. A work tree's `.git` is a file that names its
    git folder, whose `commondir` names the shared one. Read as a file: `prepare` runs under the state-dir lock,
    which is never held while a command runs."""
    folder = Path(repo) / ".git"
    try:
        if folder.is_file():
            folder = Path(repo) / folder.read_text(encoding="utf-8").strip().removeprefix("gitdir: ")
            folder = folder / (folder / "commondir").read_text(encoding="utf-8").strip()
        return (folder / "config").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""


def origin_repo(repo: Path) -> str:
    """The GitHub owner/repo of the repo's `origin` remote; "" when there is none, more than one url, or a url that
    is not on github.com."""
    section, urls = "", []
    for line in _git_config(repo).splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
        elif section == '[remote "origin"]' and line.partition("=")[0].strip() == "url":
            urls.append(line.partition("=")[2].strip())
    hit = _ORIGIN.fullmatch(urls[0]) if len(urls) == 1 else None
    return hit["repo"] if hit else ""


def _ev_repo_refusals(ask: dict, repo: Path | None) -> list[str]:
    """The refusals of a self-update ask against its project's repo: the repo is EV, and the linked pull request
    is in the GitHub repo of its `origin`. An origin that cannot be read refuses."""
    if not is_ev_repo(repo):
        return [f"{SELF_UPDATE}: the project's repo is not EV (its .claude-plugin/plugin.json names no ev); "
                "only EV's own project may ask to update EV"]
    origin = origin_repo(repo)
    if not origin:
        return ["link: cannot tell EV's GitHub repo (no origin remote on github.com); a self-update needs it"]
    if pull_request(ask["link"])[0].lower() != origin.lower():  # GitHub names ignore case
        return [f"link: the pull request is not in EV's own repo, {origin}"]
    return []


def refusals(ask: dict) -> list[str]:
    """Every reason to refuse this ask. An empty list means the ask can be written."""
    if not isinstance(ask, dict):
        return ["ask: must be an object"]
    blocked = _blocked()
    if ask.get("kind") == QUESTION:
        return _question_refusals(ask, blocked)
    why = []
    if ask.get("free_text"):
        why.append("free_text: only a question takes a free-text answer")
    for field in ("ask", "question", "answer_so_far", "sure"):
        if not str(ask.get(field, "")).strip():
            why.append(f"no {field}")
    if ask.get("sure") and ask["sure"] not in SURE:
        why.append("sure is not strong, moderate or weak")
    for field in ("project", "why_now", "reversible", "touches", "by"):
        if not str(ask.get(field, "")).strip():
            why.append(f"no {field}")
    kind = ask.get("kind")
    if kind not in KINDS:
        why.append("kind is not one of: " + ", ".join(KINDS))
    if ask.get("level") not in LEVELS:
        why.append("level is not planned or interrupt")
    choices = ask.get("choices") if isinstance(ask.get("choices"), list) else []
    keys = [str(c.get("key", "")) for c in choices if isinstance(c, dict)]
    if not keys or len(keys) != len(choices) or len(set(keys)) != len(keys) or "" in keys:
        why.append("the choices need one key each")
    for n, choice in enumerate(choices):
        if not isinstance(choice, dict):
            continue
        name = choice.get("key", "?")
        if name in EV_KEYS and ask.get("by") != "runner":
            why.append(f"choices[{n}].key: {name} is EV's own key (it closes the project; only EV's asks use "
                       f"{' and '.join(EV_KEYS)}); name the choice another way")
        if not str(choice.get("text", "")).strip() or not str(choice.get("consequence", "")).strip():
            why.append(f"choice {name}: no text or no consequence")
        usd = choice.get("usd")
        number = isinstance(usd, (int, float)) and not isinstance(usd, bool) and math.isfinite(usd) and usd >= 0
        if not number and not (usd == NOT_KNOWN and str(choice.get("note", "")).strip()):
            why.append(f"choice {name}: no cost (a dollar number, or \"{NOT_KNOWN}\" with a note)")
    if kind == INTAKE:
        why += _intake_refusals(ask, keys)
    else:
        if ask.get("project") == INTAKE:
            why.append(f"project: {INTAKE} is only for kind intake or question")
        why += _pick_refusals(ask, keys)
    why += _rests_refusals(ask, 0 if kind == INTAKE else 1, blocked)
    for field in ("demo", "link"):
        if field in ask and bad_link(ask[field], blocked):
            why.append(f"{field}: the link is not http(s) or a local path outside the blocked folders")
    if SELF_UPDATE in ask:
        why += _self_update_refusals(ask, keys)
    return why


def prepare(ask: dict, repo: Path | None) -> tuple[dict | None, list[str]]:
    """The row to write (cited lines copied, hashes stored), or the reasons to refuse.
    An incoming id, at, replaces, usd, copied or sha256 is never kept."""
    why = refusals(ask)
    if why:
        return None, why
    if SELF_UPDATE in ask:
        why = _ev_repo_refusals(ask, repo)
        if why:
            return None, why
    row = {k: v for k, v in ask.items() if k not in UNTRUSTED and k != "usd"}
    if row.get("pick"):
        row["usd"] = next(c for c in row["choices"] if c["key"] == row["pick"]).get("usd")
    row["rests_on"] = [{k: v for k, v in item.items() if k not in ("copied", "sha256")} for item in row["rests_on"]]
    blocked = _blocked()
    for number, item in enumerate(row["rests_on"], 1):
        if item["type"] != "claim":
            continue
        if repo is None:
            return None, [f"project: no repo in config for {row['project']}"]
        copied = read_cited(repo, item.get("path", ""), item.get("lines", ""), blocked)
        if copied is None:
            return None, [f"rests_on {number}: cannot read {item.get('path')}:{item.get('lines')} inside the repo"]
        item["copied"], item["sha256"] = copied, digest(copied)
    return row, []


def _refused(why: list[str]) -> tuple[int, dict]:
    return 400, {"error": "Refused, nothing was written: " + "; ".join(why), "problems": why}


def _question_cap(ask: dict, replaces: str) -> tuple[int, dict] | None:
    """The refusal of a question over the cap of live questions, or None. The caller holds the lock. A scope
    question counts only against the one live scope question of its project, never against MAX_LIVE_QUESTIONS."""
    found, decisions, bad = rows.read_all()
    if bad:
        return 503, {"error": "Cannot tell what is live: " + "; ".join(f"{b['file']} line {b['line']}" for b in bad)}
    live = [a for a in rows.live_asks(found, decisions) if a.get("kind") == QUESTION and a["id"] != replaces]
    if ask["project"] == INTAKE:
        same = [a for a in live if a.get("project") == INTAKE and a.get("item_id") == ask.get("item_id")]
        if len(same) >= MAX_ITEM_QUESTIONS:
            why = (f"item_id: {ask.get('item_id')} already has a live question ({same[0]['id']}); an item that is "
                   "not accepted has one question at a time")
            return 409, {"error": "Refused, nothing was written: " + why, "problems": [why]}
        return None
    scope = ask.get("scope") is True
    same = [a for a in live if a.get("project") == ask["project"] and (a.get("scope") is True) == scope]
    if scope and len(same) >= MAX_LIVE_SCOPE:
        why = (f"scope: project {ask['project']} already has a live scope question ({same[0]['id']}); a project "
               "has one scope question at a time")
        return 409, {"error": "Refused, nothing was written: " + why, "problems": [why]}
    if len(same) >= MAX_LIVE_QUESTIONS:
        why = (f"project: {ask['project']} already has {len(same)} live questions ("
               + ", ".join(a["id"] for a in same) + f"); the limit is {MAX_LIVE_QUESTIONS}. Wait for a reply, "
               "then ask again")
        return 409, {"error": "Refused, nothing was written: " + why, "problems": [why]}
    return None


def add(ask: dict, replaces: str = "") -> tuple[int, dict]:
    """Check the ask, copy its cited lines from its project's repo, append it. Returns (status, row or refusal)."""
    why = refusals(ask)
    if why:
        return _refused(why)
    with rows.locked():
        if ask["kind"] == QUESTION:
            over = _question_cap(ask, replaces)
            if over is not None:
                return over
        row, why = prepare(ask, project_repo(ask["project"]))
        if row is None:
            return _refused(why)
        return rows.add_ask(row, replaces)


def add_once(ask: dict) -> tuple[int, dict]:
    """Add the ask, unless a live ask with the same project and kind exists: then (200, that row), nothing written."""
    with rows.locked():
        asks, decisions, bad = rows.read_all()
        if bad:
            return 503, {"error": "Cannot tell what is live: " + "; ".join(f"{b['file']} line {b['line']}" for b in bad)}
        if isinstance(ask, dict):
            for live in rows.live_asks(asks, decisions):
                if live.get("project") == ask.get("project") and live.get("kind") == ask.get("kind"):
                    return 200, live
        return add(ask)


def runner_ask(project: str, kind: str, ask: str, why_now: str, question: str = "",
               choices: list[dict] | None = None, level: str = "interrupt") -> dict:
    """A valid ask raised by the runner: no pick, one open item, choices continue and stop at $0 by default."""
    if choices is None:
        choices = [
            {"key": "continue", "text": "Continue.", "consequence": "The project goes on.", "usd": 0},
            {"key": "stop", "text": "Stop.", "consequence": "The project stops.", "usd": 0},
        ]
    return {
        "project": project, "kind": kind, "level": level, "ask": ask, "why_now": why_now,
        "question": question or ask, "answer_so_far": "Not known.", "sure": "weak",
        "reversible": "yes", "touches": "local", "choices": [dict(c) for c in choices],
        "pick": "", "pick_by": "none",
        "rests_on": [{"type": "open", "text": why_now}],
        "by": "runner",
    }


def question_ask(project: str, question: str, why: str, by: str, item_id: str = "") -> dict:
    """An ask of kind `question`: one free-text follow-up question to the requester. `item_id` ties a question
    of the project `intake` to its item."""
    ask = {"project": project, "kind": QUESTION, "level": "planned", "ask": str(question or "").strip(),
           "why_now": str(why or "").strip(), "free_text": True, "choices": [], "pick": "", "pick_by": "none",
           "rests_on": [], "by": by}
    if item_id:
        ask["item_id"] = item_id
    return ask


def check() -> list[str]:
    """Every problem found: bad lines of both ask files, and each claim of a live ask whose source changed."""
    asks, decisions, bad = rows.read_all()
    problems = [f"bad line: {b['file']} line {b['line']} ({b['why']})" for b in bad]
    for ask in rows.live_asks(asks, decisions):
        claims = [(n, i) for n, i in enumerate(ask.get("rests_on") or [], 1)
                  if isinstance(i, dict) and i.get("type") == "claim"]
        if not claims:
            continue
        repo = project_repo(ask.get("project", ""))
        if repo is None:
            problems.append(f"project: no repo in config for {ask.get('project')} (ask {ask['id']})")
            continue
        for number, item in claims:
            if source_changed(repo, item):
                problems.append(f"source changed since written: {ask['id']} item {number}, "
                                f"{item.get('path')}:{item.get('lines')}")
    return problems
