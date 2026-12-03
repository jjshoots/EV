"""SlackViaClaude: a Slack gate read and written through the owner's Slack connector, one one-shot turn each.

Each operation is one `driver.one_shot` with a fixed option set: the read set (the connector's read tools
only) for ingest and replies, the post set (the send tool only) for a post. The prompt says which tool to
call with which arguments and to reply `done`. Facts come only from `turn.tool_results`, parsed in code;
the model's text is never read. Anything of the expected tool that does not parse is dropped with one logged
line (fail closed): for ingest, the whole read is empty with the cursor unchanged; for replies, per thread,
that thread gives no replies and keeps its mark, and the threads that parsed are read.
"""
import json
import logging
import re

import ev
from ev import driver as driver_module
from ev.channels.base import Channel, Item, Reply

READ_CHANNEL = "slack_read_channel"
READ_THREAD = "slack_read_thread"
SEND = "slack_send_message"
INGEST_LIMIT = 50
MAX_THREADS = 20
NEXT = "_next"

log = logging.getLogger("ev.slack")

_TS = re.compile(r"(\d+)\.(\d+)")
_MESSAGE = re.compile(r"=== Message from (.*) \(([A-Za-z0-9]+)\) at (.+?) ===")
_FROM = re.compile(r"From: (.*) \(([A-Za-z0-9]+)\)")
_TIME = re.compile(r"Time: (.+)")
_MESSAGE_TS = re.compile(r"Message TS: (\d+\.\d+)")
_CHANNEL_LINE = re.compile(r"Channel: .*")
_PARENT = re.compile(r"=== THREAD PARENT MESSAGE ===")
_REPLIES = re.compile(r"=== THREAD REPLIES \(\d+ total\) ===")
_REPLY = re.compile(r"--- Reply \d+ of \d+ ---")
_NO_REPLIES = re.compile(r"No thread messs?ages")
_THREAD_TAIL = re.compile(r"Thread: \d+ repl(?:y|ies) \(latest: .*\)")
_REACTIONS_TAIL = re.compile(r"Reactions: .*")
_SENT_USING_TAIL = re.compile(r"\*Sent using\* .*")
_EMAIL = re.compile(r"\s*<[^<>]*>\s*$")


def ts_key(ts: str) -> tuple[int, int] | None:
    """A Slack ts as (seconds, microseconds), compared as integers; None when it is not a ts."""
    hit = _TS.fullmatch(str(ts or "").strip())
    if not hit:
        return None
    return int(hit.group(1)), int(hit.group(2)[:6].ljust(6, "0"))


def _newer(ts: str, than: str) -> bool:
    mine, other = ts_key(ts), ts_key(than)
    return mine is not None and (other is None or mine > other)


def _name(text: str) -> str:
    return _EMAIL.sub("", text).strip()


def _body(lines: list[str]) -> str:
    """The message text: the `>` lines with the marker removed, without the connector's tail lines (the
    reactions and thread lines of the read tool, then the "*Sent using* <@U...|Claude>" line that the send
    tool adds to a message it sends)."""
    body = list(lines)
    if body and _REACTIONS_TAIL.fullmatch(body[-1]):
        body.pop()
    if body and _THREAD_TAIL.fullmatch(body[-1]):
        body.pop()
    if body and _SENT_USING_TAIL.fullmatch(body[-1]):
        body.pop()
    return "\n".join(body).strip("\n")


def _quoted(line: str) -> str:
    return line[2:] if line.startswith("> ") else line[1:]


def _finish(message: dict | None, out: list[dict]) -> bool:
    """Close one message into `out`. False when it lacks an author id or a ts."""
    if message is None:
        return True
    if not message.get("author_id") or not message.get("ts"):
        return False
    out.append({"author": message["author"], "author_id": message["author_id"], "ts": message["ts"],
                "text": _body(message["lines"]), "at": message.get("at", "")})
    return True


def parse_channel(text: str) -> list[dict] | None:
    """The messages of a slack_read_channel "messages" text, each {author, author_id, ts, text, at}.
    None when any line is not in the known format."""
    if not isinstance(text, str):
        return None
    out: list[dict] = []
    message: dict | None = None
    seen_any = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line:
            continue
        header = _MESSAGE.fullmatch(line)
        if header:
            if not _finish(message, out):
                return None
            message = {"author": _name(header.group(1)), "author_id": header.group(2), "at": header.group(3),
                       "ts": "", "lines": []}
            seen_any = True
        elif _CHANNEL_LINE.fullmatch(line) and not seen_any:
            continue
        elif message is not None and _MESSAGE_TS.fullmatch(line) and not message["ts"] and not message["lines"]:
            message["ts"] = _MESSAGE_TS.fullmatch(line).group(1)
        elif line.startswith(">") and message is not None and message["ts"]:
            message["lines"].append(_quoted(line))
        else:
            return None
    if not _finish(message, out):
        return None
    return out


def parse_thread(text: str) -> list[dict] | None:
    """The parent and replies of a slack_read_thread "messages" text, each {author, author_id, ts, text, at}.
    A thread with no replies ends with the line "No thread messsages" (the connector's spelling) after the
    parent; nothing may follow it. None when any line is not in the known format."""
    if not isinstance(text, str):
        return None
    out: list[dict] = []
    message: dict | None = None
    closed = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line:
            continue
        if closed:
            return None
        if _NO_REPLIES.fullmatch(line) and not out and message is not None and message["lines"]:
            if not _finish(message, out):
                return None
            message, closed = None, True
        elif _PARENT.fullmatch(line) or _REPLY.fullmatch(line):
            if not _finish(message, out):
                return None
            message = {"author": "", "author_id": "", "at": "", "ts": "", "lines": []}
        elif _REPLIES.fullmatch(line):
            if not _finish(message, out):
                return None
            message = None
        elif message is not None and not message["lines"] and _FROM.fullmatch(line) and not message["author_id"]:
            hit = _FROM.fullmatch(line)
            message["author"], message["author_id"] = _name(hit.group(1)), hit.group(2)
        elif message is not None and not message["lines"] and _TIME.fullmatch(line) and not message["at"]:
            message["at"] = _TIME.fullmatch(line).group(1)
        elif message is not None and not message["lines"] and _MESSAGE_TS.fullmatch(line) and not message["ts"]:
            message["ts"] = _MESSAGE_TS.fullmatch(line).group(1)
        elif line.startswith(">") and message is not None and message["ts"]:
            message["lines"].append(_quoted(line))
        else:
            return None
    if not _finish(message, out):
        return None
    return out


def tool_payload(result: dict) -> str | None:
    """The "messages" text of one Slack read tool result; None when it is not a good result of a read tool."""
    if not isinstance(result, dict):
        return None
    name = result.get("tool_name")
    if not isinstance(name, str) or not (name.endswith(READ_CHANNEL) or name.endswith(READ_THREAD)):
        return None
    if result.get("is_error") is True:
        return None
    content = result.get("content")
    if isinstance(content, list):
        if len(content) != 1 or not isinstance(content[0], dict) or content[0].get("type") != "text":
            return None
        content = content[0].get("text")
    if not isinstance(content, str):
        return None
    try:
        data = json.loads(content)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("messages"), str):
        return None
    return data["messages"]


def _prompt(name: str, values: dict[str, str]) -> str:
    """A prompt file with its placeholders replaced, in the given order."""
    text = (ev.root() / "ev" / "prompts" / name).read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def _fence(text: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


class SlackViaClaude(Channel):
    """A Slack gate through the owner's Slack connector, driven by one-shot turns."""

    def __init__(self, gate: dict, cfg: dict, driver) -> None:
        super().__init__(gate, cfg)
        self.driver = driver
        self._warned = False

    def _reply_epoch(self, reply: Reply) -> float | None:
        """A Slack reply's ref is its message ts: the epoch seconds when it was written."""
        key = ts_key(reply.ref)
        return None if key is None else key[0] + key[1] / 1e6

    def _tool(self, suffix: str) -> str:
        """The configured tool name that ends with the suffix, or "" (logged once) when init has not learned it."""
        slack = self.cfg.get("slack") or {}
        names = list(slack.get("read_tools") or []) if suffix != SEND else [slack.get("send_tool") or ""]
        found = next((n for n in names if isinstance(n, str) and n.endswith(suffix)), "")
        if not slack.get("server_key") or not found:
            if not self._warned:
                log.error("%s: the Slack connector is not set up in config (run init); nothing is read or sent",
                          self.name)
                self._warned = True
            return ""
        return found

    def _results(self, turn, suffix: str, what: str) -> list[dict] | None:
        """The tool results of the expected tool for this channel. None (logged) when the turn failed."""
        if not turn.ok:
            log.error("%s: %s turn failed: %s", self.name, what, str(turn.error)[:200])
            return None
        out = []
        for result in turn.tool_results or []:
            if not isinstance(result, dict) or not str(result.get("tool_name", "")).endswith(suffix):
                continue
            tool_input = result.get("tool_input") if isinstance(result.get("tool_input"), dict) else {}
            if tool_input.get("channel_id") != self.gate["channel"]:
                log.error("%s: %s result for another channel dropped", self.name, what)
                continue
            out.append(result)
        return out

    def _ingest(self, cursor: str) -> tuple[list[Item], str]:
        tool = self._tool(READ_CHANNEL)
        if not tool:
            return [], cursor
        oldest = f"- `oldest`: `{cursor}`\n" if ts_key(cursor) else ""
        prompt = _prompt("slack_ingest.md", {"TOOL": tool, "CHANNEL": self.gate["channel"],
                                             "LIMIT": str(INGEST_LIMIT), "OLDEST_LINE": oldest})
        opts = driver_module.slack_read_opts(self.cfg, self.gate["channel"])
        turn = self.driver.one_shot(prompt, f"slack ingest {self.name}", opts)
        results = self._results(turn, READ_CHANNEL, "ingest")
        if results is None:
            return [], cursor
        seen: dict[str, dict] = {}
        for result in results:
            payload = tool_payload(result)
            messages = parse_channel(payload) if payload is not None else None
            if messages is None:
                log.error("%s: ingest result not in the known format; nothing read", self.name)
                return [], cursor
            for message in messages:
                seen.setdefault(message["ts"], message)
        fresh = sorted((m for m in seen.values() if _newer(m["ts"], cursor)), key=lambda m: ts_key(m["ts"]))
        found = [Item(gate=self.name, ref=m["ts"], author_id=m["author_id"], author=m["author"], text=m["text"],
                      link="", at=m["at"]) for m in fresh]
        return found, (fresh[-1]["ts"] if fresh else cursor)

    def _read_replies(self, threads: list[str], cursor: str) -> tuple[list[Reply], str]:
        tool = self._tool(READ_THREAD)
        if not tool:
            return [], cursor
        try:
            marks = json.loads(cursor) if cursor else {}
        except ValueError:
            marks = None
        if not isinstance(marks, dict):
            log.error("%s: replies cursor is not a JSON object; nothing read", self.name)
            return [], cursor
        every = sorted((t for t in dict.fromkeys(str(t) for t in threads) if ts_key(t)), key=ts_key)
        if not every:
            return [], cursor
        start = marks.get(NEXT)
        start = start % len(every) if isinstance(start, int) and not isinstance(start, bool) and start >= 0 else 0
        count = min(MAX_THREADS, len(every))
        wanted = [every[(start + n) % len(every)] for n in range(count)]
        prompt = _prompt("slack_replies.md", {"TOOL": tool, "CHANNEL": self.gate["channel"],
                                              "THREADS": "\n".join(f"- `{t}`" for t in wanted)})
        opts = driver_module.slack_read_opts(self.cfg, self.gate["channel"])
        turn = self.driver.one_shot(prompt, f"slack replies {self.name}", opts)
        results = self._results(turn, READ_THREAD, "replies")
        if results is None:
            return [], cursor
        found: dict[tuple[str, str], Reply] = {}
        failed: set[str] = set()
        parsed = 0
        for result in results:
            thread = str(result["tool_input"].get("message_ts", ""))
            if thread not in wanted:
                log.error("%s: replies result for a thread that was not asked for dropped", self.name)
                continue
            payload = tool_payload(result)
            messages = parse_thread(payload) if payload is not None else None
            if messages is None:
                if thread not in failed:
                    log.error("%s: replies result of thread %s not in the known format; that thread not read",
                              self.name, thread)
                failed.add(thread)
                continue
            parsed += 1
            for m in messages:
                if m["ts"] == thread or not _newer(m["ts"], str(marks.get(thread, ""))):
                    continue
                found.setdefault((thread, m["ts"]), Reply(gate=self.name, thread=thread, ref=m["ts"],
                                                          author_id=m["author_id"], author=m["author"],
                                                          text=m["text"], at=m["at"]))
        if failed and not parsed:
            log.error("%s: no replies result parsed; the whole read is empty", self.name)
            return [], cursor
        replies = sorted((r for r in found.values() if r.thread not in failed), key=lambda r: ts_key(r.ref))
        new_marks = dict(marks)
        new_marks[NEXT] = (start + count) % len(every)
        for reply in replies:
            if _newer(reply.ref, str(new_marks.get(reply.thread, ""))):
                new_marks[reply.thread] = reply.ref
        return replies, json.dumps(new_marks, sort_keys=True)

    def _post(self, thread: str, text: str) -> bool | str:
        tool = self._tool(SEND)
        if not tool:
            return False
        fence = _fence(text)
        prompt = _prompt("slack_post.md", {"TOOL": tool, "CHANNEL": self.gate["channel"], "THREAD": thread,
                                           "FENCE": fence, "TEXT": text})
        opts = driver_module.slack_post_opts(self.cfg, self.gate["channel"])
        turn = self.driver.one_shot(prompt, f"slack post {self.name}", opts)
        why = self._post_problem(turn, tool, thread, text)
        if why:
            log.error("%s: post to thread %s counted as not sent: %s", self.name, thread, why)
            return False
        return self._sent_ts(turn, tool) or True

    def _sent_ts(self, turn, tool: str) -> str:
        """The ts of the posted message from the one good send result (`message_context.message_ts`, in this
        channel), or "" when the result does not give it."""
        send = next(r for r in turn.tool_results if isinstance(r, dict) and r.get("tool_name") == tool
                    and r.get("is_error") is not True)
        content = send.get("content")
        if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
            content = content[0].get("text")
        try:
            data = json.loads(content) if isinstance(content, str) else None
        except ValueError:
            return ""
        context = data.get("message_context") if isinstance(data, dict) else None
        if not isinstance(context, dict) or context.get("channel_id") != self.gate["channel"]:
            return ""
        ts = context.get("message_ts")
        return ts if isinstance(ts, str) and ts_key(ts) else ""

    def _post_problem(self, turn, tool: str, thread: str, text: str) -> str:
        """Why a post turn does not prove the exact post, or "" when it does."""
        if not turn.ok:
            return "the turn failed"
        sends = [r for r in turn.tool_results or [] if isinstance(r, dict) and r.get("tool_name") == tool
                 and r.get("is_error") is not True]
        if len(sends) != 1:
            return f"{len(sends)} good send results, not exactly one"
        tool_input = sends[0].get("tool_input") if isinstance(sends[0].get("tool_input"), dict) else {}
        if tool_input.get("channel_id") != self.gate["channel"]:
            return "sent to another channel"
        if tool_input.get("thread_ts") != thread:
            return "not sent in the thread"
        want = text.rstrip()
        if not any(isinstance(v, str) and v.rstrip() == want for v in tool_input.values()):
            return "the text sent is not the text given"
        return ""


__all__ = ["SlackViaClaude", "parse_channel", "parse_thread", "tool_payload", "ts_key"]
