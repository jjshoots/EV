"""The channel base: the two-way adapter of a gate, and how a reply in a gate becomes a decision.

Channel       ingest, read_replies, post, is_owner. The public methods hold every promise of design 5.8
              and section 9; a subclass overrides only the hooks `_ingest`, `_read_replies`, `_post`.
FakeChannel   a channel with scripted items and replies; it records what it sends. For tests.
parse_answer  code only: does a reply's first word answer an ask?
handle_reply  one reply becomes an answer, an owner chat row, a feedback row, a question, nothing, or a
              retry (the state could not be read; the reply is not marked and must be offered again).
              A feedback row of another person on a project is also offered to `on_records` (the runner's
              records helper, which answers from EV's records with no tools); the text never reaches a PI.

A reply that matches no choice while a follow-up question of the item or project is live is the answer to
the oldest live question (the owner; or anyone when `channel_answerers` is `everyone`).
Before a project exists a reply may answer the item's intake ask (an ended one too: then end_ask's 409
makes the first end win); after it, only the live asks of the project.
Every reply is handled at most once: the handled reply refs are kept in cursors.json under the key
`handled:<channel name>` (the last 2000), written under the same lock as the reply's effect.
"""
import logging
import math
import re
from dataclasses import dataclass
from typing import Any

import ev
from ev import asks, items, paths, rows

MAX_POST = 3000
MAX_BUDGET_USD = 1_000_000
HANDLED_CAP = 2000
POST_NEED = ("gate", "thread", "kind", "ask_id", "at")
QUESTION_REPO = "Which repo? Answer on the page."
QUESTION_REASON = "Say why, in a few words."

_FIRST = re.compile(r"\s*(\S+)(.*)", re.DOTALL)
_WORD = re.compile(r"[A-Za-z0-9_-]+")
_BUDGET = re.compile(r"\s*\$?(\d+(?:\.\d+)?)(?!\w)(?!\.\d)(.*)", re.DOTALL)

log = logging.getLogger("ev.channels")


@dataclass
class Item:
    """One message of a gate that may become an item. Data fields only."""
    gate: str
    ref: str
    author_id: str
    author: str
    text: str
    link: str
    at: str


@dataclass
class Reply:
    """One reply in the thread of an item. `thread` is the item's ref; `ref` is the reply's own id."""
    gate: str
    thread: str
    ref: str
    author_id: str
    author: str
    text: str
    at: str


class Channel:
    """The base. Public methods hold the promises; `_ingest`, `_read_replies`, `_post` are the hooks."""

    def __init__(self, gate: dict, cfg: dict) -> None:
        self.gate = gate
        self.cfg = cfg

    @property
    def name(self) -> str:
        """`<kind>:<channel>`: the `gate` value in rows."""
        return f"{self.gate['kind']}:{self.gate['channel']}"

    def ingest(self, cursor: str) -> tuple[list[Item], str]:
        """New items and the next cursor. A message without the gate's mention is dropped."""
        found, cursor = self._ingest(cursor)
        mention = str(self.gate.get("mention") or "").strip().casefold()
        if mention:
            found = [item for item in found if mention in str(item.text).casefold()]
        return list(found), cursor

    def read_replies(self, threads: list[str], cursor: str) -> tuple[list[Reply], str]:
        """New replies in the given threads, and the next cursor."""
        found, cursor = self._read_replies(list(threads), cursor)
        return list(found), cursor

    def is_owner(self, reply: Reply) -> bool:
        """True only when the reply's author id is the gate's owner id, and it is not empty."""
        owner = str(self.gate.get("owner_user_id") or "").strip()
        return bool(owner) and str(reply.author_id or "").strip() == owner

    def _open(self, item: Any, kind: str) -> dict | None:
        """The stored item of this gate whose thread may get a post of this kind, else None. A thread may get
        posts while the item's intake ask is live (the ask itself, a question before acceptance) and after it
        was answered accept. After any other end (drop, withdraw) only the `dropped` post itself."""
        if not isinstance(item, dict) or item.get("gate") != self.name or not item.get("ref"):
            return None
        stored = items.item_by_ref(self.name, str(item["ref"]))
        if stored is None or not stored.get("ask_id"):
            return None
        _asks, decisions, bad = rows.read_all()
        if bad:
            return None
        end = next((d for d in decisions if d["ask_id"] == stored["ask_id"]), None)
        if end is None or (end.get("end") == "answer" and end.get("key") == "accept") or kind == "dropped":
            return stored
        return None

    def post(self, item: dict, kind: str, ask_id: str, text: str) -> bool:
        """Send text in the thread of a stored item of this gate (its intake ask live or accepted; after a drop
        only the `dropped` post), once per (gate, thread, kind, ask_id). The row is written before the send; a
        second row with `ok` after it. False when nothing was sent."""
        if self.gate.get("post") is not True:
            return False
        stored = self._open(item, str(kind))
        if stored is None:
            return False
        thread = str(stored["ref"])
        last = f"Posted by EV {ev.version()}"
        lines = str(text or "").rstrip().split("\n")
        if lines[-1].strip() == last:
            lines = lines[:-1]
        sent = "\n".join(lines)[:MAX_POST] + "\n" + last
        key = (self.name, thread, str(kind), str(ask_id))
        with rows.locked():
            found, bad = rows.read_rows(paths.posts(), POST_NEED)
            if bad:
                log.error("post refused: %s line %s is bad (%s)", bad[0]["file"], bad[0]["line"], bad[0]["why"])
                return False
            if any((r["gate"], r["thread"], r["kind"], r["ask_id"]) == key for r in found):
                return False
            rows.append(paths.posts(), {"gate": key[0], "thread": thread, "kind": key[2], "ask_id": key[3],
                                        "text": sent, "at": rows.now(), "ok": None})
        try:
            ok = bool(self._post(thread, sent))
        except Exception as error:
            log.error("post raised %s: gate %s, thread %s, kind %s, ask %s", type(error).__name__, *key)
            ok = False
        else:
            if not ok:
                log.error("post not sent: gate %s, thread %s, kind %s, ask %s", *key)
        rows.append(paths.posts(), {"gate": key[0], "thread": thread, "kind": key[2], "ask_id": key[3],
                                    "text": sent, "at": rows.now(), "ok": ok})
        return ok

    def _ingest(self, cursor: str) -> tuple[list[Item], str]:
        """The hook: messages of the gate newer than the cursor."""
        raise NotImplementedError

    def _read_replies(self, threads: list[str], cursor: str) -> tuple[list[Reply], str]:
        """The hook: replies in the threads newer than the cursor."""
        raise NotImplementedError

    def _post(self, thread: str, text: str) -> bool:
        """The hook: send the text in the thread. True when it was sent."""
        raise NotImplementedError


class FakeChannel(Channel):
    """Scripted items and replies. `.sent` holds each (thread, text) sent."""

    def __init__(self, gate: dict, cfg: dict, items: Any = (), replies: Any = ()) -> None:
        super().__init__(gate, cfg)
        self.items = list(items)
        self.replies = list(replies)
        self.sent: list[tuple[str, str]] = []

    @staticmethod
    def _count(cursor: str) -> int:
        return int(cursor) if str(cursor or "").isdigit() else 0

    def _ingest(self, cursor: str) -> tuple[list[Item], str]:
        return self.items[self._count(cursor):], str(len(self.items))

    def _read_replies(self, threads: list[str], cursor: str) -> tuple[list[Reply], str]:
        fresh = [r for r in self.replies[self._count(cursor):] if r.thread in threads]
        return fresh, str(len(self.replies))

    def _post(self, thread: str, text: str) -> bool:
        self.sent.append((thread, text))
        return True


def parse_answer(text: str, ask: dict) -> tuple[str, str, dict] | None:
    """(key, reason, extra) when the first word of the text is one choice key of the ask, else None.
    For an intake ask, `accept 20` (or `$20`, `20.5`) gives extra {"budget_usd": 20}."""
    if not isinstance(text, str) or not isinstance(ask, dict):
        return None
    hit = _FIRST.fullmatch(text.strip())
    if not hit:
        return None
    word, rest = hit.group(1), hit.group(2)
    if word[-1:] in ".,:!":
        word = word[:-1]
    if not _WORD.fullmatch(word):
        return None
    keys = [c.get("key") for c in ask.get("choices") or [] if isinstance(c, dict) and isinstance(c.get("key"), str)]
    matches = [key for key in keys if key.casefold() == word.casefold()]
    if len(matches) != 1:
        return None
    key, extra = matches[0], {}
    if ask.get("kind") == asks.INTAKE and key == "accept":
        budget = _BUDGET.fullmatch(rest)
        if budget:
            number = float(budget.group(1))
            if not math.isfinite(number) or not 0 <= number <= MAX_BUDGET_USD:
                return None
            extra["budget_usd"] = int(number) if number.is_integer() and "." not in budget.group(1) else number
            rest = budget.group(2)
    return key, rest.strip(), extra


def _handled_key(channel: Channel) -> str:
    return f"handled:{channel.name}"


def _project_of(item: dict) -> dict | None:
    return next((p for p in items.projects().values() if p.get("item_id") == item.get("id")), None)


def _reply_event(channel: Channel, reply: Reply, item_id: str, project: str) -> None:
    """The event of a reply that is not an answer: who replied and where, never what. Once per reply."""
    items.add_event(item_id, project, "chat",
                    f"Reply in {items.surface_name(channel.name)} from {items.person_name(reply.author)}.",
                    channel.name, f"reply:{reply.ref}")


def _feedback(channel: Channel, reply: Reply, ask_id: str, project: str, item_id: str = "") -> str:
    try:
        items.add_feedback(str(reply.author_id or "").strip(), reply.author, reply.text, channel.name, ask_id=ask_id,
                           project=project, ref=reply.ref)
    except ValueError:
        return "ignored"
    if item_id or project:
        _reply_event(channel, reply, item_id, project)
    return "feedback"


def _decide(channel: Channel, reply: Reply, cfg: dict) -> tuple[str, str, dict | None, str, bool, bool]:
    """The effect of one reply: (outcome, question text, item, ask id of the question, mark as handled, a
    question for EV's records). The caller holds the lock."""
    item = items.item_by_ref(channel.name, reply.thread)
    if item is None:
        return "ignored", "", None, "", True, False
    all_asks, decisions, bad = rows.read_all()
    if bad:
        return "retry", "", None, "", False, False
    live = rows.live_asks(all_asks, decisions)
    project = _project_of(item)
    intake = next((a for a in all_asks if a["id"] == item.get("ask_id")), None)
    if project is not None:
        candidates = [a for a in live if a.get("project") == project["id"]]
    else:
        candidates = [intake] if intake is not None else []
    matches = [(a, parsed) for a in candidates if (parsed := parse_answer(reply.text, a)) is not None]
    owner = channel.is_owner(reply)
    project_id = project["id"] if project else ""
    who = {"by": "owner", "author": reply.author} if owner else {
        "by": "person", "author_id": str(reply.author_id or "").strip(), "author": reply.author}
    if project is not None:
        questions = [a for a in live if a.get("project") == project_id and a.get("kind") == asks.QUESTION]
    else:
        questions = [a for a in live if a.get("project") == asks.INTAKE and a.get("kind") == asks.QUESTION
                     and a.get("item_id") == item["id"]]
    if not matches and questions and str(reply.text or "").strip():
        ask = questions[0]
        if not owner and cfg.get("channel_answerers") != "everyone":
            return _feedback(channel, reply, ask["id"], project_id, item["id"]), "", item, "", True, False
        status, body = items.end_ask(ask["id"], "answer", via=channel.name,
                                     text=str(reply.text).strip()[:rows.MAX_ANSWER_TEXT], **who)
        if status == 200:
            return "answered", "", item, "", True, False
        if status == 409:
            return "ignored", "", item, "", True, False
        if status == 503:
            return "retry", "", None, "", False, False
        return _feedback(channel, reply, ask["id"], project_id, item["id"]), "", item, "", True, False
    if len(matches) == 1:
        ask, (key, reason, extra) = matches[0]
        if not owner and cfg.get("channel_answerers") != "everyone":
            return _feedback(channel, reply, ask["id"], project_id, item["id"]), "", item, "", True, False
        if ask.get("kind") == asks.INTAKE and key == "accept":
            repo, _why = items.resolve_repo(cfg, "")
            if repo is None:
                _feedback(channel, reply, ask["id"], project_id, item["id"])
                return "question", QUESTION_REPO, item, ask["id"], True, False
        status, body = items.end_ask(ask["id"], "answer", key, reason, via=channel.name, extra=extra or None, **who)
        if status == 200:
            return "answered", "", item, "", True, False
        if status == 409:
            return "ignored", "", item, "", True, False
        if status == 400 and str(body.get("error", "")).startswith("reason:"):
            return "question", QUESTION_REASON, item, ask["id"], True, False
        if status == 503:
            return "retry", "", None, "", False, False
        return _feedback(channel, reply, ask["id"], project_id, item["id"]), "", item, "", True, False
    if owner and project is not None:
        try:
            items.add_chat(project["id"], "owner", reply.text, via=channel.name)
        except ValueError:
            return "ignored", "", item, "", True, False
        _reply_event(channel, reply, item["id"], project_id)
        return "chat", "", item, "", True, False
    ask_id = "" if project is not None else str(item.get("ask_id", ""))
    outcome = _feedback(channel, reply, ask_id, project_id, item["id"])
    records = outcome == "feedback" and project is not None and not owner and bool(str(reply.text or "").strip())
    return outcome, "", item, "", True, records


def handle_reply(channel: Channel, reply: Reply, cfg: dict, on_records=None) -> str:
    """Apply one reply (D14 and design section 9 "Channels"). Returns "answered", "chat", "feedback",
    "question", "ignored" or "retry". A reply ref handled before is "ignored" and writes nothing. "retry":
    the state files could not be read (or end_ask said 503); nothing was written and the reply is not
    marked, so the caller must not move its cursor past it. A reply in an unknown thread is "ignored"
    and marked. A reply of another person on a project that is no answer is feedback; after the lock is
    let go it is also given to `on_records(item, reply)`, once (the reply is marked handled first)."""
    with rows.locked():
        try:
            state = rows.read_json(paths.cursors(), {})
        except ValueError as error:
            state = None
            log.error("cursors: %s", error)
        if not isinstance(state, dict):
            log.error("retry: %s thread %s reply %s (cursors.json unreadable)", channel.name, reply.thread, reply.ref)
            return "retry"
        handled = state.get(_handled_key(channel))
        handled = list(handled) if isinstance(handled, list) else []
        if reply.ref in handled:
            return "ignored"
        outcome, question, item, ask_id, mark, records = _decide(channel, reply, cfg)
        if outcome == "retry":
            log.error("retry: %s thread %s reply %s (state not readable)", channel.name, reply.thread, reply.ref)
        if mark:
            state = rows.read_json(paths.cursors(), {})
            state[_handled_key(channel)] = (handled + [reply.ref])[-HANDLED_CAP:]
            rows.write_json(paths.cursors(), state)
    if question and item is not None:
        channel.post(item, "question", ask_id, question)
    if records and item is not None and on_records is not None:
        on_records(item, reply)
    return outcome
