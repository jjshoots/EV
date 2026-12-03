"""EV as an MCP server over stdio: a Claude session hands research to EV and reads what came of it.

serve        the loop: one JSON-RPC 2.0 message per line on stdin, one per line on stdout. Nothing else is
             written to stdout. Log lines go to `run/mcp.log` in the state dir.
handle_line  one line in, the response line out (None for a notification or a response).
TOOLS        the five tools. `ev_request` adds an item with the gate `claude` through
             `items.add_item_with_intake`. `ev_reply` answers one follow-up question (an ask of kind
             `question`) of a request that came in through the gate `claude`, and nothing else. The other
             three only read; `ev_status` also returns the live follow-up questions and the updates (events
             of the other surfaces) since the caller's cursor.

No tool accepts an item, answers a decision or withdraws an ask, writes spend, or chats to a PI: an agent must
not approve its own request. The server holds no state: every call reads the files. It never imports the runner, the driver
or the page server, and it makes no model call.
"""
import hashlib
import json
import logging
import os
import re
import sys
from pathlib import Path

import ev
from ev import asks, config, items, paths, rows, spend

log = logging.getLogger("ev.mcp")
log.addHandler(logging.NullHandler())

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603
SESSION_ENV = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")
PI_ENV = ("EV_PROJECT", "EV_TOKEN")
AUTHOR = "a Claude session"
QUESTION_SAYS = ("A follow-up question waits for a reply (see questions). If this side made the request, answer "
                 "with ev_reply.")
WAITS = "Waits for the owner to accept."
PREFIX = "Refused, nothing was written: "
REPO_REFUSAL = ("repo: the folder is not inside a repo that EV is set up for. The owner names the repos with "
                "`ev init --repo PATH`.")
DEFAULT_FINDINGS, MAX_FINDINGS = 20, 100
MAX_UPDATES = 200
INSTRUCTIONS = (
    "EV is the owner's research server. Call ev_request to hand it a research question that needs long work "
    "in a repo; the request waits for the owner to accept it, so do not wait for a result in the same turn. "
    "ev_status, ev_findings and ev_asks only read. ev_status also lists follow-up questions that EV or its "
    "agent asks about a request; answer one with ev_reply, only for a request this side made. No tool here "
    "accepts a request or answers a decision: the owner does that on EV's page."
)
_SAFE_SESSION = re.compile(r"[A-Za-z0-9._-]{1,100}")


class Refused(Exception):
    """A tool call that is refused. The text names the field and says what to do."""


def _only(args: dict, allowed: tuple) -> None:
    """Refuse an argument that the tool does not have."""
    for name in args:
        if name not in allowed:
            raise Refused(f"{name}: not an argument of this tool (it takes: {', '.join(allowed) or 'none'}).")


def _name(args: dict, field: str) -> str:
    """An optional id argument: a stripped string, or "" when it is absent."""
    value = args.get(field)
    if value is None:
        return ""
    if not isinstance(value, str) or not value.strip():
        raise Refused(f"{field}: must be a non-empty string.")
    return value.strip()


def _config() -> dict:
    try:
        return config.load()
    except (ValueError, OSError) as error:
        raise Refused(f"config: cannot be read ({error}). The owner runs `ev doctor`.") from error


def session_id() -> str:
    """The id of the calling Claude session when the environment gives one, else ""."""
    for name in SESSION_ENV:
        value = os.environ.get(name, "")
        if _SAFE_SESSION.fullmatch(value):
            return value
    return ""


class _State:
    """One read of the files. A bad line in any of them is a refusal: nothing is guessed."""

    def __init__(self) -> None:
        self.asks, decisions, bad = rows.read_all()
        item_rows, bad_items = rows.read_rows(paths.items(), items.ITEM_NEED)
        project_rows, bad_projects = rows.read_rows(paths.projects(), items.PROJECT_NEED)
        self.spend, bad_spend = rows.read_rows(paths.spend(), spend.SPEND_NEED)
        bad = bad + bad_items + bad_projects + bad_spend
        if bad:
            raise Refused("Cannot read the state: " + "; ".join(f"{b['file']} line {b['line']}" for b in bad)
                          + ". The owner runs `ev doctor`.")
        self.ends = {}
        for row in decisions:
            self.ends.setdefault(row["ask_id"], row)
        self.live = rows.live_asks(self.asks, decisions)
        self.items = rows.latest(item_rows, "id")
        self.projects = rows.latest(project_rows, "id")

    def intake_of(self, item_id: str) -> dict | None:
        return next((a for a in self.asks if a.get("kind") == asks.INTAKE and a.get("item_id") == item_id), None)

    def project_of(self, item_id: str) -> dict | None:
        return next((p for p in self.projects.values() if p.get("item_id") == item_id), None)


def _target(args: dict, state: _State) -> tuple[str, dict | None]:
    """(item id, project row or None) of a call that names item_id or project; ("", None) when it names none."""
    item_id, project_id = _name(args, "item_id"), _name(args, "project")
    if item_id and project_id:
        raise Refused("item_id, project: give one of them, not both.")
    if item_id:
        if item_id not in state.items:
            raise Refused(f"item_id: no item with the id {item_id!r}.")
        return item_id, state.project_of(item_id)
    if project_id:
        project = state.projects.get(project_id)
        if project is None:
            raise Refused(f"project: no project with the id {project_id!r}.")
        return str(project.get("item_id") or ""), project
    return "", None


def tool_request(args: dict) -> dict:
    """Add one item with the gate `claude` and its intake ask. Nothing starts until the owner accepts it."""
    _only(args, ("question", "repo", "why", "budget_usd"))
    question = args.get("question")
    if not isinstance(question, str) or not question.strip():
        raise Refused("question: say in words what to research.")
    question = question.strip()
    if len(question) > items.MAX_REQUEST_QUESTION:
        raise Refused(f"question: {len(question)} characters; the limit is {items.MAX_REQUEST_QUESTION}.")
    why = args.get("why", "")
    if not isinstance(why, str):
        raise Refused("why: must be a string.")
    why = why.strip()
    if len(why) > items.MAX_REQUEST_WHY:
        raise Refused(f"why: {len(why)} characters; the limit is {items.MAX_REQUEST_WHY}.")
    repo = args.get("repo")
    if not isinstance(repo, str) or not repo.strip():
        raise Refused("repo: name the folder of the repo to work in.")
    cfg = _config()
    try:
        root = config.repo_of(cfg, Path(repo.strip()).expanduser())
    except (ValueError, OSError, RuntimeError, TypeError):
        root = None
    if root is None:
        raise Refused(REPO_REFUSAL)
    digest = hashlib.sha256(f"{root}\0{question}".encode()).hexdigest()[:16]
    item = {"gate": items.CLAUDE, "ref": "", "author_id": session_id(), "author": AUTHOR, "link": "",
            "text": question + (f"\n\nWhy: {why}" if why else ""), "repo": str(root)}
    with rows.locked():
        state = _State()
        same = [i for i in state.items.values()
                if i.get("gate") == items.CLAUDE and str(i.get("ref", "")).startswith(digest + "-")]
        item["ref"] = f"{digest}-{len(same) + 1}"
        for first in same:
            intake = state.intake_of(first["id"])
            if intake is None:
                item["ref"] = first["ref"]
            elif intake["id"] not in state.ends:
                return {"item_id": first["id"], "ask_id": intake["id"], "status": WAITS, "existing": True}
        status, body = items.add_item_with_intake(item, question=question,
                                                  budget_usd=args.get("budget_usd"))
    if status != 200:
        raise Refused(str(body.get("error") or "refused"))
    return {"item_id": body["item_id"], "ask_id": body["id"], "status": WAITS, "existing": False}


def _status(item_id: str, project: dict | None, state: _State) -> dict:
    """The state of one item in plain words, with its spend and budget."""
    intake = state.intake_of(item_id) if item_id else None
    end = state.ends.get(intake["id"]) if intake else None
    out = {"item_id": item_id, "project": project["id"] if project else "", "state": "", "says": "",
           "asks": [], "questions": [], "spend_usd": 0, "budget_usd": None}
    if project is not None and project.get("title"):
        out["title"] = str(project["title"])
    if project is not None and project.get("state") == items.TALK:
        project = None  # talk mode: the agent talks in the thread; nothing has started
    questions = [a for a in state.live if a.get("kind") == asks.QUESTION and (
        (project is not None and a.get("project") == project["id"])
        or (a.get("project") == asks.INTAKE and item_id and a.get("item_id") == item_id))]
    out["questions"] = [{"ask_id": a["id"], "question": str(a.get("ask", "")), "why": str(a.get("why_now", ""))}
                        for a in questions]
    if project is None:
        if end is None:
            accept = next((c for c in (intake or {}).get("choices", []) if c.get("key") == "accept"), {})
            out.update(state="waits for acceptance", says=WAITS + " Nothing has started."
                       + (" " + QUESTION_SAYS if questions else ""), proposed_budget_usd=accept.get("usd"))
        elif end.get("end") == "withdrawn" or end.get("key") != "accept":
            out.update(state="dropped", says="The owner did not start it. Nothing ran.")
        else:
            out.update(state="accepted", says="The owner accepted it. It starts when the runner next runs.")
        return out
    mine = [r for r in state.spend if r["project"] == project["id"]]
    grants = [r for r in mine if r["type"] == "grant"]
    out["spend_usd"] = spend.money([r for r in mine if r["type"] == "spend"])
    out["budget_usd"] = spend.money(grants) if grants else None
    waiting = [a for a in state.live if a.get("project") == project["id"] and a.get("kind") != asks.QUESTION]
    if project.get("state") == "done":
        out.update(state="done", says="It is done. Read the results with ev_findings.")
    elif project.get("state") == "stopped":
        out.update(state="stopped", says="It stopped. The owner can see why on EV's page.")
    elif waiting:
        out["asks"] = [{"id": a["id"], "ask": str(a.get("ask", ""))} for a in waiting]
        out.update(state="waits for a decision",
                   says="Waits for the owner to decide: " + " / ".join(a["ask"] for a in out["asks"]))
    elif questions:
        out.update(state="waits for a reply", says=QUESTION_SAYS)
    else:
        out.update(state="running", says="An agent is working on it.")
    return out


def _updates(item_id: str, project: dict | None, since: int) -> tuple[list[dict], int]:
    """(the events of the item or project that did not come from a Claude session, newer than `since`;
    the cursor to pass as `since` next time)."""
    found = items.events(item_id=item_id, project=project["id"] if project else "", since=since)
    cursor = max([since] + [e["id"] for e in found])
    news = [e for e in found if e["surface"] != items.CLAUDE][-MAX_UPDATES:]
    return [{"id": e["id"], "kind": e["kind"], "text": e["text"], "from": items.surface_name(e["surface"]),
             "at": e["at"]} for e in news], cursor


def tool_status(args: dict) -> dict:
    """Where one item or project stands. Reads only."""
    _only(args, ("item_id", "project", "since"))
    since = args.get("since", 0)
    if isinstance(since, bool) or not isinstance(since, int) or since < 0:
        raise Refused("since: must be a whole number of 0 or more (the cursor of an earlier ev_status).")
    state = _State()
    item_id, project = _target(args, state)
    if not item_id and project is None:
        raise Refused("item_id, project: give the item id that ev_request returned, or a project id.")
    out = _status(item_id, project, state)
    out["updates"], out["cursor"] = _updates(item_id, project, since)
    return out


def tool_reply(args: dict) -> dict:
    """Answer one follow-up question of a request that a Claude session made. It answers nothing else."""
    _only(args, ("ask_id", "text"))
    ask_id, text = args.get("ask_id"), args.get("text")
    if not isinstance(ask_id, str) or not ask_id.strip():
        raise Refused("ask_id: give the ask_id of a question that ev_status returned.")
    if not isinstance(text, str) or not text.split():
        raise Refused("text: say the reply in words.")
    text = text.strip()
    if len(text) > rows.MAX_ANSWER_TEXT:
        raise Refused(f"text: {len(text)} characters; the limit is {rows.MAX_ANSWER_TEXT}.")
    with rows.locked():
        state = _State()
        ask = next((a for a in state.asks if a["id"] == ask_id.strip()), None)
        if ask is None:
            raise Refused(f"ask_id: no ask with the id {ask_id.strip()!r}.")
        if ask.get("kind") != asks.QUESTION:
            raise Refused(f"ask_id: {ask['id']} is a decision, not a follow-up question. Only the owner answers "
                          "a decision, on EV's page.")
        item_id = str(ask.get("item_id") or state.projects.get(ask.get("project"), {}).get("item_id") or "")
        item = state.items.get(item_id)
        if item is None or item.get("gate") != items.CLAUDE:
            raise Refused(f"ask_id: {ask['id']} belongs to a request that did not come from a Claude session. "
                          "The person who made the request answers it where it was made.")
        status, row = items.end_ask(ask["id"], "answer", by="person", via=items.CLAUDE, author=AUTHOR,
                                    author_id=session_id() or items.CLAUDE, text=text)
    if status == 409:
        first = row.get("first") or {}
        return {"ask_id": ask["id"], "recorded": False,
                "says": "This question already ended. The first end stays; this reply was not recorded.",
                "first": {"end": first.get("end", ""), "text": first.get("text", ""), "by": first.get("by", ""),
                          "via": first.get("via", ""), "at": first.get("at", "")}}
    if status != 200:
        raise Refused(str(row.get("error") or "refused"))
    return {"ask_id": ask["id"], "recorded": True,
            "says": "Recorded. The agent gets the reply at its next turn; a question asked before acceptance "
                    "goes into its first prompt."}


def tool_findings(args: dict) -> dict:
    """The findings of one project, or of all, newest first. Reads only."""
    _only(args, ("project", "item_id", "limit"))
    limit = args.get("limit", DEFAULT_FINDINGS)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_FINDINGS:
        raise Refused(f"limit: must be a whole number from 1 to {MAX_FINDINGS}.")
    state = _State()
    item_id, project = _target(args, state)
    found, bad = rows.read_rows(paths.findings(), items.FINDING_NEED)
    if bad:
        raise Refused("Cannot read the state: " + "; ".join(f"{b['file']} line {b['line']}" for b in bad)
                      + ". The owner runs `ev doctor`.")
    if item_id or project is not None:
        found = [f for f in found if project is not None and f["project"] == project["id"]]
    found.reverse()
    out = {"findings": [{"project": f["project"], "text": f["text"], "sure": f["sure"], "source": f["source"]}
                        for f in found[:limit]], "total": len(found)}
    if item_id and project is None:
        out["says"] = "This item is not a project yet: it has no findings."
    return out


def tool_asks(args: dict) -> dict:
    """The live decisions (asks with choices). Reads only: the owner answers them on EV's page, never here.
    A follow-up question is not listed here: ev_status lists it for its item."""
    _only(args, ())
    state = _State()
    return {"asks": [{"id": a["id"], "project": a["project"], "ask": str(a.get("ask", "")),
                      "choices": [{"key": c.get("key", ""), "text": c.get("text", ""), "usd": c.get("usd")}
                                  for c in a.get("choices", []) if isinstance(c, dict)]}
                     for a in state.live if a.get("kind") != asks.QUESTION],
            "says": "Only the owner answers an ask, on EV's page. Follow-up questions are in ev_status."}


def _schema(properties: dict, required: tuple = ()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


_ID = {"item_id": {"type": "string", "description": "An item id that ev_request returned, such as item-3."},
       "project": {"type": "string", "description": "A project id, such as p2."}}

TOOLS = {
    "ev_request": {
        "call": tool_request,
        "description": (
            "Hand one research question to EV, the owner's research server. Use it for research that needs "
            "long work by an agent in a repo, not for something you can answer now. The request becomes an "
            "intake ask that the owner accepts or drops on EV's page; nothing starts before that, and this "
            "tool cannot accept it. Do not wait for the result in this turn: tell the user the item id, and "
            "read ev_status later. The same question for the same repo returns the request that already waits."),
        "inputSchema": _schema({
            "question": {"type": "string", "maxLength": items.MAX_REQUEST_QUESTION,
                         "description": "What to find out, in plain words."},
            "repo": {"type": "string",
                     "description": "The folder of the repo to work in (an absolute path). It must be inside a "
                                    "repo the owner set EV up for."},
            "why": {"type": "string", "maxLength": items.MAX_REQUEST_WHY,
                    "description": "Why it matters and what is known so far. The owner reads it."},
            "budget_usd": {"type": "number", "minimum": 0,
                           "description": "A proposed budget in dollars of paid API calls. The owner sets the "
                                          "real one."},
        }, ("question", "repo")),
    },
    "ev_status": {
        "call": tool_status,
        "description": ("Where one EV item or project stands, in plain words: waits for acceptance, running, "
                        "waits for a decision (with the ask), waits for a reply, done, or dropped; with spend "
                        "so far and budget. `questions` lists the follow-up questions that wait for a reply "
                        "(answer with ev_reply). `updates` lists what happened on EV's page or in the "
                        "request's thread since `since`; pass the returned `cursor` as `since` next time. "
                        "Give item_id or project. Reads only."),
        "inputSchema": _schema({**_ID, "since": {"type": "integer", "minimum": 0,
                                                 "description": "The cursor an earlier ev_status returned. "
                                                                "Default 0: every update."}}),
    },
    "ev_reply": {
        "call": tool_reply,
        "description": ("Answer one follow-up question that the project's agent asked about a request that a "
                        "Claude session made with ev_request. Take ask_id from the `questions` of ev_status. It can "
                        "answer only such a question: it cannot answer a decision, accept a request, or reply "
                        "to a question of a request that came from somewhere else. Reply with facts the user "
                        "gave or that you can check; if you do not know, ask the user first. The first reply "
                        "wins; a later one gets the first back."),
        "inputSchema": _schema({
            "ask_id": {"type": "string", "description": "The ask_id of the question, from ev_status."},
            "text": {"type": "string", "maxLength": rows.MAX_ANSWER_TEXT, "description": "The reply, in words."},
        }, ("ask_id", "text")),
    },
    "ev_findings": {
        "call": tool_findings,
        "description": ("The findings of one EV project (give project or item_id) or of all projects, newest "
                        "first. Each has its text, how sure it is, and its source. Reads only."),
        "inputSchema": _schema({**_ID, "limit": {"type": "integer", "minimum": 1, "maximum": MAX_FINDINGS,
                                                 "description": f"How many, at most. Default {DEFAULT_FINDINGS}."}}),
    },
    "ev_asks": {
        "call": tool_asks,
        "description": ("The asks that wait for the owner: id, project, the ask in one sentence, and the "
                        "choices with their cost. Reads only: you cannot answer an ask, and you must not try "
                        "to answer one for the owner."),
        "inputSchema": _schema({}),
    },
}


def call_tool(name: str, args: dict) -> tuple[bool, dict | str]:
    """Run one tool. (True, its result) or (False, the refusal text)."""
    try:
        if any(os.environ.get(key) for key in PI_ENV):
            raise Refused("EV's tools are not for a PI. Use the `ev pi` commands of your contract.")
        return True, TOOLS[name]["call"](args)
    except Refused as refused:
        return False, str(refused)
    except ValueError as error:
        return False, str(error)


def _error(message_id, code: int, text: str) -> dict:
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": text}}


def _result(message_id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def _initialize(params: dict) -> dict:
    asked = params.get("protocolVersion")
    client = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
    log.info("initialize: client %s %s asks protocol %s", str(client.get("name", ""))[:60],
             str(client.get("version", ""))[:30], str(asked)[:30])
    return {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "ev", "version": ev.version()},
            "instructions": INSTRUCTIONS}


def _tools_call(message_id, params: dict) -> dict:
    name, args = params.get("name"), params.get("arguments", {})
    if not isinstance(name, str) or name not in TOOLS:
        return _error(message_id, INVALID_PARAMS, f"Unknown tool: {str(name)[:80]}")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return _error(message_id, INVALID_PARAMS, "arguments: must be an object.")
    ok, body = call_tool(name, args)
    log.info("tools/call %s: %s", name, "ok" if ok else "refused: " + str(body)[:200])
    if ok:
        return _result(message_id, {"content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False)}],
                                    "isError": False})
    lead = PREFIX if name in ("ev_request", "ev_reply") else "Refused: "
    return _result(message_id, {"content": [{"type": "text", "text": lead + str(body)}], "isError": True})


def handle(message) -> dict | None:
    """The response to one decoded JSON-RPC message; None for a notification or a response."""
    if not isinstance(message, dict):
        return _error(None, INVALID_REQUEST, "Invalid Request: one JSON object per line.")
    if "method" not in message and ("result" in message or "error" in message):
        return None
    method, message_id = message.get("method"), message.get("id")
    known_id = "id" in message
    if known_id and (isinstance(message_id, bool) or not isinstance(message_id, (str, int, float))):
        return _error(None, INVALID_REQUEST, "Invalid Request: id must be a string or a number.")
    if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
        return _error(message_id if known_id else None, INVALID_REQUEST,
                      "Invalid Request: needs jsonrpc 2.0 and a method.")
    if not known_id:
        return None
    params = message.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _error(message_id, INVALID_PARAMS, "params: must be an object.")
    try:
        if method == "initialize":
            return _result(message_id, _initialize(params))
        if method == "ping":
            return _result(message_id, {})
        if method == "tools/list":
            return _result(message_id, {"tools": [
                {"name": name, "description": tool["description"], "inputSchema": tool["inputSchema"]}
                for name, tool in TOOLS.items()]})
        if method == "tools/call":
            return _tools_call(message_id, params)
    except Exception:
        log.exception("%s failed", method)
        return _error(message_id, INTERNAL_ERROR, "Internal error. The server's log has the detail.")
    return _error(message_id, METHOD_NOT_FOUND, f"Method not found: {method[:80]}")


def handle_line(line: str) -> str | None:
    """One line in; the response as one line with no newline inside, or None when nothing is answered."""
    if not line.strip():
        return None
    try:
        message = json.loads(line)
    except ValueError:
        response = _error(None, PARSE_ERROR, "Parse error: the line is not JSON.")
    else:
        try:
            response = handle(message)
        except Exception:
            log.exception("a message could not be handled")
            response = _error(None, INTERNAL_ERROR, "Internal error. The server's log has the detail.")
    return None if response is None else json.dumps(response)


def _log_setup() -> None:
    """Log to run/mcp.log when the state dir exists. Never to stdout; never makes the state dir."""
    handler: logging.Handler = logging.NullHandler()
    try:
        if paths.home().is_dir():
            path = paths.log_file("mcp")
            path.parent.mkdir(mode=0o700, exist_ok=True)
            handler = logging.FileHandler(paths.private(path), encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    except OSError:
        handler = logging.NullHandler()
    log.handlers[:] = [handler]
    log.setLevel(logging.INFO)
    log.propagate = False


def serve(stdin=None, stdout=None) -> int:
    """Serve until stdin ends. Only protocol messages go to `stdout`; a stray print goes to stderr."""
    source = stdin if stdin is not None else sys.stdin.buffer
    sink = stdout if stdout is not None else sys.stdout.buffer
    _log_setup()
    kept, sys.stdout = sys.stdout, sys.stderr
    log.info("start: pid %s, session id %s", os.getpid(), "given" if session_id() else "not given")
    try:
        for raw in source:
            try:
                line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            except UnicodeDecodeError:
                line = "\x00"
            response = handle_line(line)
            if response is None:
                continue
            try:
                sink.write((response + "\n").encode("utf-8"))
                sink.flush()
            except (BrokenPipeError, ValueError):
                break
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout = kept
        log.info("end")
        for handler in log.handlers[:]:
            handler.close()
        log.handlers[:] = [logging.NullHandler()]
    return 0
