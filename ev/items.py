"""Items, projects, findings, chat and feedback: their row shapes and their writers.

add_item_with_intake  an item row and its intake ask, under one lock; one per gate + ref.
                      Every gate uses it: a channel, `manual` (the owner's command) and `claude` (a Claude
                      session through the MCP server; pull only: no post, no reply reading).
open_talk             the project row of an item in state `talk` (before acceptance): the item's main agent may
                      talk in the thread, read only; no repo, no budget, no work yet.
accept                an accepted intake ask becomes a project row (or moves the talk row on) and its grant row,
                      under one lock.
grant_problem         why a grant of the agent is refused (not a finite number above 0), or "".
set_project           appends the latest project row merged with new fields (latest row wins).
add_finding           one result of a project, with its source.
add_chat, set_chat    chat rows of one project (latest row per id wins); one per via + ref.
thread_reply          the newest thread message EV read from the owner or a collaborator with this ref and via.
reply_time            when a thread reply was written: the channel's `sent_at`, else the time EV stored it.
add_feedback          a reply by someone who is not the owner; one per gate + ref.
change_collaborator   add or remove a collaborator of a project (design section 21): only as the effect of a thread
                      message EV read; an add from the owner or a collaborator, a removal only from the owner.
add_event             one row of events.jsonl: what happened to an item, on which surface. The one writer.
raise_ask, end_ask    asks.add and rows.end_ask, each with its event, under one lock.
close_project         a project closes (done or stopped): its event, its state row, its live asks withdrawn.
split_table           a finding's text as (its claim, its table).
latest_claim          (the first sentence of the claim of a project's latest finding, its sure), or ("", "").
so_far                what a close says the project has: " Answer so far: <claim>." and " Last file sent: <name>.".
restart               the owner restarts a done or stopped project: same id, thread, session and findings.
now_state             where an item stands, as the words of the state line of a post.
set_item              appends the latest item row merged with new fields (latest row wins).

Surfaces. An item has an origin surface: the page (a manual item), a channel thread (the gate's name, such
as `slack:<channel>`) or a Claude session (`claude`). An event names the surface it came from; the runner
tells the other surfaces of the item, once each. `agent` and `runner` are sources that are no surface.

Each multi-row step writes its rows in an order that a re-run repairs: a step killed between two rows
writes the missing row when it is called again, and never writes a row twice.
"""
import hmac
import logging
import math
import re
import secrets
import uuid
from pathlib import Path, PurePath

from ev import asks, config, paths, rows, spend, titles

log = logging.getLogger("ev.items")

ITEM_NEED = ("id", "gate", "ref", "text", "at")
PROJECT_NEED = ("id", "state", "at")
FINDING_NEED = ("project", "text", "sure", "source", "by", "at")
FEEDBACK_NEED = ("text", "gate", "at")
STATES = ("talk", "start", "run", "done", "stopped")
CARE = ("", "compact", "regain")
FIXED = ("id", "session_id", "token")
CHAT_FROM = ("owner", "collaborator", "pi")
# Who may steer a project in its thread (design section 21): the owner, and the project's collaborators.
STEER_FROM = ("owner", "collaborator")
CHAT_STATES = ("queued", "delivered", "answered")
MANUAL = "manual"
CLAUDE = "claude"
GATE_SAYS = {CLAUDE: "a Claude session"}
MAX_ITEM_TEXT = 4000
MAX_REQUEST_QUESTION = 2000
MAX_REQUEST_WHY = 4000
GATE_TEXT = {CLAUDE: MAX_REQUEST_QUESTION + MAX_REQUEST_WHY + 16}
MAX_QUESTION = 200
MAX_FINDING = 600
# A finding that holds a Markdown table keeps its lines and may be this long (design 3.3, T6).
MAX_FINDING_TABLE = 1500
MAX_CHAT = 8000
EVENT_NEED = ("id", "kind", "text", "surface", "at")
EVENT_KINDS = ("accepted", "dropped", "question", "answered", "ask", "finding", "step", "chat", "stopped", "done",
               "collaborator", "paused", "resumed", "checkpoint", "restarted", "file", "self_update")
MAX_EVENT_TEXT = 200
MIN_NAMED = 12  # an event text names its object only when at least this many characters are left for it
FILE_SENT = "The agent sent a file: "  # a `file` event's text starts so; the file's name and "." follow
ANSWER_SO_FAR = " Answer so far: "  # so_far's parts; runner.close_post moves them when findings are listed
LAST_FILE = " Last file sent: "
MAX_NAME = 60
PAGE = "page"
AGENT = "agent"
RUNNER = "runner"
SURFACE_NAMES = {PAGE: "Page", CLAUDE: "Claude", AGENT: "Agent", RUNNER: "EV", "cli": "Command"}
NOW = ("waits for acceptance", "running", "waits for a decision", "waits for a reply", "done", "stopped")
CHAT_MIRROR = "The owner and the agent talked on the page."
FINDING_REF = "finding:"
TALK = "talk"
# A Slack user id, as in a mention `<@U08PE0KQJKX>`.
USER_ID = re.compile(r"[UW][A-Z0-9]{2,30}")
CLOSED = ("done", "stopped")
RESTARTED = "The owner restarted the project."
# The answer key of the runner's close ask (design 3.1, C2): only the owner's answer with it closes the project.
CLOSE_KEY = "close_project"
# A table row line, then its delimiter line (`|---`, `| :--`): a GitHub Markdown table.
_TABLE = re.compile(r"^[ \t]*\|.*\n[ \t]*\|[ \t]*:?-+:?[ \t]*(?:\||$)", re.MULTILINE)


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _bad(bad: list[dict]) -> tuple[int, dict]:
    return 503, {"error": "Cannot read the state: " + "; ".join(f"{b['file']} line {b['line']}" for b in bad)}


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def _fold(found: list[dict], key: str = "id") -> list[dict]:
    """Latest row per key, in first-seen order."""
    return list(rows.latest(found, key).values())


def _read_items() -> tuple[list[dict], list[dict]]:
    found, bad = rows.read_rows(paths.items(), ITEM_NEED)
    return _fold(found), bad


def items() -> list:
    """The items, latest row per id, in first-seen order."""
    return _read_items()[0]


def item_by_ref(gate: str, ref: str) -> dict | None:
    """The item with this gate and ref, else None."""
    return next((i for i in items() if i.get("gate") == gate and i.get("ref") == ref), None)


def _first_sentence(text: str) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    return re.split(r"(?<=[.!?])\s", line, maxsplit=1)[0].strip()


def _next_ask_id(asks_rows: list[dict]) -> str:
    """The id rows.add_ask gives the next intake ask. Called under the lock."""
    stem = f"{asks.INTAKE}-{asks.INTAKE}-"
    used = [int(a["id"][len(stem):]) for a in asks_rows if a["id"].startswith(stem) and a["id"][len(stem):].isdigit()]
    return f"{stem}{max(used, default=0) + 1}"


def _intake_ask(item: dict, question: str, usd: float) -> dict:
    """The intake ask of one item (design section 9, Intake ask)."""
    return {
        "project": asks.INTAKE, "kind": asks.INTAKE, "level": "planned", "ask": "Start this research?",
        "why_now": f"A new request came in through {GATE_SAYS.get(item['gate'], item['gate'])}.",
        "question": (_text(question) or _first_sentence(item["text"]) or item["text"])[:MAX_QUESTION],
        "answer_so_far": "Not started.", "sure": "weak", "reversible": "yes", "touches": "local",
        "choices": [
            {"key": "accept", "text": "Start it.", "consequence": "A PI starts with this budget.", "usd": usd},
            {"key": "drop", "text": "Do not start it.", "consequence": "Nothing runs.", "usd": 0},
        ],
        "pick": "", "pick_by": "none", "rests_on": [],
        "request": {"text": item["text"], "author": item["author"], "author_id": item["author_id"],
                    "link": item["link"], **({"repo": PurePath(item["repo"]).name} if item.get("repo") else {})},
        "item_id": item["id"], "by": "runner",
    }


def _write_intake(item: dict, question: str, usd: float, announce: bool = False) -> tuple[int, dict]:
    """Write the intake ask of an item row that exists; with `announce`, also its event (kind `ask`, from the
    runner, so that the item's own thread is told). Fixes the item's ask_id when it differs. Under the lock."""
    status, row = asks.add(_intake_ask(item, question, usd))
    if status == 200 and row["id"] != item.get("ask_id"):
        rows.append(paths.items(), {**item, "ask_id": row["id"], "at": rows.now()})
    if status == 200 and announce:
        add_event(item["id"], "", "ask", f"A new request waits for acceptance: {row['id']}.", RUNNER, row["id"])
    return status, row


def add_item_with_intake(item: dict, question: str = "", budget_usd=None,
                         announce: bool = False) -> tuple[int, dict]:
    """Append an item and its intake ask under one lock. A second call for the same gate + ref is 409 with the
    first ask's id; when the item row exists with no intake ask, the ask is written and returned with 200.
    An item may name a `repo`: the page offers it first, and accept uses it when the answer names none.
    `announce` (the runner, for an item of a channel) also writes the intake ask's event under the same lock,
    so that the fan-out asks it in the item's thread. A gate with no thread (manual, claude) does not."""
    if not isinstance(item, dict):
        return 400, {"error": "item: must be an object."}
    gate, ref = _text(item.get("gate")), _text(item.get("ref"))
    text = _text(item.get("text"))[:GATE_TEXT.get(gate, MAX_ITEM_TEXT)].strip()
    if not text:
        return 400, {"error": "text: an item needs a text."}
    if not gate:
        return 400, {"error": "gate: an item needs a gate."}
    if not ref and gate != MANUAL:
        return 400, {"error": "ref: an item needs the gate's own id."}
    if budget_usd is not None and not _number(budget_usd):
        return 400, {"error": "budget_usd: must be a number of 0 or more."}
    for field in ("author_id", "author", "link"):
        if not isinstance(item.get(field, ""), str):
            return 400, {"error": f"{field}: must be a string."}
    if not isinstance(item.get("repo", ""), str):
        return 400, {"error": "repo: must be a string."}
    try:
        cfg = config.load()
    except ValueError as error:
        return 503, {"error": str(error)}
    usd = budget_usd if budget_usd is not None else cfg["budget_default_usd"]
    with rows.locked():
        known, bad = _read_items()
        asks_rows, _, bad_asks = rows.read_all()
        if bad or bad_asks:
            return _bad(bad + bad_asks)
        if not ref:
            used = [int(i["ref"][len(MANUAL) + 1:]) for i in known
                    if i["gate"] == MANUAL and re.fullmatch(rf"{MANUAL}-\d+", i["ref"])]
            ref = f"{MANUAL}-{max(used, default=0) + 1}"
        first = next((i for i in known if i["gate"] == gate and i["ref"] == ref), None)
        if first is not None:
            ask = next((a for a in asks_rows if a.get("kind") == asks.INTAKE and a.get("item_id") == first["id"]), None)
            if ask is not None:
                return 409, {"error": f"An item with gate {gate} and ref {ref} exists. Nothing was written.",
                             "ask_id": ask["id"]}
            return _write_intake(first, question, usd, announce)
        used = [int(i["id"][5:]) for i in known if re.fullmatch(r"item-\d+", i["id"])]
        row = {"id": f"item-{max(used, default=0) + 1}", "gate": gate, "ref": ref,
               "author_id": item.get("author_id", ""), "author": item.get("author", ""), "text": text,
               "link": item.get("link", ""), "ask_id": _next_ask_id(asks_rows)}
        if item.get("repo"):
            row["repo"] = item["repo"]
        why = asks.refusals(_intake_ask(row, question, usd))
        if why:
            return 400, {"error": "Refused, nothing was written: " + "; ".join(why), "problems": why}
        row["at"] = rows.now()
        rows.append(paths.items(), row)
        return _write_intake(row, question, usd, announce)


def resolve_repo(cfg: dict, repo: str) -> tuple[Path | None, str]:
    """The repo a project runs in: the given one if it is in config repos; when none is given, the only one."""
    configured = [r for r in cfg.get("repos", []) if isinstance(r, str) and r]
    repo = _text(repo)
    if repo:
        target = Path(repo).resolve()
        for entry in configured:
            if Path(entry).resolve() == target:
                return Path(entry), ""
        return None, f"repo: {repo} is not in config repos."
    if len(configured) == 1:
        return Path(configured[0]), ""
    if not configured:
        return None, "repo: config has no repo."
    return None, "repo: config has more than one repo and the answer names none."


def _grant(project: str, ask: dict, answer: dict) -> tuple[int, dict]:
    """The grant row of an accepted intake: the answer's budget_usd, else the accept choice's usd."""
    usd = answer.get("budget_usd")
    if not _number(usd):
        usd = next((c.get("usd") for c in ask.get("choices", []) if c.get("key") == "accept"), None)
    return spend.add({"project": project, "type": "grant", "usd": usd, "source": f"intake {ask['id']}",
                      "by": "owner"})


def _has_grant(ask_id: str) -> bool:
    found, _ = rows.read_rows(paths.spend(), ("type", "source"))
    return any(r["type"] == "grant" and r["source"] == f"intake {ask_id}" for r in found)


def _keeps_talk_session(project: dict, repo: Path | None) -> bool:
    """True when the work may resume the talk session of a talk project: a turn of it ended ok and it ran in the
    repo the work runs in."""
    talk = project.get("talk_session_id", "")
    if not repo or not talk or not _talked(talk):
        return False
    return Path(project.get("talk_repo", "")).resolve() == Path(repo).resolve()


def _start_fields(repo: Path | None, why: str, title: str) -> dict:
    """The fields an accept sets on a project row: its repo, state (stopped with the error when the repo cannot
    be resolved), title when there is one, and the time."""
    return {"repo": str(repo) if repo else "", **({"title": title} if title else {}),
            "state": "start" if repo else "stopped", "error": why, "at": rows.now()}


def accept(ask: dict, answer: dict, cfg: dict) -> tuple[int, dict]:
    """An intake ask answered accept: the project row (state start, a new session id), then its grant row.
    Under one lock. A talk project of the item moves on to start (it keeps the talk session when the work can
    resume it). Any other project of the item: (200, it), with only a missing grant written.
    When the repo cannot be resolved, the project is written stopped with the error and no grant."""
    if not isinstance(ask, dict) or ask.get("kind") != asks.INTAKE:
        return 400, {"error": "kind: only an intake ask can be accepted."}
    if not isinstance(answer, dict) or answer.get("ask_id") != ask.get("id"):
        return 400, {"error": "ask_id: the answer is not of this ask."}
    if answer.get("end") != "answer" or answer.get("key") != "accept":
        return 400, {"error": "key: the answer is not accept."}
    item_id = _text(ask.get("item_id"))
    if not item_id:
        return 400, {"error": "item_id: the intake ask names no item."}
    with rows.locked():
        found, bad = rows.read_rows(paths.projects(), PROJECT_NEED)
        if bad:
            return _bad(bad)
        known = _fold(found)
        project = next((p for p in known if p.get("item_id") == item_id), None)
        item = next((i for i in items() if i["id"] == item_id), {})
        title = answer.get("title") or (project or {}).get("title") or ""
        repo, why = resolve_repo(cfg, answer.get("repo") or item.get("repo", ""))
        if project is not None and project.get("state") == TALK:
            session_id = project["talk_session_id"] if _keeps_talk_session(project, repo) else str(uuid.uuid4())
            project = {**project, **_start_fields(repo, why, title), "session_id": session_id}
            rows.append(paths.projects(), project)
        elif project is None:
            used = [int(p["id"][1:]) for p in known if re.fullmatch(r"p\d+", p["id"])]
            project = {
                "id": f"p{max(used, default=0) + 1}", "item_id": item_id, "ask_id": ask["id"],
                "question": item.get("question") or ask.get("question", ""), "session_id": str(uuid.uuid4()),
                "token": secrets.token_hex(16), "care": "", "gate": item.get("gate", ""),
                "thread": item.get("ref", ""), **_start_fields(repo, why, title),
            }
            rows.append(paths.projects(), project)
        if project.get("state") != "stopped" and not project.get("error") and not _has_grant(ask["id"]):
            status, body = _grant(project["id"], ask, answer)
            if status != 200:
                return status, body
        return 200, project


def _talked(session_id: str) -> bool:
    """True when a turn of this session ended ok: the CLI has the session, so the work may resume it."""
    merged = rows.merged_turns(rows.read_rows(paths.turns())[0])
    return any(t.get("session_id") == session_id and t.get("ok") is True for t in merged.values())


def talk_repo(cfg: dict, item: dict) -> str:
    """The folder a talk session runs in: the item's repo when it is in config repos, else the first one."""
    repo, _why = resolve_repo(cfg, item.get("repo", "")) if item.get("repo") else (None, "")
    configured = [r for r in cfg.get("repos", []) if isinstance(r, str) and r]
    return str(repo) if repo else (configured[0] if configured else "")


def open_talk(item_id: str, cfg: dict) -> tuple[int, dict]:
    """The project row of an item in state `talk`, written once (owner ruling 2026-12-03: the main agent
    handles the replies and conversations). It has a talk session (in `talk_repo`, read only), a token, no
    work session, no repo, no grant. Refused for an item whose intake ask ended or that has no thread. An item
    that already has a project: (200, it)."""
    with rows.locked():
        found, bad = rows.read_rows(paths.projects(), PROJECT_NEED)
        all_asks, decisions, bad_asks = rows.read_all()
        if bad or bad_asks:
            return _bad(bad + bad_asks)
        known = _fold(found)
        project = next((p for p in known if p.get("item_id") == item_id), None)
        if project is not None:
            return 200, project
        item = next((i for i in items() if i["id"] == item_id), None)
        if item is None or item.get("gate") in (MANUAL, CLAUDE) or not item.get("ask_id"):
            return 400, {"error": "item: only an item of a channel thread can talk."}
        if any(d["ask_id"] == item["ask_id"] for d in decisions):
            return 409, {"error": "item: its intake ask ended; nobody talks about it any more."}
        where = talk_repo(cfg, item)
        if not where:
            return 400, {"error": "repos: config has no repo to read."}
        ask = next((a for a in all_asks if a["id"] == item["ask_id"]), {})
        used = [int(p["id"][1:]) for p in known if re.fullmatch(r"p\d+", p["id"])]
        project = {"id": f"p{max(used, default=0) + 1}", "item_id": item_id, "ask_id": item["ask_id"], "repo": "",
                   "talk_repo": where, "talk_session_id": str(uuid.uuid4()), "session_id": "",
                   "question": item.get("question") or ask.get("question", ""), "token": secrets.token_hex(16),
                   "state": TALK, "care": "", "gate": item.get("gate", ""), "thread": item.get("ref", ""),
                   "error": "", "at": rows.now()}
        rows.append(paths.projects(), project)
        return 200, project


def grant_problem(usd) -> str:
    """Why a grant the agent records would be refused: not a finite number above 0. "" when it fits. There is
    no cap (owner 2026-12-17: any budget the owner signs off); only the owner's reply grants (the callers check)."""
    if not _number(usd) or usd <= 0:
        return "budget: must be a number above 0."
    return ""


def budget_grant(project: str, usd) -> tuple[int, dict]:
    """The grant row of the owner's answer to a `budget` ask: by the owner, source `owner said`. The one writer
    of that grant, for the page and for `ev pi answer --budget` (owner ruling 2026-12-03, review call 8: "yes").
    The agent's path checks `grant_problem` first; the page's grant is the owner's own input and is not capped."""
    return spend.add({"project": project, "type": "grant", "usd": usd, "source": spend.OWNER_SAID, "by": "owner"})


def choice(ask: dict, key: str) -> dict:
    """The choice of the ask with this key; {} when there is none (or the row is bad)."""
    return next((c for c in ask.get("choices", []) if isinstance(c, dict) and c.get("key") == key), {})


def budget_choice_usd(ask: dict, key: str):
    """The grant a page answer to a `budget` ask gives: the usd of the chosen choice when it is a number above 0;
    else None (no grant)."""
    if not isinstance(ask, dict) or ask.get("kind") != "budget":
        return None
    usd = choice(ask, key).get("usd")
    return usd if _number(usd) and usd > 0 else None


def projects() -> dict:
    """{id: the latest project row}. Bad lines are skipped here; see bad_lines()."""
    found, _ = rows.read_rows(paths.projects(), PROJECT_NEED)
    return rows.latest(found, "id")


def set_project(id: str, /, **fields) -> dict | None:
    """Append the latest row of a project merged with the fields. None for an unknown id."""
    for name in FIXED:
        if name in fields:
            raise ValueError(f"{name}: a project's {name} never changes.")
    if "state" in fields and fields["state"] not in STATES:
        raise ValueError(f"state: {fields['state']!r} is not on the list ({', '.join(STATES)}).")
    if "care" in fields and fields["care"] not in CARE:
        raise ValueError(f"care: {fields['care']!r} is not on the list (empty, compact, regain).")
    with rows.locked():
        current = projects().get(id)
        if current is None:
            return None
        row = {**current, **fields, "at": rows.now()}
        rows.append(paths.projects(), row)
        return row


def project_by_token(project: str, token: str) -> dict | None:
    """The project row when the token is its token (constant-time compare); else None."""
    if not isinstance(token, str) or not token:
        return None
    row = projects().get(project)
    if row is None or not isinstance(row.get("token"), str):
        return None
    return row if hmac.compare_digest(row["token"].encode(), token.encode()) else None


def _has_table(text: str) -> bool:
    """True when the text holds a Markdown table: a line that starts with `|`, then a delimiter line `|---|`."""
    return bool(_TABLE.search(str(text or "")))


def split_table(text: str) -> tuple[str, str]:
    """A finding's text as (its claim, its Markdown table and what follows); (the whole text, "") without a table."""
    text = str(text or "").strip()
    table = _TABLE.search(text)
    return (text[:table.start()], text[table.start():]) if table else (text, "")


def finding_cap(text: str) -> int:
    """The length cap of a finding's text: MAX_FINDING_TABLE when it holds a table, else MAX_FINDING."""
    return MAX_FINDING_TABLE if _has_table(text) else MAX_FINDING


def add_finding(project: str, text: str, sure: str, source: str, by: str) -> tuple[int, dict]:
    """Append one finding of a project, and its event with the ref `finding:<n>` (n: its place among the
    project's findings, from 1), so that a close post can name the findings of a step. Returns (status, row
    or refusal)."""
    text = _text(text)
    text = text[:finding_cap(text)].strip()
    if not text:
        return 400, {"error": "text: a finding needs a text."}
    if sure not in asks.SURE:
        return 400, {"error": f"sure: {sure!r} is not on the list ({', '.join(asks.SURE)})."}
    if not _text(source):
        return 400, {"error": "source: a finding needs a source."}
    if not _text(by):
        return 400, {"error": "by: a finding needs a by."}
    with rows.locked():
        if project not in projects():
            return 400, {"error": f"project: no project with the id {project!r}."}
        row = {"project": project, "text": text, "sure": sure, "source": _text(source), "by": _text(by),
               "at": rows.now()}
        count = len([f for f in findings() if f.get("project") == project])
        rows.append(paths.findings(), row)
        add_event("", project, "finding", f"A finding was recorded (sure: {sure}).",
                  AGENT if row["by"] == "pi" else "cli", f"{FINDING_REF}{count + 1}")
        return 200, row


PICK_NEED = ("ask_id", "at")
CHECKPOINT_NEED = ("ask_id", "at")


def _first_per_ask(path) -> dict:
    """{ask_id: the first row of that ask} of a once-per-ask file."""
    out: dict = {}
    for row in rows.read_rows(path, PICK_NEED)[0]:
        out.setdefault(row["ask_id"], row)
    return out


def picks() -> dict:
    """{ask_id: the proxy's pick row}: the first row per ask (the floor writes one row per ask)."""
    return _first_per_ask(paths.picks())


def checkpoints() -> dict:
    """{ask_id: the checkpoint review row}: the first row per ask (checkpoint.run writes one row per ask)."""
    return _first_per_ask(paths.checkpoints())


def findings() -> list:
    """The findings, in order."""
    return rows.read_rows(paths.findings(), FINDING_NEED)[0]


def add_chat(project: str, frm: str, text: str, reply_to: str = "", via: str = "", ref: str = "",
             sent_at: float | None = None, author_id: str = "", author: str = "",
             files: list | None = None, answered: bool = False) -> dict:
    """Append one chat message. An owner or collaborator message starts queued (`answered`: it starts answered, a
    record that no agent gets, such as the reason the owner gave with a close word); a PI message is answered. A
    collaborator's message (design section 21) carries its `author_id` and `author`, so the agent sees who wrote it.
    `via` is the surface the message came from (the page, or a gate's name); a PI reply carries the surface
    of the messages it answers when they all came from one. An owner reply from a thread keeps its `ref` (the
    channel's id of the reply: what `ev pi begin|answer --reply` names) and `sent_at` (when it was written,
    epoch seconds, when the channel knows it). `files`: the thread files EV saved for it, as {path, name, size}
    (design 3.5, F2). A second message with the same non-empty via + ref is not written: the first comes back
    (latest row). A bad argument raises ValueError naming the field."""
    if frm not in CHAT_FROM:
        raise ValueError(f"frm: {frm!r} is not owner, collaborator or pi.")
    if frm == "collaborator" and not _text(author_id):
        raise ValueError("author_id: a collaborator's message names its author.")
    text = _text(text)[:MAX_CHAT].strip()
    if not text:
        raise ValueError("text: a chat message needs a text.")
    if not isinstance(reply_to, str):
        raise ValueError("reply_to: must be a string.")
    if not isinstance(via, str):
        raise ValueError("via: must be a string.")
    with rows.locked():
        if project not in projects():
            raise ValueError(f"project: no project with the id {project!r}.")
        if via and ref:
            first = next((m for m in chat(project) if m.get("via") == via and m.get("ref") == str(ref)), None)
            if first is not None:
                return first
        row = {"id": secrets.token_hex(6), "from": frm, "text": text,
               "state": "queued" if frm in STEER_FROM and not answered else "answered", "reply_to": reply_to,
               "at": rows.now()}
        if frm == "collaborator":
            row["author_id"], row["author"] = _text(author_id), person_name(author)
        if via:
            row["via"] = via
        if ref:
            row["ref"] = str(ref)
        if isinstance(sent_at, (int, float)) and not isinstance(sent_at, bool) and math.isfinite(sent_at):
            row["sent_at"] = float(sent_at)
        if files:
            row["files"] = _files(files)
        rows.append(paths.chat(project), row)
        return row


def answer_chat(project: str, ids: list[str], text: str, via: str = "") -> dict:
    """The agent's answer to the owner's chat messages `ids`: one `pi` row (its `via` the surface of the messages
    when they all came from one, so a thread gets it), its event, then each message `answered`. The one writer of
    an answer: the runner (a turn's final text) and `ev pi reply` call it."""
    vias = {m.get("via") or PAGE for m in chat(project) if m["id"] in ids}
    via = via or (vias.pop() if len(vias) == 1 else PAGE)
    reply = add_chat(project, "pi", str(text or "").strip() or "(no reply text)", reply_to=ids[-1] if ids else "",
                     via=via)
    if via == PAGE:
        add_event("", project, "chat", CHAT_MIRROR, PAGE)
    else:
        add_event("", project, "chat", f"The agent answered a reply in {surface_name(via)}.", AGENT, reply["id"])
    for chat_id in ids:
        set_chat(project, chat_id, "answered")
    return reply


def set_chat(project: str, id: str, state: str) -> dict | None:
    """Append the latest row of a chat message with a new state. None for an unknown id."""
    if state not in CHAT_STATES:
        raise ValueError(f"state: {state!r} is not on the list ({', '.join(CHAT_STATES)}).")
    with rows.locked():
        current = rows.latest(rows.read_rows(paths.chat(project), ("id",))[0], "id").get(id)
        if current is None:
            return None
        row = {**current, "state": state, "at": rows.now()}
        rows.append(paths.chat(project), row)
        return row


def chat(project: str) -> list:
    """The chat of a project: latest row per id, in first-seen order."""
    return _fold(rows.read_rows(paths.chat(project), ("id",))[0])


def thread_reply(project: str, ref: str, via: str) -> dict | None:
    """The newest chat row of the project with this `ref` and `via` from the owner or a collaborator (STEER_FROM):
    a thread message EV read. None when there is none, or when `ref` or `via` is empty. The caller checks who
    wrote it."""
    if not ref or not via:
        return None
    found = [m for m in chat(project) if m.get("from") in STEER_FROM and m.get("ref") == ref and m.get("via") == via]
    return found[-1] if found else None


def reply_time(reply: dict) -> float | None:
    """When a thread reply was written, in epoch seconds: its `sent_at` (the channel's time) when that is a
    number, else the time EV stored it (`at`); None when neither can be read."""
    sent = reply.get("sent_at")
    if isinstance(sent, (int, float)) and not isinstance(sent, bool):
        return float(sent)
    return rows.epoch(reply.get("at"), None)


DESK_STATES = ("queued", "answered", "forwarded", "skipped")


def desk(project: str) -> list:
    """The front desk's messages of a project: latest row per id, in first-seen order."""
    return _fold(rows.read_rows(paths.desk(project), ("id",))[0])


def _files(files: list) -> list[dict]:
    """The saved thread files of a message as rows: {path, name, size} each."""
    return [{"path": str(f.get("path", "")), "name": str(f.get("name", "")), "size": f.get("size", 0)}
            for f in files if isinstance(f, dict)]


def add_desk(project: str, via: str, ref: str, author_id: str, author: str, owner: bool, text: str,
             sent_at: float | None = None, files: list | None = None) -> dict:
    """One thread message of an accepted project for its front desk, `queued`. `owner` is True only when the
    channel said the author is the gate's owner; `files` as in add_chat (forwarded with the message). A second
    message with the same via + ref is not written: the first comes back. A bad argument raises ValueError naming
    the field."""
    text = _text(text)[:MAX_CHAT].strip()
    if not text:
        raise ValueError("text: a message needs a text.")
    if not via or not ref:
        raise ValueError("via, ref: a desk message comes from a thread reply.")
    with rows.locked():
        if project not in projects():
            raise ValueError(f"project: no project {project!r} for a desk message.")
        first = next((m for m in desk(project) if m.get("via") == via and m.get("ref") == str(ref)), None)
        if first is not None:
            return first
        row = {"id": secrets.token_hex(6), "via": via, "ref": str(ref), "author_id": str(author_id or ""),
               "author": str(author or ""), "owner": owner is True, "text": text, "state": "queued", "at": rows.now()}
        if isinstance(sent_at, (int, float)) and not isinstance(sent_at, bool) and math.isfinite(sent_at):
            row["sent_at"] = float(sent_at)
        if files:
            row["files"] = _files(files)
        rows.append(paths.desk(project), row)
        return row


def set_desk(project: str, id: str, state: str) -> dict | None:
    """Append the latest row of a desk message with a new state. None for an unknown id."""
    if state not in DESK_STATES:
        raise ValueError(f"state: {state!r} is not on the list ({', '.join(DESK_STATES)}).")
    with rows.locked():
        current = next((m for m in desk(project) if m["id"] == id), None)
        if current is None:
            return None
        row = {**current, "state": state, "at": rows.now()}
        rows.append(paths.desk(project), row)
        return row


def desk_forward(project: str, ref: str) -> tuple[int, dict]:
    """The front desk forwards a thread message `ref` that steers to the PI: the owner's becomes an owner chat row
    of the project (the PI path), a collaborator's a collaborator chat row with its author (design section 21);
    the desk row is `forwarded`. Under one lock. Refused: a ref that is not a desk message of this project's
    thread, one that is neither the owner's nor a current collaborator's (only they steer), one already
    forwarded."""
    ref = _text(str(ref or ""))
    with rows.locked():
        row = projects().get(project)
        if row is None:
            return 400, {"error": f"project: no project with the id {project!r}."}
        found = next((m for m in desk(project) if ref and m.get("ref") == ref and m.get("via") == row.get("gate")),
                     None)
        if found is None:
            return 400, {"error": f"--reply: {ref!r} is not a message in this project's thread that EV has read."}
        collaborator = found.get("owner") is not True and found.get("author_id") in collaborators(row)
        if found.get("owner") is not True and not collaborator:
            return 403, {"error": f"--reply: {ref} is not the owner's message nor a collaborator's; only the owner "
                                  "and the project's collaborators can steer the research, so it cannot be "
                                  "forwarded."}
        if found.get("state") == "forwarded":
            return 409, {"error": f"--reply: {ref} was already forwarded."}
        add_chat(project, "collaborator" if collaborator else "owner", found["text"], via=found["via"],
                 ref=found["ref"], sent_at=found.get("sent_at"), author_id=found.get("author_id", ""),
                 author=found.get("author", ""), files=found.get("files") if isinstance(found.get("files"), list)
                 else None)
        set_desk(project, found["id"], "forwarded")
        return 200, found


def collaborators(row: dict | None) -> list[str]:
    """The Slack user ids of a project's collaborators (design section 21). A row written before 0.4.2 has no such
    field: no collaborator."""
    found = (row or {}).get("collaborators")
    return [c for c in found if isinstance(c, str) and c] if isinstance(found, list) else []


def known_name(user_id: str) -> str:
    """The display name EV last saw for a Slack user id (thread messages, feedback, chat), or ""."""
    names = [f.get("author") for f in feedback() if f.get("author_id") == user_id and f.get("author")]
    for project in projects():
        names += [m.get("author") for m in desk(project) + chat(project)
                  if m.get("author_id") == user_id and m.get("author")]
    return person_name(names[-1]) if names else ""


def _thread_message(row: dict, ref: str) -> dict | None:
    """The thread message `ref` of this project that EV read, as {author_id, author, owner}: a desk message, or a
    chat row of the owner or a collaborator. None when EV has no such message in this project's thread."""
    gate = row.get("gate")
    if not ref or not gate:
        return None
    for m in desk(row["id"]):
        if m.get("via") == gate and m.get("ref") == ref:
            return {"author_id": m.get("author_id", ""), "author": m.get("author", ""), "owner": m.get("owner") is True,
                    "text": m.get("text", "")}
    for m in chat(row["id"]):
        if m.get("via") == gate and m.get("ref") == ref and m.get("from") in STEER_FROM:
            return {"author_id": m.get("author_id", ""), "author": m.get("author", ""),
                    "owner": m.get("from") == "owner", "text": m.get("text", "")}
    return None


def change_collaborator(project: str, action: str, user_id: str, ref: str) -> tuple[int, dict]:
    """Add or remove a collaborator of a project (owner ruling 2026-12-03, "Option 1", and "Collaborators can add
    more collaborators"). Only as the effect of the thread message `ref` of this project that EV read and whose
    text mentions the person (`<@user_id>`): an add needs the owner's message or a current collaborator's, a
    removal the owner's. A project that is closed takes no change. A change writes the project row and one
    event (from the agent, so the thread gets one line); a change that changes nothing writes nothing. Under one
    lock. Returns (status, {"collaborators": [...], "changed": bool, "line": text}) or (status, {"error": ...})."""
    if action not in ("add", "remove"):
        return 400, {"error": f"action: {action!r} is not add or remove."}
    user_id, ref = _text(str(user_id or "")), _text(str(ref or ""))
    if not USER_ID.fullmatch(user_id):
        return 400, {"error": f"user: {user_id!r} is not a Slack user id (such as U08PE0KQJKX, from a mention "
                              "<@U...> in the message)."}
    with rows.locked():
        row = projects().get(project)
        if row is None:
            return 400, {"error": f"project: no project with the id {project!r}."}
        if row.get("state") in CLOSED:
            return 409, {"error": f"project: {project} is closed; its collaborators do not change."}
        message = _thread_message(row, ref)
        if message is None:
            return 400, {"error": f"--reply: {ref!r} is not a message in this project's thread that EV has read."}
        now = collaborators(row)
        if not message["owner"] and not (action == "add" and message["author_id"] in now):
            return 403, {"error": f"--reply: {ref} is not the owner's message"
                                  + (" nor a collaborator's" if action == "add" else "")
                                  + f"; only the owner {'or a collaborator ' if action == 'add' else ''}can "
                                  + ("add a collaborator." if action == "add" else "remove a collaborator.")}
        if not re.search(rf"<@{user_id}(\|[^>]*)?>", message["text"]):
            return 400, {"error": f"--reply: the message {ref} does not mention <@{user_id}>; ask for a mention of "
                                  "the person (type @ and their name)."}
        changed = (user_id not in now) if action == "add" else (user_id in now)
        new = (now + [user_id]) if action == "add" and changed else [c for c in now if c != user_id]
        name = known_name(user_id) or f"Slack user {user_id}"
        line = (f"{name} can now steer project {project}. The owner keeps the budget and the close." if action == "add"
                else f"{name} can no longer steer project {project}.")
        if changed:
            set_project(project, collaborators=new)
            add_event("", project, "collaborator", line, AGENT, f"collaborator:{action}:{user_id}:{ref}")
        return 200, {"collaborators": new, "changed": changed, "line": line}


def add_feedback(author_id: str, author: str, text: str, gate: str, ask_id: str = "", project: str = "",
                 ref: str = "") -> dict:
    """Append one feedback row. A second row with the same non-empty gate + ref is not written: the first
    comes back. An empty text raises ValueError."""
    text = _text(text)
    if not text:
        raise ValueError("text: feedback needs a text.")
    with rows.locked():
        if ref:
            found, _ = rows.read_rows(paths.feedback(), FEEDBACK_NEED)
            first = next((f for f in found if f.get("gate") == gate and f.get("ref") == ref), None)
            if first is not None:
                return first
        row = {"ask_id": ask_id, "project": project, "author_id": author_id, "author": author, "text": text,
               "gate": gate, "ref": ref, "at": rows.now()}
        rows.append(paths.feedback(), row)
        return row


def feedback() -> list:
    """The feedback rows, in order."""
    return rows.read_rows(paths.feedback(), FEEDBACK_NEED)[0]


def set_item(id: str, /, **fields) -> dict | None:
    """Append the latest row of an item merged with the fields. None for an unknown id. The id, gate, ref and
    text of an item never change."""
    for name in ("id", "gate", "ref", "text"):
        if name in fields:
            raise ValueError(f"{name}: an item's {name} never changes.")
    with rows.locked():
        current = next((i for i in items() if i["id"] == id), None)
        if current is None:
            return None
        row = {**current, **fields, "at": rows.now()}
        rows.append(paths.items(), row)
        return row


def surface_name(surface: str) -> str:
    """The short name of a surface for a chip: Page, Slack, Claude, Agent, EV. Never a channel id."""
    surface = str(surface or "")
    return SURFACE_NAMES.get(surface) or (surface.split(":", 1)[0].capitalize() or "EV")


def surface_says(surface: str) -> str:
    """Where something happened, in words: "on the page", "in Slack", "from a Claude session"."""
    surface = str(surface or "")
    if surface == PAGE:
        return "on the page"
    if surface == CLAUDE:
        return "from a Claude session"
    if ":" in surface:
        return "in " + surface_name(surface)
    return "by the owner's command" if surface == "cli" else "by EV"


def person_name(name) -> str:
    """A person's name as one short line, for an event text. "someone" when it is empty."""
    return " ".join(str(name or "").split())[:MAX_NAME] or "someone"


def events(item_id: str = "", project: str = "", since: int = 0) -> list:
    """The events, in order; of one item or project when one is named; with an id over `since`."""
    found, _ = rows.read_rows(paths.events(), EVENT_NEED)
    out = []
    for row in found:
        if not isinstance(row["id"], int) or isinstance(row["id"], bool) or row["id"] <= since:
            continue
        if (item_id or project) and not ((item_id and row.get("item_id") == item_id)
                                         or (project and row.get("project") == project)):
            continue
        out.append(row)
    return out


def add_event(item_id: str, project: str, kind: str, text: str, source_surface: str, ref: str = "") -> dict:
    """Append one event, under the lock: something happened to an item on one surface. The one writer of
    events.jsonl. `text` is one short plain sentence that the caller builds in code (never model prose); it
    is cut at 200 characters. With a `ref`, a second event of the same item, kind and ref is not written:
    the first comes back. A bad argument raises ValueError naming the field."""
    if kind not in EVENT_KINDS:
        raise ValueError(f"kind: {kind!r} is not on the list ({', '.join(EVENT_KINDS)}).")
    text = " ".join(_text(text).split())[:MAX_EVENT_TEXT].strip()
    if not text:
        raise ValueError("text: an event needs a text.")
    surface = _text(source_surface)
    if not surface:
        raise ValueError("source_surface: an event names the surface it came from.")
    item_id, project, ref = _text(item_id), _text(project), _text(str(ref or ""))
    with rows.locked():
        known = projects()
        if project and not item_id:
            item_id = _text(known.get(project, {}).get("item_id"))
        if item_id and not project:
            project = next((p["id"] for p in known.values() if p.get("item_id") == item_id), "")
        if not item_id and not project:
            raise ValueError("item_id, project: an event needs one of them.")
        found, _ = rows.read_rows(paths.events(), EVENT_NEED)
        if ref:
            for first in found:
                same = (item_id and first.get("item_id") == item_id) or (project and first.get("project") == project)
                if same and first["kind"] == kind and first.get("ref") == ref:
                    return first
        used = [e["id"] for e in found if isinstance(e["id"], int) and not isinstance(e["id"], bool)]
        row = {"id": max(used, default=0) + 1, "item_id": item_id, "project": project, "kind": kind,
               "text": text, "surface": surface, "ref": ref, "at": rows.now()}
        rows.append(paths.events(), row)
        return row


def raise_ask(ask: dict, surface: str, replaces: str = "", once: bool = False) -> tuple[int, dict]:
    """asks.add (or asks.add_once), then the event of the new ask (kind `question` or `ask`), under one lock.
    An intake ask has no event here (add_item_with_intake writes one for a channel item)."""
    with rows.locked():
        status, row = asks.add_once(ask) if once else asks.add(ask, replaces)
        if status != 200 or row.get("kind") == asks.INTAKE:
            return status, row
        project = "" if row["project"] == asks.INTAKE else row["project"]
        if row["kind"] == asks.QUESTION:
            add_event(_text(row.get("item_id")), project, "question",
                      f"A follow-up question waits for a reply: {row['id']}.", surface, row["id"])
        else:
            add_event("", project, "ask", f"A decision is needed: {row['id']}.", surface, row["id"])
        return status, row


def _end_event(ask: dict, row: dict, author: str) -> None:
    """The event of one new end row: answered, or dropped for an intake. A withdraw and an accept have none
    here (the runner writes `accepted` when it makes the project). An answer the agent recorded from the
    owner's thread reply comes from the `agent` source, not the thread, so the thread is told what was
    recorded (owner ruling 2026-12-03, review call 6: "yes"), as for an agent's accept."""
    if row.get("end") != "answer":
        return
    project = "" if ask.get("project") == asks.INTAKE else ask.get("project", "")
    item_id = _text(ask.get("item_id"))
    if not item_id and not project:
        return
    if row.get("by") == AGENT:
        _agent_end_event(ask, row, item_id, project)
        return
    surface = row.get("via") or "cli"
    where = surface_says(surface)
    name = f" by {person_name(author)}" if author and surface not in (PAGE, CLAUDE) else ""
    if ask.get("kind") == asks.INTAKE:
        if row.get("key") == "drop":
            add_event(item_id, "", "dropped", _named(f"Dropped {where}{name}: ", ask.get("question"), "."),
                      surface, ask["id"])
        return
    if ask.get("kind") == asks.QUESTION:
        if surface == PAGE:
            text = f"Question {ask['id']} was answered on the page."
        elif surface == CLAUDE:
            text = f"Reply from a Claude session: recorded as the answer to {ask['id']}."
        else:
            text = (f"Reply in {surface_name(surface)} from {person_name(author)}: recorded as the answer to "
                    f"{ask['id']}.")
    else:
        text = _answered(f"Answered {where}{name}: ", ask, row.get("key", ""))
    add_event(item_id, project, "answered", text, surface, ask["id"])


def _choice_says(ask: dict, key: str, room: int = MAX_EVENT_TEXT) -> str:
    """A chosen key with its choice's text, so a reader sees what was chosen, not only an id. The text is cut at
    a word to fit `room`, and left out when too little room is left."""
    room -= len(str(key)) + len(" ()")
    if room < MIN_NAMED:
        return str(key)
    text = titles.clean(str(choice(ask, key).get("text", "")).strip().rstrip("."), room)
    return f"{key} ({text})" if text else str(key)


def _answered(head: str, ask: dict, key: str) -> str:
    """"<head><key> (<choice text>). Ask <id>." within MAX_EVENT_TEXT: the choice text is cut first, then the
    head (a long name), never the ask id (p16: "Ask p11-approve-" was cut)."""
    tail = f". Ask {ask['id']}."
    room = MAX_EVENT_TEXT - len(tail)
    return titles.cut(f"{head}{_choice_says(ask, key, room - len(head))}", room) + tail


def _named(head: str, what, end: str) -> str:
    """"<head>"<the first sentence of `what`>"<end>" within MAX_EVENT_TEXT, the quoted text cut at a word (p16:
    "Dropped on the page." named nothing); with no text, the head without its colon, then `end`."""
    said = titles.first_sentence(what)
    # 'Dropped on the page: "Check the pier."', not '"Check the pier.".'
    tail = end[1:] if said.endswith((".", "!", "?")) and end.startswith(".") else end
    room = MAX_EVENT_TEXT - len(head) - len('""') - len(tail)
    if not said or room < MIN_NAMED:
        return head.rstrip(": ") + end
    return f'{head}"{titles.clean(said, room)}"{tail}'


def _agent_end_event(ask: dict, row: dict, item_id: str, project: str) -> None:
    """The code-built event of an answer the agent recorded from the owner's reply (`by: agent`): a drop of the
    intake, or the answer to one of its asks or questions. Keyed by the ask id, so it is posted once. An
    accept has none here (the runner's `accepted` event tells it)."""
    if ask.get("kind") == asks.INTAKE:
        if row.get("key") == "drop":
            add_event(item_id, "", "dropped", _named("Dropped: ", ask.get("question"),
                                                     ". The agent read the owner's reply as a drop."),
                      AGENT, ask["id"])
        return
    if ask.get("kind") == asks.QUESTION:
        text = f"Recorded the owner's reply as the answer to question {ask['id']}."
    else:
        text = _answered("Recorded the owner's answer: ", ask, row.get("key", ""))
    add_event(item_id, project, "answered", text, AGENT, ask["id"])


def end_ask(ask_id: str, end: str, key: str = "", reason: str = "", by: str = "", via: str = "",
            author_id: str = "", author: str = "", extra: dict | None = None, text: str = "",
            reply_ref: str = "") -> tuple[int, dict]:
    """rows.end_ask, then the event of the end, under one lock. Every surface that answers an ask calls this."""
    with rows.locked():
        status, row = rows.end_ask(ask_id, end, key, reason, by, via, author_id, author, extra, text, reply_ref)
        if status == 200:
            ask = next((a for a in rows.read_all()[0] if a["id"] == ask_id), None)
            if ask is not None:
                _end_event(ask, row, author)
        return status, row


def close_project(project: str, kind: str, ref: str) -> None:
    """Close a project: `done` or `stopped`. The caller has proved the owner's act (design 3.1, C1). The event
    first, keyed by `ref` (one per close: `close:<ask id>` or `word:<reply ref>`), then the state row: after a kill
    between the two, the next call writes only the state row. Then every live ask of the project is withdrawn
    (nobody answers an ask of a closed project), so the page and the state line say closed. A done event also
    gives the answer so far and the last file sent (`so_far`)."""
    if kind not in CLOSED:
        raise ValueError(f"kind: {kind!r} is not done or stopped.")
    if kind == "done":
        text = "The project is done."
        text += so_far(project, MAX_EVENT_TEXT - len(text))
    else:
        text = "The project stopped."
    add_event("", project, kind, text, RUNNER, ref)
    set_project(project, state=kind)
    found, decisions, bad = rows.read_all()
    if bad:
        log.error("close %s: bad lines in the ask files; its live asks stay", project)
        return
    for ask in rows.live_asks(found, decisions):
        if ask.get("project") == project:
            rows.end_ask(ask["id"], "withdrawn", reason=f"The project {kind}.", by="runner", via=RUNNER)


def latest_claim(project: str) -> tuple[str, str]:
    """(the first sentence of the claim of the project's latest finding, its `sure`); ("", "") when it has no
    finding, or its latest finding opens with a table. The claim is the text before the finding's table, if any,
    so no table row leaks into it."""
    found = [f for f in findings() if f.get("project") == project]
    if not found:
        return "", ""
    claim = titles.first_sentence(split_table(found[-1].get("text", ""))[0])
    return (claim, str(found[-1].get("sure", ""))) if claim else ("", "")


def _last_file_line(project: str) -> str:
    """" Last file sent: <name>." for the project's last `file` event; "" when it sent none."""
    sent = [e for e in events(project=project) if e["kind"] == "file" and e["text"].startswith(FILE_SENT)]
    if not sent:
        return ""
    name = sent[-1]["text"][len(FILE_SENT):].removesuffix(".")
    return f"{LAST_FILE}{name}." if name else ""


def so_far(project: str, room: int) -> str:
    """What a close says the project has (p16: a close ask and a done post told no result): " Answer so far:
    <the first sentence of its latest finding>" (latest_claim) and " Last file sent: <name>." (its last `file`
    event), within `room` characters; the answer is cut at a word. "" when the project has neither."""
    file = _last_file_line(project)
    claim, _sure = latest_claim(project)
    left = room - len(file) - len(ANSWER_SO_FAR)
    if not claim or left < MIN_NAMED:
        return file
    answer = titles.clean(claim, left)
    if not answer.endswith((".", "!", "?", titles.CUT)):
        answer += "."
    return f"{ANSWER_SO_FAR}{answer}{file}"


def restart(project: str, text: str, via: str, ref: str = "") -> tuple[int, dict]:
    """The owner restarts a done or stopped project (design 3.2, R1-R2). It keeps its id, session, token, thread,
    grants, findings and chat. 409 when it is not closed, or when no repo resolves (the row's repo, else the
    item's, as accept does). Under one lock: the row (state start, the repo, no error, `restarted_at`), every
    live ask withdrawn, one `restarted` event (ref `restart:<id>:<restarted_at>:<n>`, n the restart's number, so
    each restart is its own event), and the text queued as owner chat. Returns (200, row)."""
    if not isinstance(text, str):
        return 400, {"error": "text: must be a string."}
    if not isinstance(via, str) or not via.strip():
        return 400, {"error": "via: a restart names the surface it came from."}
    try:
        cfg = config.load()
    except ValueError as error:
        return 503, {"error": str(error)}
    with rows.locked():
        row = projects().get(project)
        if row is None:
            return 400, {"error": f"project: no project with the id {project!r}."}
        if row.get("state") not in CLOSED:
            return 409, {"error": f"state: project {project} is {row.get('state')}; only a done or stopped "
                                  "project restarts."}
        item = next((i for i in items() if i["id"] == row.get("item_id")), {})
        repo, why = resolve_repo(cfg, row.get("repo") or item.get("repo", ""))
        if repo is None:
            return 409, {"error": why}
        found, decisions, bad = rows.read_all()
        if bad:
            return _bad(bad)
        at = rows.now()
        row = set_project(project, state="start", repo=str(repo), error="", restarted_at=at)
        for ask in rows.live_asks(found, decisions):
            if ask.get("project") == project:
                rows.end_ask(ask["id"], "withdrawn", reason="The project restarted.", by="runner", via=RUNNER)
        # From the runner, so that every surface is told, also the thread the restart came from (R2). The count of
        # earlier restarts makes the ref unique: two restarts in one second are two events.
        found_events, _ = rows.read_rows(paths.events(), EVENT_NEED)
        count = sum(1 for e in found_events if e.get("project") == project and e["kind"] == "restarted")
        add_event("", project, "restarted", RESTARTED, RUNNER, f"restart:{project}:{at}:{count + 1}")
        add_chat(project, "owner", _text(text) or RESTARTED, via=via.strip(), ref=str(ref or ""))
        return 200, row


def _intake_end(decisions: list[dict], ask_id) -> dict | None:
    """The first end row of an intake ask, or None while it is live."""
    return next((d for d in decisions if d["ask_id"] == ask_id), None)


def _accepted(end: dict) -> bool:
    """True when an intake ask's end row is the answer `accept` (any other end drops the request)."""
    return end.get("end") == "answer" and end.get("key") == "accept"


def now_state(item_id: str = "", project: str = "") -> str:
    """Where an item or project stands, as one of NOW. Built in code from the rows."""
    known = projects()
    row = known.get(project) if project else next((p for p in known.values() if p.get("item_id") == item_id), None)
    found, decisions, _bad = rows.read_all()
    if row is None:
        item = next((i for i in items() if i["id"] == item_id), {})
        end = _intake_end(decisions, item.get("ask_id"))
        if end is None:
            return NOW[0]
        return NOW[1] if _accepted(end) else NOW[5]
    if row.get("state") == TALK:
        end = _intake_end(decisions, row.get("ask_id"))
        # Accepted but the project row not moved on yet: it still waits; a dropped request has stopped.
        return NOW[0] if end is None or _accepted(end) else NOW[5]
    if row.get("state") == "done":
        return NOW[4]
    if row.get("state") == "stopped":
        return NOW[5]
    live = [a for a in rows.live_asks(found, decisions) if a.get("project") == row["id"]]
    if any(a.get("kind") != asks.QUESTION for a in live):
        return NOW[2]
    return NOW[3] if live else NOW[1]


def bad_lines() -> list[dict]:
    """The bad lines of the items, projects, findings, feedback and events files."""
    out = []
    for path, need in ((paths.items(), ITEM_NEED), (paths.projects(), PROJECT_NEED),
                       (paths.findings(), FINDING_NEED), (paths.feedback(), FEEDBACK_NEED),
                       (paths.events(), EVENT_NEED)):
        out += rows.read_rows(path, need)[1]
    return out
