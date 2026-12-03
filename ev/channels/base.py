"""The channel base: the two-way adapter of a gate, and how a reply in a gate becomes a decision.

Channel       ingest, read_replies, post, is_owner. The public methods hold every promise of design 5.8
              and section 9; a subclass overrides only the hooks `_ingest`, `_read_replies`, `_post`.
FakeChannel   a channel with scripted items and replies; it records what it sends. For tests.
handle_reply  one reply becomes an owner chat row, a feedback row, nothing, or a retry (the state could not
              be read; the reply is not marked and must be offered again).
              A feedback row of another person on a project is also offered to `on_records` (the runner's
              records helper, which answers from EV's records with no tools); the text never reaches a PI.

No reply answers an ask by itself (section 14, owner ruling 2026-12-03: "Main agent handles all of it."). The
owner's reply (author id = the gate's owner id) goes to the item's agent as chat, with its ref, and the agent
records an answer with `ev pi begin|answer --reply <ref>`; an item with no project gets its talk project first.
Anyone else's reply is feedback and never reaches an agent.
Every reply is handled at most once: the handled reply refs are kept in cursors.json under the key
`handled:<channel name>` (the last 2000), written under the same lock as the reply's effect.
EV's own post is never a reply (EV posts as the owner, so its posts come back as the owner's replies): a
reply whose ref is the ref of an EV post in that thread (posts.jsonl), or whose last line is the signature
"Posted by EV <version>" (any version, any author), is marked handled and has no other effect. A message
of the gate with the signature is no item.
"""
import logging
import re
from dataclasses import dataclass
from typing import Any

import ev
from ev import asks, items, paths, rows

MAX_POST = 3000
HANDLED_CAP = 2000
POST_NEED = ("gate", "thread", "kind", "ask_id", "at")

_SIGNATURE = re.compile(r"Posted by EV \d[0-9A-Za-z.+-]*")

log = logging.getLogger("ev.channels")


def signed(text: Any) -> bool:
    """True when the last non-empty line of the text is EV's signature "Posted by EV <version>", any version."""
    if not isinstance(text, str):
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return bool(lines) and bool(_SIGNATURE.fullmatch(lines[-1]))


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
        """New items and the next cursor. A message without the gate's mention, or with EV's signature, is
        dropped."""
        found, cursor = self._ingest(cursor)
        found = [item for item in found if not signed(item.text)]
        mention = str(self.gate.get("mention") or "").strip().casefold()
        if mention:
            found = [item for item in found if mention in str(item.text).casefold()]
        return list(found), cursor

    def read_replies(self, threads: list[str], cursor: str) -> tuple[list[Reply], str]:
        """New replies in the given threads, and the next cursor."""
        found, cursor = self._read_replies(list(threads), cursor)
        return list(found), cursor

    def reply_epoch(self, reply: Reply) -> float | None:
        """When the reply was written, in epoch seconds, when the channel knows it; else None."""
        return None

    def is_owner(self, reply) -> bool:
        """True only when the author id of a reply, an Item or an item row is the gate's owner id, and it is not
        empty."""
        owner = str(self.gate.get("owner_user_id") or "").strip()
        author = reply.get("author_id") if isinstance(reply, dict) else getattr(reply, "author_id", "")
        return bool(owner) and str(author or "").strip() == owner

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
        second row with `ok` after it, and `ref` (the posted message's id) when the hook gave one. False when
        nothing was sent."""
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
            result = self._post(thread, sent)
        except Exception as error:
            log.error("post raised %s: gate %s, thread %s, kind %s, ask %s", type(error).__name__, *key)
            result = False
        ok = bool(result)
        if not ok:
            log.error("post not sent: gate %s, thread %s, kind %s, ask %s", *key)
        row = {"gate": key[0], "thread": thread, "kind": key[2], "ask_id": key[3], "text": sent, "at": rows.now(),
               "ok": ok}
        if ok and isinstance(result, str):
            row["ref"] = result
        rows.append(paths.posts(), row)
        return ok

    def _ingest(self, cursor: str) -> tuple[list[Item], str]:
        """The hook: messages of the gate newer than the cursor."""
        raise NotImplementedError

    def _read_replies(self, threads: list[str], cursor: str) -> tuple[list[Reply], str]:
        """The hook: replies in the threads newer than the cursor."""
        raise NotImplementedError

    def _post(self, thread: str, text: str) -> bool | str:
        """The hook: send the text in the thread. The posted message's ref when it was sent and the channel
        knows it, True when it was sent, else False."""
        raise NotImplementedError


class FakeChannel(Channel):
    """Scripted items and replies. `.sent` holds each (thread, text) sent. Like real Slack, each post comes
    back as a reply of the owner (`echo`), with a ref that `_post` returns (`post_refs`; else True)."""

    def __init__(self, gate: dict, cfg: dict, items: Any = (), replies: Any = (), echo: bool = True,
                 post_refs: bool = True) -> None:
        super().__init__(gate, cfg)
        self.items = list(items)
        self.replies = list(replies)
        self.sent: list[tuple[str, str]] = []
        self.echo = echo
        self.post_refs = post_refs

    @staticmethod
    def _count(cursor: str) -> int:
        return int(cursor) if str(cursor or "").isdigit() else 0

    def _ingest(self, cursor: str) -> tuple[list[Item], str]:
        return self.items[self._count(cursor):], str(len(self.items))

    def _read_replies(self, threads: list[str], cursor: str) -> tuple[list[Reply], str]:
        fresh = [r for r in self.replies[self._count(cursor):] if r.thread in threads]
        return fresh, str(len(self.replies))

    def _post(self, thread: str, text: str) -> bool | str:
        self.sent.append((thread, text))
        ref = f"sent.{len(self.sent):04d}"
        if self.echo:
            self.replies.append(Reply(gate=self.name, thread=thread, ref=ref,
                                      author_id=str(self.gate.get("owner_user_id") or ""), author="owner",
                                      text=text, at=""))
        return ref if self.post_refs else True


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


def _own(channel: Channel, reply: Reply) -> bool | None:
    """True when the reply is EV's own post: its ref is the ref of a sent post of this gate and thread, or it
    is signed. None when posts.jsonl cannot be read. The caller holds the lock."""
    if signed(reply.text):
        return True
    found, bad = rows.read_rows(paths.posts(), POST_NEED)
    if bad:
        log.error("own posts: %s line %s is bad (%s)", bad[0]["file"], bad[0]["line"], bad[0]["why"])
        return None
    ref = str(reply.ref or "")
    return bool(ref) and any(r["gate"] == channel.name and r["thread"] == reply.thread and r.get("ok") is True
                             and r.get("ref") == ref for r in found)


def _decide(channel: Channel, reply: Reply, cfg: dict) -> tuple[str, dict | None, bool, bool]:
    """The effect of one reply: (outcome, item, mark as handled, a question for EV's records). The caller
    holds the lock. No reply answers an ask by itself (owner ruling 2026-12-03: the main agent handles the
    replies). The owner's reply goes to the item's agent as chat: an item that has no project yet and whose
    intake ask is live gets its talk project first. Anyone else's reply is feedback."""
    item = items.item_by_ref(channel.name, reply.thread)
    if item is None:
        return "ignored", None, True, False
    _asks, decisions, bad = rows.read_all()
    if bad:
        return "retry", None, False, False
    project = _project_of(item)
    if (project is not None and project.get("state") == items.TALK
            and any(d["ask_id"] == item.get("ask_id") for d in decisions)):
        project = None  # its intake ask ended while it talked (a drop on the page): nobody talks any more
    project_id = project["id"] if project else ""
    if channel.is_owner(reply) and str(reply.text or "").strip():
        if project is None and not any(d["ask_id"] == item.get("ask_id") for d in decisions):
            status, body = items.open_talk(item["id"], cfg)
            if status == 503:
                return "retry", None, False, False
            project = body if status == 200 else None
        if project is not None:
            try:
                items.add_chat(project["id"], "owner", reply.text, via=channel.name, ref=str(reply.ref or ""),
                               sent_at=channel.reply_epoch(reply))
            except ValueError:
                return "ignored", item, True, False
            _reply_event(channel, reply, item["id"], project["id"])
            return "chat", item, True, False
    accepted = project is not None and project.get("state") != items.TALK
    ask_id = "" if accepted else str(item.get("ask_id", ""))
    outcome = _feedback(channel, reply, ask_id, project_id, item["id"])
    records = (outcome == "feedback" and accepted and not channel.is_owner(reply)
               and bool(str(reply.text or "").strip()))
    return outcome, item, True, records


def handle_reply(channel: Channel, reply: Reply, cfg: dict, on_records=None) -> str:
    """Apply one reply (design section 14). Returns "chat", "feedback", "own", "ignored" or "retry". A reply ref handled before is "ignored" and writes nothing.
    EV's own post is "own": marked handled, nothing else written. "retry":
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
        own = _own(channel, reply)
        if own is None:
            outcome, item, mark, records = "retry", None, False, False
        elif own:
            outcome, item, mark, records = "own", None, True, False
        else:
            outcome, item, mark, records = _decide(channel, reply, cfg)
        if outcome == "retry":
            log.error("retry: %s thread %s reply %s (state not readable)", channel.name, reply.thread, reply.ref)
        if mark:
            state = rows.read_json(paths.cursors(), {})
            state[_handled_key(channel)] = (handled + [reply.ref])[-HANDLED_CAP:]
            rows.write_json(paths.cursors(), state)
    if records and item is not None and on_records is not None:
        on_records(item, reply)
    return outcome
