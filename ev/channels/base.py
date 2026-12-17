"""The channel base: the two-way adapter of a gate, and how a reply in a gate becomes a decision.

Channel       ingest, read_replies, reply_epoch, post, is_owner. The public methods hold every promise of
              design 5.8 and section 9; a subclass overrides only the hooks `_ingest`, `_read_replies`, `_post`,
              `_reply_epoch`.
FakeChannel   a channel with scripted items and replies; it records what it sends. For tests.
handle_reply  one reply becomes "chat" (an owner chat row), "word" (the owner's close, stop or restart acted),
              "desk" (a message for the project's front desk), "feedback" (a feedback row), "own" (EV's own
              post: marked, nothing else), "ignored", or "retry" (the state could not be read; the reply is not
              marked and must be offered again).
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
Files (design 3.5): a reply's files of the owner or a collaborator of an existing project are saved in the
project's `files/` folder before the lock is taken (`_attach`); the text the agent or the desk gets ends with one
line per file. Anyone else's files are only named. `Channel.upload` sends a file of the PI to the thread.
"""
import dataclasses
import hashlib
import logging
import math
import os
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

import ev
from ev import asks, items, paths, rows, titles

MAX_POST = 3000
HANDLED_CAP = 2000
POST_NEED = ("gate", "thread", "kind", "ask_id", "at")

NOW_PREFIX = "Now: "
_SIGNATURE = re.compile(r"(?:_Now: .+_ · )?Posted by EV \d[0-9A-Za-z.+-]*")
_NOW = re.compile(re.escape(NOW_PREFIX) + r".+")


OWNER_WORDS = ("close", "stop", "restart")
# One pair of these may surround an owner word: `close`, *close*, _close_.
WORD_MARKS = "`*_"
# Files in a thread (design 3.5): the caps are constants, not config.
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_FILES = 10
FILE_LINE = 100  # the most characters of a sent file's own first line (file_line)
FILE_READ = 64 * 1024  # file_line reads at most this much of the file
NEEDS_SCOPE = "missing_scope"
SCOPE_POSTS = {"read": "EV cannot read files here: the Slack app needs the scope files:read.",
               "write": "EV cannot send files here: the Slack app needs the scope files:write."}
NO_FILES = "this gate cannot read files"
# A `close` or `stop` word message saves no file: its files are only named.
WORD_FILES = "a close or stop message saves no file"
# The one post when the owner's word `restart` was refused (post key `restart_refused:<reply ref>`).
RESTART_REFUSED = "Not restarted: "
NO_SEND = "this gate cannot send files"


def owner_word(text: str) -> tuple[str, str]:
    """(word, rest) when the first line, stripped, lower-cased, minus one trailing "." or "!", then minus one pair
    of surrounding backticks, asterisks or underscores (EV's own posts show the word as `close`), is an owner word
    ("close", "stop", "restart"); rest is the lines after it, stripped. Else ("", text)."""
    first, _, rest = str(text or "").strip().partition("\n")
    word = first.strip().lower()
    if word[-1:] in (".", "!"):
        word = word[:-1]
    if len(word) > 2 and word[0] == word[-1] and word[0] in WORD_MARKS:
        word = word[1:-1]
    return (word, rest.strip()) if word in OWNER_WORDS else ("", text)


def cut_lines(text: str, room: int) -> str:
    """`text` when it fits in `room`; else its longest prefix that ends at a line end and fits. A single first
    line longer than `room` is cut at `room`."""
    if len(text) <= room:
        return text
    end = text.rfind("\n", 0, room + 1)
    return text[:end] if end > 0 else text[:room]


def file_line(data: bytes) -> str:
    """One line on what a text file is: its first Markdown heading, else its first line that is not empty, at most
    FILE_LINE characters (cut at a word). "" for a file that is not UTF-8 text."""
    head = data[:FILE_READ]
    if b"\0" in head:
        return ""
    try:
        text = head.decode("utf-8")
    except UnicodeDecodeError as error:
        if error.start < len(head) - 3:
            return ""
        text = head[:error.start].decode("utf-8")  # a character cut by FILE_READ
    lines = [" ".join(line.split()) for line in text.splitlines()]
    heading = next((line.lstrip("#").strip() for line in lines if re.match(r"#{1,6} \S", line)), "")
    return titles.clean(heading or next((line for line in lines if line), ""), FILE_LINE)


def now_line(state: str) -> str:
    """The state line a post body ends with ("Now: running."); `Channel.post` moves it onto the signature line."""
    return f"{NOW_PREFIX}{state}."


def _signed_body(text: str) -> str:
    """The text as sent: the body (at most MAX_POST characters, cut at a line end), then one last line, the
    signature, after a blank line when the body ends with a table row (Slack's markdown block would read the line
    as one more row). A body that ends with the state line (`now_line`) gives that line to the signature line,
    in italics: "_Now: running._ · Posted by EV <v>", one quiet line per post. A body of one line keeps it (the
    state is then the body)."""
    signature = f"Posted by EV {ev.version()}"
    lines = str(text or "").rstrip().split("\n")
    if lines[-1].strip() == signature:
        lines = lines[:-1]
    footer = signature
    if len(lines) > 1 and _NOW.fullmatch(lines[-1].strip()):
        footer = f"_{lines[-1].strip()}_ · {signature}"
        lines = lines[:-1]
    body = cut_lines("\n".join(lines), MAX_POST)
    joint = "\n\n" if body.rsplit("\n", 1)[-1].lstrip().startswith("|") else "\n"
    return body + joint + footer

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
    files: list = field(default_factory=list)  # {id, name, size, url, mimetype, filetype} of each file it holds


def _is_html(file: dict) -> bool:
    """True when Slack says the file itself is HTML (its mimetype text/html, or its filetype html)."""
    return (str(file.get("mimetype") or "").lower().startswith("text/html")
            or str(file.get("filetype") or "").lower() == "html")


def size_text(size) -> str:
    """A byte count in words: "512 bytes", "3.4 KB", "1.2 MB"."""
    size = int(size) if isinstance(size, (int, float)) and not isinstance(size, bool) else 0
    if size < 1024:
        return f"{size} bytes"
    return f"{size / 1024:.1f} KB" if size < 1024 * 1024 else f"{size / (1024 * 1024):.1f} MB"


class Channel:
    """The base. Public methods hold the promises; `_ingest`, `_read_replies`, `_post`, `_reply_epoch` are the
    hooks. `owner_words`: True only when the channel proves who wrote a reply, so the owner's `close`, `stop` and
    `restart` may act (design 3.1, C4)."""

    owner_words = False
    files = False  # True when the channel can read and send files (design 3.5; F7: the connector cannot)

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
        return self._send(item, [(kind, ask_id, text)], None)

    def post_many(self, item: dict, parts: list[tuple[str, str, str]], state: str) -> bool:
        """Send several posts of one thread as one message: one pass of the runner tells a thread once (design
        section 26). `parts` are (kind, ask_id, body) in order; the bodies are joined by a blank line and the
        state line (`now_line`) ends the message. A part that `post` would refuse (its key was sent before, or
        the item is not open for its kind) is left out. Each part sent has its own rows in posts.jsonl (its key
        and its own body; the `ok` row holds the one message's `ref`), so it is still sent once per key. The
        caller keeps the bodies within MAX_POST. False when no part was sent."""
        if self.gate.get("post") is not True:
            return False
        return self._send(item, parts, str(state))

    def _send(self, item: dict, parts: list[tuple[str, str, str]], state: str | None) -> bool:
        """One message for these parts (`post`: one part, sent as its text, and `state` None; `post_many`: the
        bodies and the state line). The one place that keeps "once per key" and writes posts.jsonl."""
        opened = [(self._open(item, str(kind)), str(kind), str(ask_id), str(body)) for kind, ask_id, body in parts]
        opened = [part for part in opened if part[0] is not None]
        if not opened:
            return False
        thread = str(opened[0][0]["ref"])
        keep: list[tuple[tuple[str, str, str, str], str]] = []
        with rows.locked():
            found, bad = rows.read_rows(paths.posts(), POST_NEED)
            if bad:
                log.error("post refused: %s line %s is bad (%s)", bad[0]["file"], bad[0]["line"], bad[0]["why"])
                return False
            used = {(r["gate"], r["thread"], r["kind"], r["ask_id"]) for r in found}
            for _stored, kind, ask_id, body in opened:
                key = (self.name, thread, kind, ask_id)
                if key in used:
                    continue
                used.add(key)
                keep.append((key, body))
            if not keep:
                return False
            if state is None:
                sent = _signed_body(keep[0][1])
                keep = [(keep[0][0], sent)]
            else:
                joined = "\n\n".join(body.strip("\n") for _key, body in keep)
                last = joined.rsplit("\n", 1)[-1].lstrip()
                sent = _signed_body(joined + ("\n\n" if last.startswith("|") else "\n") + now_line(state))
            for key, body in keep:
                rows.append(paths.posts(), {"gate": key[0], "thread": thread, "kind": key[2], "ask_id": key[3],
                                            "text": body, "at": rows.now(), "ok": None})
        first = keep[0][0]
        try:
            result = self._post(thread, sent)
        except Exception as error:
            log.error("post raised %s: gate %s, thread %s, kind %s, ask %s", type(error).__name__, *first)
            result = False
        ok = bool(result)
        if not ok:
            log.error("post not sent: gate %s, thread %s, kind %s, ask %s", *first)
        for key, body in keep:
            row = {"gate": key[0], "thread": thread, "kind": key[2], "ask_id": key[3], "text": body,
                   "at": rows.now(), "ok": ok}
            if ok and isinstance(result, str):
                row["ref"] = result
            rows.append(paths.posts(), row)
        return ok

    def scope_post(self, item: dict, need: str, why: str) -> None:
        """Slack refused files for a missing scope (`need`: read or write): one post per thread says which scope
        the app needs (the post key dedupes it), and one log line."""
        log.error("%s: files cannot be %s: %s; the Slack app needs the scope files:%s", self.name,
                  "read" if need == "read" else "sent", why, need)
        self.post(item, "files_scope", need, SCOPE_POSTS[need])

    def save_file(self, file: dict, dest: Path) -> str:
        """Save one thread file at `dest` (mode 0600): "" when saved, else why not. Refused: a channel that cannot
        read files, a file over MAX_FILE_BYTES by Slack's size or by the bytes read, a failed download."""
        if not self.files:
            return NO_FILES
        size = file.get("size")
        if isinstance(size, (int, float)) and not isinstance(size, bool) and size > MAX_FILE_BYTES:
            return f"over {size_text(MAX_FILE_BYTES)}"
        got = self._download(str(file.get("url") or ""), MAX_FILE_BYTES, _is_html(file))
        if isinstance(got, str):
            return got or "the download failed"
        if len(got) > MAX_FILE_BYTES:
            return f"over {size_text(MAX_FILE_BYTES)}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(dest.parent, 0o700)
        part = dest.with_name(dest.name + ".part")
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(got)
        os.replace(part, dest)
        return ""

    def upload(self, item: dict, path: Path, name: str, text: str) -> bool:
        """Send a file of the PI in the thread of a stored item of this gate (design 3.5, F4-F5). A `file` row in
        posts.jsonl (name, size, sha256) is written before the send, a second with `ok` after it; a sent file gets
        an event of kind `file`. A missing scope gets the one scope post. False when nothing was sent. With no
        `text`, the file's own first line goes with it (`file_line`; p16: 17 of 17 file posts were a bare name)."""
        if not self.files:
            log.error("%s: upload of %s refused: %s", self.name, name, NO_SEND)
            return False
        if self.gate.get("post") is not True:
            return False
        stored = self._open(item, "file")
        if stored is None:
            return False
        try:
            data = Path(path).read_bytes()
        except OSError as error:
            log.error("%s: upload of %s: the file cannot be read (%s)", self.name, name, error.strerror)
            return False
        thread = str(stored["ref"])
        text = str(text or "").strip() or file_line(data)
        row = {"gate": self.name, "thread": thread, "kind": "file", "ask_id": f"file:{secrets.token_hex(6)}",
               "text": f"File: {name}" + (f": {text}" if text else ""), "name": str(name), "size": len(data),
               "sha256": hashlib.sha256(data).hexdigest()}
        with rows.locked():
            rows.append(paths.posts(), {**row, "at": rows.now(), "ok": None})
        try:
            why = self._upload(thread, Path(path), str(name), text)
        except Exception as error:
            why = f"upload raised {type(error).__name__}"
        ok = why == ""
        rows.append(paths.posts(), {**row, "at": rows.now(), "ok": ok})
        if not ok:
            log.error("file not sent: gate %s, thread %s, %s: %s", self.name, thread, name, why)
            if NEEDS_SCOPE in why:
                self.scope_post(stored, "write", why)
            return False
        project = _project_of(stored)
        items.add_event(stored["id"], project["id"] if project else "", "file",
                        f"{items.FILE_SENT}{name}.", items.AGENT, row["ask_id"])
        return True

    def _download(self, url: str, limit: int, html: bool = False) -> bytes | str:
        """The hook: the bytes of a thread file (at most `limit` read), else why not. `html`: the file itself is
        HTML, so an HTML answer is the file, not a login page."""
        return NO_FILES

    def _upload(self, thread: str, path: Path, name: str, text: str) -> str:
        """The hook: send the file in the thread with `text` as its comment. "" when sent, else why not."""
        return NO_SEND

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
    """The effect of one reply: its outcome, its item, and a post to send in its thread after the lock ("" for
    none; the refusal of a `restart` word)."""
    outcome: str
    item: dict | None = None
    post: str = ""


DESK_STATES = ("start", "run", items.TALK)


def _desk_on(channel: Channel, project: dict | None, cfg: dict) -> bool:
    """True when the project has a front desk: it talks (before the start) or runs (start or run), the gate posts
    (the desk answers in the thread) and `front_desk` is on."""
    return (project is not None and project.get("state") in DESK_STATES and channel.gate.get("post") is True
            and cfg.get("front_desk", True) is True)


def _owner_word(channel: Channel, reply: Reply, item: dict, project: dict | None) -> _Decision | None:
    """The owner's word acts (design 3.1 C4, 3.2 R2; owner rulings R2, R6) on a channel with `owner_words`:
    `close` or `stop` on a project in start or run closes it (done or stopped), and the lines after the word are
    kept as the reason: an owner chat row born answered (the page shows it; no agent gets it). `restart` on a done
    or stopped project restarts it, the lines after the word its chat text; a refusal is logged and its reason is
    posted once in the thread ("Not restarted: <reason>"); nothing else is written. None in any other case: the
    reply is routed as usual. The caller has checked that the owner wrote it."""
    if not channel.owner_words or project is None:
        return None
    word, rest = owner_word(reply.text)
    state = project.get("state")
    if word in ("close", "stop") and state in ("start", "run"):
        _reply_event(channel, reply, item["id"], project["id"])
        items.close_project(project["id"], "done" if word == "close" else "stopped", f"word:{reply.ref}")
        if rest:
            items.add_chat(project["id"], "owner", rest, via=channel.name, ref=str(reply.ref or ""),
                           sent_at=channel.reply_epoch(reply), answered=True)
        return _Decision("word", item)
    if word == "restart" and state in items.CLOSED:
        status, body = items.restart(project["id"], rest, channel.name, str(reply.ref or ""))
        if status != 200:
            why = str(body.get("error", "") if isinstance(body, dict) else "").strip() or f"status {status}"
            log.error("restart word refused: %s project %s reply %s: %s %s", channel.name, project["id"], reply.ref,
                      status, why)
            return _Decision("word", item, f"{RESTART_REFUSED}{why}")
        return _Decision("word", item)
    return None


def _attach(channel: Channel, reply: Reply, save: bool = True) -> tuple[str, list[dict]]:
    """The files of a reply (design 3.5, F1-F3; called before the lock, so a download never holds it): the reply's
    text with one line per file at its end, and the saved files as {path, name, size}. A file of the owner or a
    collaborator of an existing project (any state, also `talk`) is saved (at most MAX_FILES a message); anyone
    else's file, one of a message that must save none (`save` False: the owner's `close` or `stop`), and one that
    was not saved, is named with the reason. A missing scope gets the one scope post. A reply handled before
    saves nothing."""
    if not reply.files:
        return reply.text, []
    try:
        handled = rows.read_json(paths.cursors(), {}).get(_handled_key(channel))
    except (ValueError, AttributeError):
        handled = None
    if isinstance(handled, list) and reply.ref in handled:
        return reply.text, []
    item = items.item_by_ref(channel.name, reply.thread)
    project = _project_of(item) if item is not None else None
    author_id = str(reply.author_id or "").strip()
    steers = project is not None and (channel.is_owner(reply)
                                      or (bool(author_id) and author_id in items.collaborators(project)))
    lines, saved = [], []
    for n, file in enumerate(reply.files):
        name = str(file.get("name") or file.get("id") or "file")[:200]
        if not steers:
            why = "no project yet" if project is None else "only the owner's and collaborators' files are saved"
        elif not save:
            why = WORD_FILES
        elif n >= MAX_FILES:
            why = f"at most {MAX_FILES} files a message are saved"
        else:
            try:
                dest = paths.saved_file(project["id"], str(file.get("id") or ""), name)
            except ValueError as error:
                why = str(error)
            else:
                why = channel.save_file(file, dest)
                if NEEDS_SCOPE in why:
                    channel.scope_post(item, "read", why)
                    why = "the Slack app needs the scope files:read"
                if not why:
                    size = dest.stat().st_size
                    saved.append({"path": str(dest), "name": name, "size": size})
                    lines.append(f"File: {dest} ({name}, {size_text(size)})")
                    continue
        lines.append(f"File not saved: {name} ({why})")
    tail = "\n".join(lines)
    body = str(reply.text or "").strip()[:items.MAX_CHAT - len(tail) - 2]
    return (body + "\n\n" + tail if body else tail), saved


def _decide(channel: Channel, reply: Reply, cfg: dict, saved: list | None = None) -> _Decision:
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
    word = _owner_word(channel, reply, item, project) if owner else None
    if word is not None:
        return word
    if (_desk_on(channel, project, cfg) and str(reply.text or "").strip()
            and not (talking and (owner or collaborator))):
        if not owner:
            _feedback(channel, reply, "", project_id, item["id"])
        try:
            items.add_desk(project_id, channel.name, str(reply.ref or ""), str(reply.author_id or "").strip(),
                           reply.author, owner, reply.text, channel.reply_epoch(reply), files=saved)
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
                               author=reply.author, files=saved)
            except ValueError:
                return _Decision("ignored", item)
            _reply_event(channel, reply, item["id"], project["id"])
            return _Decision("chat", item)
    accepted = project is not None and project.get("state") != items.TALK
    ask_id = "" if accepted else str(item.get("ask_id", ""))
    return _Decision(_feedback(channel, reply, ask_id, project_id, item["id"]), item)


def handle_reply(channel: Channel, reply: Reply, cfg: dict) -> str:
    """Apply one reply (design sections 14 and 20). Returns "chat", "word", "desk", "feedback", "own", "ignored" or
    "retry". "word": the owner's exact `close`, `stop` or `restart` acted on the project (`_owner_word`). A reply
    ref handled before is "ignored" and writes nothing. EV's own post is "own": marked handled, nothing else
    written. "retry": the state files could not be read (or items.open_talk said 503); nothing was written and
    the reply is not marked, so the caller must not move its cursor past it. Every other reply is marked
    handled. A reply in an unknown thread is "ignored". A reply of another person is feedback (and, on a running
    project with the front desk, also a desk message). The owner's word is read first: a `close` or `stop`
    message saves no file (its files are named); every other reply's files, also a `restart` message's (their
    `File:` lines reach the PI in the restart text), are saved first, outside the lock (`_attach`): a download may
    take seconds. A refused `restart` gets its one post after the lock."""
    word = owner_word(reply.text)[0] if channel.owner_words and channel.is_owner(reply) else ""
    text, saved = _attach(channel, reply, save=word not in ("close", "stop"))
    after = _Decision("ignored")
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
            after = _Decision("retry")
        elif own:
            after = _Decision("own")
        else:
            after = _decide(channel, dataclasses.replace(reply, text=text), cfg, saved)
        outcome = after.outcome
        if outcome == "retry":
            log.error("retry: %s thread %s reply %s (state not readable)", channel.name, reply.thread, reply.ref)
        else:
            state = rows.read_json(paths.cursors(), {})
            state[_handled_key(channel)] = (handled + [reply.ref])[-HANDLED_CAP:]
            rows.write_json(paths.cursors(), state)
    if after.post and after.item is not None:
        channel.post(after.item, "word", f"restart_refused:{reply.ref}", after.post)
    return outcome
