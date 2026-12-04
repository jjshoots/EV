"""The page server: a small local HTTP server on this machine only.

It serves two files (queue.html and tokens.css; no folder listing) and three calls:
  GET  /api/state[?project=<id>]  the live asks, picks, projects, findings, chat and the events of other
                                  surfaces, runner, config, spend, answers, the `sure` values. Every project,
                                  every intake ask and every answer carries a `title` (ev/titles.py).
  POST /api/answer  {ask_id, key, reason, budget_usd?, repo?}: the owner's answer to one live ask. Final.
                    {ask_id, text}: the owner's reply to a follow-up question (an ask of kind `question`).
                    The answer of a `budget` ask also writes the grant of the chosen choice's usd
                    (items.budget_grant, the writer of `ev pi answer --budget`; the page is not capped).
  POST /api/chat    {project, text}: one owner chat message to a project's PI (queued).
Every request passes trusted() first. Every POST, and every GET of state data (/api/state), also needs the page
token in the header X-EV-Token (owner ruling 2026-12-03, review call 9: "yes"); only the page and its style sheet
are served without it. The token is made at start, kept in a 0600 file, and placed in the served page.
The server writes only through items.end_ask (rows.end_ask and its event), items.add_chat, items.add_event and
items.budget_grant.
"""
import hmac
import json
import os
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePath
from urllib.parse import parse_qs, urlsplit

from ev import asks, config, items, ledger, pause, paths, rows, spend, titles

MAX_BODY = 16 * 1024
WEB = Path(__file__).resolve().parent / "web"
SERVED = {"queue.html": "text/html; charset=utf-8", "tokens.css": "text/css; charset=utf-8"}
PLACEHOLDER = "__EV_PAGE_TOKEN__"
TOKEN_HEADER = "X-EV-Token"
MAX_ANSWERS = 200
PICK_FIELDS = ("pick", "why", "would_change", "sure", "ask_instead", "error")
# The field lists the writers of these files read them with (the channel base, the driver); read here through rows.
POST_NEED = ("gate", "thread", "kind", "ask_id", "at")
TURN_NEED = ("turn_id",)
SESSION_NEED = ("session_id",)
NOT_JSON_SAFE = "The reply holds a number that JSON cannot carry (infinity or NaN); run ev doctor."


def trusted(method: str, headers, port: int) -> tuple[int, str]:
    """(0, "") when the request may go on, else (status, why). Called first in every GET and POST.
    The host rule closes the DNS rebinding path for reads and writes."""
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    if headers.get("Host", "") not in hosts:
        return 403, "This server answers only to its own address on this machine."
    if method == "POST":
        if headers.get("Origin", "") not in {"http://" + host for host in hosts}:
            return 403, "This call must come from the queue page."
        if headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            return 415, "The body must be JSON."
        length = headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MAX_BODY:
            return 413, "The body is too large or has no length."
    return 0, ""


def token_ok(headers, token: str) -> bool:
    """True when the request carries the page token (constant-time compare)."""
    given = headers.get(TOKEN_HEADER, "")
    return bool(token) and hmac.compare_digest(given.encode(), token.encode())


def cost_rank(ask: dict) -> float:
    return ask["usd"] if isinstance(ask.get("usd"), (int, float)) else float("inf")


def repo_name(repo) -> str:
    """The last part of a repo path; never the whole path."""
    return PurePath(str(repo)).name if repo else ""


def _seconds(at) -> float | None:
    """Epoch seconds of an ISO time or a number; None when it cannot be read."""
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        return float(at)
    return rows.epoch(at, None)


def _load_config() -> tuple[dict, list[str]]:
    try:
        return config.load(), []
    except ValueError as error:
        return dict(config.DEFAULTS), [str(error)]


def session_ids() -> set[str]:
    """The session ids the driver has started (agent_sessions.jsonl)."""
    found, _ = rows.read_rows(paths.agent_sessions(), ("session_id",))
    return {row["session_id"] for row in found}


def runner_state(cfg: dict) -> dict:
    """The heartbeat's time and age; `off` when there is none or it is older than 3 ticks; `pause`, the line of
    the Claude limit pause (section 22), "" when EV is not paused."""
    tick = cfg.get("tick_seconds") or config.DEFAULTS["tick_seconds"]
    try:
        beat = rows.read_json(paths.heartbeat(), None)
    except ValueError:
        beat = None
    at = beat.get("at") if isinstance(beat, dict) else None
    seconds = _seconds(at) if at is not None else None
    age = None if seconds is None else round(max(0.0, time.time() - seconds), 1)
    held = pause.current()
    return {"at": at if seconds is not None else None, "age_seconds": age, "tick_seconds": tick,
            "off": age is None or age > 3 * tick, "pause": pause.line(held) if held else ""}


def _owner_reply_text(ask: dict, ref: str, replies: dict[str, list]) -> str:
    """The text of the owner's (or a collaborator's, design section 21) chat row `ref` of the ask's project (of the
    project its item became, for an intake ask), or "". `replies` holds those rows per project, read once."""
    project = ask.get("project", "")
    if project == asks.INTAKE:
        project = next((p for p, row in items.projects().items() if row.get("item_id") == ask.get("item_id")), "")
    if project not in replies:
        try:
            replies[project] = [m for m in items.chat(project) if m.get("from") in items.STEER_FROM] if project else []
        except ValueError:
            replies[project] = []
    return next((str(m.get("text", "")) for m in replies[project] if ref and m.get("ref") == ref), "")


def _answers(found: list[dict], decisions: list[dict], named: dict[str, str]) -> list[dict]:
    """Ended asks joined with their first end row (ledger.ended), newest first, at most MAX_ANSWERS. `named` maps a
    project id or an item id to its title; an answer carries the title of its project, or of its item before
    acceptance. An answer recorded by the agent (`by: agent`) carries the owner's reply as `reason` and the agent's
    own line as `agent_note`."""
    out = []
    replies: dict[str, list] = {}
    for ask, row in ledger.ended(found, decisions):
        reason = row.get("reason", "")
        one = {"ask_id": row["ask_id"], "project": ask.get("project", ""), "kind": ask.get("kind", ""),
               "level": ask.get("level", ""), "ask": ask.get("ask", ""), "end": row.get("end", ""),
               "key": row.get("key", ""), "by": row.get("by", ""), "via": row.get("via", ""),
               "reason": reason, "at": row.get("at", ""),
               "title": named.get(ask.get("project", "")) or named.get(ask.get("item_id", ""), "")}
        if row.get("by") == "agent":
            one["reason"] = _owner_reply_text(ask, row.get("reply_ref", ""), replies)
            one["agent_note"] = reason
        if row.get("by") == "person":
            one["author"] = row.get("author", "")
        if ask.get("item_id"):
            one["item_id"] = ask["item_id"]
        if "text" in row:
            one["text"] = row["text"]
        if "budget_usd" in row:
            one["budget_usd"] = row["budget_usd"]
        if row.get("repo"):
            one["repo"] = repo_name(row["repo"])
        out.append(one)
    out.reverse()
    return out[:MAX_ANSWERS]


def run_bad_lines() -> list[dict]:
    """The bad lines of the files the runner, the driver and the channels write: posts, turns, agent sessions."""
    out: list[dict] = []
    for path, need in ((paths.posts(), POST_NEED), (paths.turns(), TURN_NEED),
                       (paths.agent_sessions(), SESSION_NEED)):
        out += rows.read_rows(path, need)[1]
    return out


def other_bad_lines() -> list[dict]:
    """The bad lines of every state file the page does not read for its asks: picks, checkpoints, items, projects,
    findings, feedback, posts, turns and agent sessions."""
    return (rows.read_rows(paths.picks(), items.PICK_NEED)[1]
            + rows.read_rows(paths.checkpoints(), items.CHECKPOINT_NEED)[1] + items.bad_lines() + run_bad_lines())


def encode(code: int, body: dict) -> tuple[int, bytes]:
    """The status and bytes of a JSON reply. A body with infinity or NaN is never sent: 500 with a plain error."""
    try:
        return code, json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
    except ValueError:
        return 500, json.dumps({"error": NOT_JSON_SAFE}).encode()


def current_state(project: str = "") -> dict:
    """Everything the page shows. No token, no session id and no absolute path is in it."""
    cfg, config_problems = _load_config()
    found, decisions, bad = rows.read_all()
    live = [] if bad else rows.live_asks(found, decisions)
    # Interrupts first, then the largest cost of the pick (a cost that is not known counts as the largest), then the oldest.
    live.sort(key=lambda a: (a["level"] != "interrupt", -cost_rank(a), a["at"]))
    picks, checkpoints = items.picks(), items.checkpoints()
    item_rows = items.items()
    proposed = {i["id"]: i["question"] for i in item_rows if i.get("question")}
    by_item = {i["id"]: i for i in item_rows}
    project_rows = items.projects()
    # One title per project and per item (design section 13): the project's own, else built from the request.
    named = {i["id"]: titles.title_of({}, i, cfg) for i in item_rows}
    named.update({p["id"]: titles.title_of(p, by_item.get(p.get("item_id")), cfg) for p in project_rows.values()})
    for one in live:
        if one.get("kind") == asks.INTAKE and one.get("item_id") in proposed:
            one["question"] = proposed[one["item_id"]]
        repo = asks.project_repo(one.get("project", ""))
        for item in one.get("rests_on") or []:
            if isinstance(item, dict) and item.get("type") == "claim":
                item["changed"] = True if repo is None else asks.source_changed(repo, item)
        if one.get("project") == asks.INTAKE and one.get("item_id") in named:
            one["title"] = named[one["item_id"]]
        pick = picks.get(one["id"])
        if pick is not None:
            one["proxy_pick"] = {name: pick.get(name, "") for name in PICK_FIELDS}
        review = checkpoints.get(one["id"])
        if review is not None:
            one["checkpoint"] = {name: review.get(name) for name in ledger.CHECKPOINT_FIELDS}
    sessions = session_ids()
    projects = [{"id": p["id"], "title": named[p["id"]], "item_id": p.get("item_id", ""),
                 "question": p.get("question", ""), "state": p.get("state", ""),
                 "has_session": p.get("session_id") in sessions, "repo_name": repo_name(p.get("repo")),
                 "collaborators": [{"id": c, "name": items.known_name(c)} for c in items.collaborators(p)]}
                for p in project_rows.values()]
    chat: list = []
    events: list = []
    if project in project_rows:
        try:
            chat = items.chat(project)
        except ValueError:
            chat = []
        # What happened on the other surfaces of this project; an event that came from the page is not news here.
        events = [{"id": e["id"], "kind": e["kind"], "text": e["text"], "from": items.surface_name(e["surface"]),
                   "at": e["at"]} for e in items.events(project=project) if e["surface"] != items.PAGE]
    spend_rows, bad_spend = rows.read_rows(paths.spend(), spend.SPEND_NEED)
    gates = [{"kind": g.get("kind", ""), "channel": g.get("channel", ""), "post": bool(g.get("post"))}
             for g in cfg.get("gates", []) if isinstance(g, dict)]
    return {
        "asks": live,
        "bad_lines": bad,
        "other_bad_lines": other_bad_lines(),
        "projects": projects,
        "findings": list(reversed(items.findings())),
        "sure_values": list(asks.SURE),
        "chat": chat,
        "events": events,
        "chat_project": project,
        "runner": runner_state(cfg),
        "config": {"gates": gates, "repos": [repo_name(r) for r in cfg.get("repos", [])],
                   "budget_default_usd": cfg.get("budget_default_usd"), "problems": config_problems},
        "spend": {"bad_lines": bad_spend + bad} if bad_spend or bad else spend.totals(spend_rows, live),
        "agents": spend.agents(),
        "answers": [] if bad else _answers(found, decisions, named),
        "read_at": rows.now(),
    }


def _named_repo(cfg: dict, repo: str) -> str:
    """The configured path for a repo given by its last part; else the text as given."""
    if not repo or PurePath(repo).is_absolute():
        return repo
    named = [r for r in cfg.get("repos", []) if isinstance(r, str) and repo_name(r) == repo]
    return named[0] if len(named) == 1 else repo


def answer(body: dict) -> tuple[int, dict]:
    """Record the owner's answer from the page. The server sets `by`; a `by` in the body is ignored."""
    ask_id, key = str(body.get("ask_id", "")), str(body.get("key", ""))
    extra = None
    found, _, bad = rows.read_all()
    ask = None if bad else next((a for a in found if a["id"] == ask_id), None)
    if ask is not None and ask.get("kind") == asks.INTAKE and key == "accept":
        cfg, problems = _load_config()
        if problems:
            return 503, {"error": "; ".join(problems)}
        extra = {}
        budget = body.get("budget_usd")
        if budget not in (None, ""):
            extra["budget_usd"] = budget
        given = str(body.get("repo") or "").strip()
        repo, why = items.resolve_repo(cfg, _named_repo(cfg, given))
        if repo is None:
            return 400, {"error": why or "repo: cannot be resolved."}
        if given:
            extra["repo"] = str(repo)
    text = body.get("text", "")
    status, row = items.end_ask(ask_id, "answer", key, str(body.get("reason", "")), by="owner", via=items.PAGE,
                                extra=extra or None, text=text if isinstance(text, str) else "")
    # A budget answer grants the chosen choice's usd, through the same writer as `ev pi answer --budget`.
    usd = items.budget_choice_usd(ask, key)
    if status == 200 and usd is not None:
        grant_status, grant = items.budget_grant(str(ask.get("project", "")), usd)
        if grant_status != 200:
            return grant_status, {"error": f"The answer is recorded; the grant was refused: {grant.get('error')}"}
    return status, row


def chat(body: dict) -> tuple[int, dict]:
    """Queue one owner chat message for a project that has a PI session."""
    project = str(body.get("project", ""))
    row = items.projects().get(project)
    if row is None:
        return 400, {"error": f"project: no project with the id {project!r}."}
    if row.get("session_id") not in session_ids():
        return 409, {"error": "No agent yet."}
    try:
        message = items.add_chat(project, "owner", str(body.get("text", "")), via=items.PAGE)
    except ValueError as error:
        return 400, {"error": str(error)}
    items.add_event("", project, "chat", items.CHAT_MIRROR, items.PAGE)
    return 200, message


class Handler(BaseHTTPRequestHandler):
    token: str = ""

    def send_body(self, code: int, data: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, code: int, body: dict) -> None:
        code, data = encode(code, body)
        self.send_body(code, data, "application/json; charset=utf-8")

    def do_GET(self) -> None:
        status, why = trusted("GET", self.headers, self.server.server_port)
        if status:
            self.send_json(status, {"error": why})
            return
        parts = urlsplit(self.path)
        path = parts.path
        if path == "/api/state":
            if not token_ok(self.headers, self.token):
                self.send_json(403, {"error": "This call needs the page token. Load the page again."})
                return
            project = parse_qs(parts.query).get("project", [""])[0]
            self.send_json(200, current_state(project))
            return
        name = "queue.html" if path == "/" else path[1:] if path.startswith("/") else ""
        if name not in SERVED or not (WEB / name).is_file():
            self.send_json(404, {"error": "No such page."})
            return
        data = (WEB / name).read_bytes()
        if name == "queue.html":
            data = data.replace(PLACEHOLDER.encode(), self.token.encode())
        self.send_body(200, data, SERVED[name])

    def do_POST(self) -> None:
        status, why = trusted("POST", self.headers, self.server.server_port)
        if status:
            self.send_json(status, {"error": why})
            return
        if not token_ok(self.headers, self.token):
            self.send_json(403, {"error": "This call needs the page token. Load the page again."})
            return
        calls = {"/api/answer": answer, "/api/chat": chat}
        if self.path not in calls:
            self.send_json(404, {"error": "No such call."})
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        except (ValueError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            self.send_json(400, {"error": "The body is not a JSON object."})
            return
        status, row = calls[self.path](body)
        self.send_json(status, row)

    def log_message(self, *args) -> None:
        pass


def write_token(token: str) -> None:
    """Write the page token to its file, mode 0600, under the state-dir lock."""
    with rows.locked():
        path = paths.page_token()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, token.encode())
        finally:
            os.close(fd)


def make_server(port: int) -> ThreadingHTTPServer:
    """A server on 127.0.0.1:port with a new page token (written to its 0600 file)."""
    token = secrets.token_urlsafe(32)
    write_token(token)
    handler = type("PageHandler", (Handler,), {"token": token})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def serve(port: int) -> None:
    """Run the page server until the process ends."""
    server = make_server(port)
    print(f"Page: http://127.0.0.1:{server.server_port}/", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
