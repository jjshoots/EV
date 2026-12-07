"""The channel base: the two-way adapter of a gate, and how a reply in a gate becomes a decision.

Channel       ingest, read_replies, reply_epoch, post, is_owner. The public methods hold every promise of
              design 5.8 and section 9; a subclass overrides only the hooks `_ingest`, `_read_replies`, `_post`,
              `_reply_epoch`.
FakeChannel   a channel with scripted items and replies; it records what it sends. For tests.
handle_reply  one reply becomes "chat" (an owner chat row), "desk" (a message for the project's front desk),
              "feedback" (a feedback row), "own" (EV's own post: marked, nothing else), "ignored", or "retry" (the
              state could not be read; the reply is not marked and must be offered again).
              On a running project whose gate posts, with `front_desk` on, every reply goes to the front desk first
              (owner ruling 2026-12-03: "One front desk per PI"); only the owner's and a collaborator's can be
              forwarded to the PI. Before the start (talk), the owner's and a collaborator's reply go to the talk
              agent, and anyone else's to the front desk (read only), so no question goes unanswered.

No reply answers an ask by itself (section 14, owner ruling 2026-12-03: "Main agent handles all of it."). The
owner's reply (author id = the gate's owner id) goes to the item's agent as chat, with its ref, and the agent
records an answer with `ev pi begin|answer --reply <ref>`; an item with no project gets its talk project first.
A collaborator of the project (section 21: the owner named them in the thread) is heard like the owner, as
collaborator chat with their name; code keeps the start, the budget and the close the owner's.
Anyone else's reply is feedback and never reaches the PI (its front desk may answer it).
Every reply is handled at most once: the handled reply refs are kept in cursors.json under the key
`handled:<channel name>` (the last 2000), written under the same lock as the reply's effect.
EV's own post is never a reply (EV posts as the owner, so its posts come back as the owner's replies): a
reply whose ref is the ref of an EV post in that thread (posts.jsonl), or whose last line is the signature
"Posted by EV <version>" (any version, any author), alone or after the state ("_Now: running._ · Posted by EV
<version>"), is marked handled and has no other effect. A message of the gate with the signature is no item.
"""
import logging
import math
import re
from dataclasses import dataclass
from typing import Any, NamedTuple

import ev
from ev import asks, items, paths, rows

MAX_POST = 3000
HANDLED_CAP = 2000
POST_NEED = ("gate", "thread", "kind", "ask_id", "at")

NOW_PREFIX = "Now: "
_SIGNATURE = re.compile(r"(?:_Now: .+_ · )?Posted by EV \d[0-9A-Za-z.+-]*")
_NOW = re.compile(re.escape(NOW_PREFIX) + r".+")


def now_line(state: str) -> str:
    """The state line a post body ends with ("Now: running."); `Channel.post` moves it onto the signature line."""
    return f"{NOW_PREFIX}{state}."


def _signed_body(text: str) -> str:
    """The text as sent: the body (at most MAX_POST characters), then one last line, the signature. A body that
    ends with the state line (`now_line`) gives that line to the signature line, in italics: "_Now: running._ ·
    Posted by EV <v>", one quiet line per post. A body of one line keeps it (the state is then the body)."""
    signature = f"Posted by EV {ev.version()}"
    lines = str(text or "").rstrip().split("\n")
    if lines[-1].strip() == signature:
        lines = lines[:-1]
    footer = signature
    if len(lines) > 1 and _NOW.fullmatch(lines[-1].strip()):
        footer = f"_{lines[-1].strip()}_ · {signature}"
        lines = lines[:-1]
    return "\n".join(lines)[:MAX_POST] + "\n" + footer

log = logging.getLogger("ev.channels")


def signed(text: Any) -> bool:
    """True when the last non-empty line of the text is EV's signature "Posted by EV <version>", any version,
    alone or after the state line ("_Now: running._ · Posted by EV <version>")."""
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
    """The base. Public methods hold the promises; `_ingest`, `_read_replies`, `_post`, `_reply_epoch` are the
    hooks."""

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
            found = [item for item in found if mention in str(item.text).casefold() or self._mentioned(item.text)]
        return list(found), cursor

    def read_replies(self, threads: list[str], cursor: str) -> tuple[list[Reply], str]:
        """New replies in the given threads, and the next cursor."""
        found, cursor = self._read_replies(list(threads), cursor)
        return list(found), cursor

    def reply_epoch(self, reply: Reply) -> float | None:
        """When the reply was written, in epoch seconds, when the channel knows it (a finite number); else None."""
        value = self._reply_epoch(reply)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            return value
        return None

    def read_every(self, what: str) -> float:
        """How often the runner reads this gate (`what`: `ingest` or `replies`), in seconds; 0 is every tick. The
        connector's intervals (`slack_ingest_seconds`, `slack_replies_seconds`); a channel with cheap reads
        overrides it."""
        value = self.cfg.get(f"slack_{what}_seconds", 0)
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0

    def wake_every(self) -> float | None:
        """The longest the runner may sleep between ticks for this channel, or None (the tick interval)."""
        return None

    def _mentioned(self, text: str) -> bool:
        """The hook: True when the text mentions EV in the channel's own way, besides the gate's mention text."""
        return False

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
        sent = _signed_body(text)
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

    def _reply_epoch(self, reply: Reply) -> float | None:
        """The hook: when the reply was written, in epoch seconds, when the channel knows it; else None."""
        return None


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


class _Decision(NamedTuple):
    """The effect of one reply: its outcome and its item."""
    outcome: str
    item: dict | None = None


DESK_STATES = ("start", "run", items.TALK)


def _desk_on(channel: Channel, project: dict | None, cfg: dict) -> bool:
    """True when the project has a front desk: it talks (before the start) or runs (start or run), the gate posts
    (the desk answers in the thread) and `front_desk` is on."""
    return (project is not None and project.get("state") in DESK_STATES and channel.gate.get("post") is True
            and cfg.get("front_desk", True) is True)


def _decide(channel: Channel, reply: Reply, cfg: dict) -> _Decision:
    """The effect of one reply. The caller holds the lock. No reply answers an ask by itself (owner ruling
    2026-12-03: the main agent handles the replies). The owner's reply goes to the item's agent as chat: an item
    that has no project yet and whose intake ask is live gets its talk project first; a talk project keeps
    talking until its intake ask ends in a drop or a withdraw (after the agent's accept it talks until the
    runner starts it). A collaborator's reply is heard like the owner's (collaborator chat). On a project with a
    front desk, a reply goes to the desk instead: every reply of a running project, and before the start every
    reply that is neither the owner's nor a collaborator's. Anyone else's reply is feedback (too)."""
    item = items.item_by_ref(channel.name, reply.thread)
    if item is None:
        return _Decision("ignored")
    _asks, decisions, bad = rows.read_all()
    if bad:
        return _Decision("retry")
    intake_end = next((d for d in decisions if d["ask_id"] == item.get("ask_id")), None)
    accepted_end = intake_end is not None and intake_end.get("end") == "answer" and intake_end.get("key") == "accept"
    project = _project_of(item)
    if project is not None and project.get("state") == items.TALK and intake_end is not None and not accepted_end:
        project = None  # its intake ask was dropped or withdrawn while it talked: nobody talks any more
    project_id = project["id"] if project else ""
    owner = channel.is_owner(reply)
    author_id = str(reply.author_id or "").strip()
    collaborator = not owner and project is not None and bool(author_id) and author_id in items.collaborators(project)
    talking = project is not None and project.get("state") == items.TALK
    if (_desk_on(channel, project, cfg) and str(reply.text or "").strip()
            and not (talking and (owner or collaborator))):
        if not owner:
            _feedback(channel, reply, "", project_id, item["id"])
        try:
            items.add_desk(project_id, channel.name, str(reply.ref or ""), str(reply.author_id or "").strip(),
                           reply.author, owner, reply.text, channel.reply_epoch(reply))
        except ValueError:
            return _Decision("ignored", item)
        if owner:
            _reply_event(channel, reply, item["id"], project_id)
        return _Decision("desk", item)
    if (owner or collaborator) and str(reply.text or "").strip():
        if owner and project is None and intake_end is None:
            status, body = items.open_talk(item["id"], cfg)
            if status == 503:
                return _Decision("retry")
            project = body if status == 200 else None
        if project is not None:
            try:
                items.add_chat(project["id"], "owner" if owner else "collaborator", reply.text, via=channel.name,
                               ref=str(reply.ref or ""), sent_at=channel.reply_epoch(reply), author_id=author_id,
                               author=reply.author)
            except ValueError:
                return _Decision("ignored", item)
            _reply_event(channel, reply, item["id"], project["id"])
            return _Decision("chat", item)
    accepted = project is not None and project.get("state") != items.TALK
    ask_id = "" if accepted else str(item.get("ask_id", ""))
    return _Decision(_feedback(channel, reply, ask_id, project_id, item["id"]), item)


def handle_reply(channel: Channel, reply: Reply, cfg: dict) -> str:
    """Apply one reply (design sections 14 and 20). Returns "chat", "desk", "feedback", "own", "ignored" or
    "retry". A reply ref
    handled before is "ignored" and writes nothing. EV's own post is "own": marked handled, nothing else
    written. "retry": the state files could not be read (or items.open_talk said 503); nothing was written and
    the reply is not marked, so the caller must not move its cursor past it. Every other reply is marked
    handled. A reply in an unknown thread is "ignored". A reply of another person is feedback (and, on a running
    project with the front desk, also a desk message)."""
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
            outcome, _item = _Decision("retry")
        elif own:
            outcome, _item = _Decision("own")
        else:
            outcome, _item = _decide(channel, reply, cfg)
        if outcome == "retry":
            log.error("retry: %s thread %s reply %s (state not readable)", channel.name, reply.thread, reply.ref)
        else:
            state = rows.read_json(paths.cursors(), {})
            state[_handled_key(channel)] = (handled + [reply.ref])[-HANDLED_CAP:]
            rows.write_json(paths.cursors(), state)
    return outcome
