"""SlackViaApi: a Slack gate read and written through the Slack Web API with a bot token. No model call.

Owner ruling (2026-12-03, verbatim): "I think the reading of slack sessions can happen faster, since we don't need
an LLM to read now. Only when there's a change do we send the update to the front desk." He chose a Slack app
with a bot token (scopes channels:history, groups:history, channels:read, groups:read, chat:write, users:read;
files:read and files:write for the files of design 3.5).

token_path   where the bot token file is: config `slack_bot_token_file`, else `<state dir>/slack_bot_token`.
read_token   the token, or why it is refused: the file must be a regular file owned by this user with no group or
             other permission bits (mode 600 or 400), and hold one `xoxb-` token. The token is never logged,
             echoed, put in argv or put in the env of a child process: it goes only into the HTTP header here.
SlackApi     one Web API call over urllib (`call`), and paging (`pages`, `response_metadata.next_cursor`). HTTP 429
             (Retry-After) and `ok: false` raise SlackError (fail closed); after a 429 or `ratelimited` every call
             fails at once until the wait is over. An error names the method and Slack's error code only.
SlackViaApi  the channel: ingest (`conversations.history` from the cursor), replies (one `conversations.history`
             scan of the open threads' parents, then `conversations.replies` only for a thread whose
             `latest_reply` is newer than its mark: only a change is read), post (`chat.postMessage` in the thread),
             names (`users.info`, cached), files (design 3.5: a reply's `files` on `Reply.files`; download = GET
             of `url_private_download` with the bot token, scope files:read; upload = `files.getUploadURLExternal`,
             a POST of the bytes, `files.completeUploadExternal` in the thread, scope files:write). EV's own posts
             are skipped by author: a message whose `user` is the bot user or whose `bot_id` is the bot's (from
             `auth.test`, cached per channel object). The base keeps the ts check and the signature check behind it.
doctor_lines the `ev doctor` checks of the token: the file, `auth.test`, and that the bot is in the gate channel
             (`conversations.info`, `is_member`).
"""
import json
import logging
import os
import re
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from ev import paths
from ev.channels.base import Channel, Item, Reply
from ev.channels.slack import ts_key

BASE_URL = "https://slack.com/api/"
TIMEOUT_SECONDS = 20
PAGE_LIMIT = 200
MAX_PAGES = 10
DEFAULT_RETRY_SECONDS = 30
MAX_RETRY_SECONDS = 3600
TOKEN_PREFIX = "xoxb-"
# Messages that are no person's words: joins, topic changes, edits and deletes.
SKIP_SUBTYPES = {"channel_join", "channel_leave", "channel_topic", "channel_purpose", "channel_name",
                 "channel_archive", "channel_unarchive", "group_join", "group_leave", "group_topic",
                 "group_purpose", "group_name", "message_changed", "message_deleted", "message_replied",
                 "pinned_item", "unpinned_item", "reminder_add", "bot_add", "bot_remove"}
_MENTION = re.compile(r"<@([A-Z0-9]+)(?:\|[^>]*)?>")

log = logging.getLogger("ev.slack_api")


class SlackError(Exception):
    """A Web API call that did not give a good answer. The text never holds the token."""


def token_path(cfg: dict) -> Path:
    """The bot token file: config `slack_bot_token_file` (a `~` is expanded), else `<state dir>/slack_bot_token`."""
    given = cfg.get("slack_bot_token_file") if isinstance(cfg, dict) else ""
    return Path(given).expanduser() if isinstance(given, str) and given.strip() else paths.slack_bot_token()


def read_token(path: Path) -> tuple[str | None, str]:
    """(the token, "") or (None, why). Refused: a missing file, one that is not a regular file, one owned by another
    user, one with any group or other permission bit, and one that does not hold one `xoxb-` bot token."""
    path = Path(path)
    try:
        info = path.stat()
    except FileNotFoundError:
        return None, f"{path} does not exist"
    except OSError as error:
        return None, f"{path} cannot be read ({error.strerror})"
    if not stat.S_ISREG(info.st_mode):
        return None, f"{path} is not a regular file"
    if info.st_uid != os.getuid():
        return None, f"{path} is owned by uid {info.st_uid}, not by this user; it must be yours"
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        return None, f"{path} has mode {mode:o}, not 600; run chmod 600 {path}"
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None, f"{path} cannot be read"
    if not text.startswith(TOKEN_PREFIX) or any(c.isspace() for c in text):
        return None, f"{path} does not hold one bot token (one line that starts {TOKEN_PREFIX})"
    return text, ""


def _slack_url(what: str, url: str) -> None:
    """The bot token goes only to Slack: an https URL on slack.com or a subdomain. Else SlackError."""
    parts = urllib.parse.urlsplit(str(url or ""))
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not (host == "slack.com" or host.endswith(".slack.com")):
        raise SlackError(f"{what}: not a Slack https URL")


class _SlackRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect is followed only to a Slack https URL (`_slack_url`): the request carries the bot token. Any
    other target is refused as an HTTP error of the redirect's own status."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            _slack_url("redirect", newurl)
        except SlackError:
            raise urllib.error.HTTPError(req.full_url, code, "redirect refused: not a Slack https URL", headers,
                                         fp) from None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SlackRedirects)


def _urlopen(request: urllib.request.Request, timeout: float, limit: int | None = None) -> tuple[int, dict, bytes]:
    """The default HTTP layer: (status, headers, body). An HTTP error status is returned, not raised. With a
    `limit`, at most limit + 1 bytes of the body are read (the caller sees that it was too long). A redirect
    goes only to a Slack https URL (`_SlackRedirects`); another is returned as its redirect status."""
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status, dict(response.headers), (response.read(limit + 1) if limit is not None
                                                              else response.read())
    except urllib.error.HTTPError as error:
        with error:
            return error.code, dict(error.headers or {}), error.read() or b""


def _retry_seconds(value) -> int:
    try:
        seconds = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return DEFAULT_RETRY_SECONDS
    return min(max(seconds, 1), MAX_RETRY_SECONDS)


class SlackApi:
    """The Web API over urllib. `opener(request, timeout) -> (status, headers, body)` is the test seam."""

    def __init__(self, token_file: Path, opener=None, clock=time.time) -> None:
        self.token_file = Path(token_file)
        self.opener = opener or _urlopen
        self.clock = clock
        self.blocked_until = 0.0

    def call(self, method: str, params: dict, post: bool = False) -> dict:
        """One call. A read method goes as GET with query parameters, a write as POST with a JSON body. The
        answer when `ok` is true; else SlackError (fail closed)."""
        now = self.clock()
        if now < self.blocked_until:
            raise SlackError(f"{method}: rate limited; {self.blocked_until - now:.0f} s left to wait")
        token, why = read_token(self.token_file)
        if token is None:
            raise SlackError(f"bot token: {why}")
        headers = {"Authorization": f"Bearer {token}"}
        if post:
            headers["Content-Type"] = "application/json; charset=utf-8"
            request = urllib.request.Request(BASE_URL + method, data=json.dumps(params).encode("utf-8"),
                                             headers=headers, method="POST")
        else:
            query = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
            request = urllib.request.Request(BASE_URL + method + ("?" + query if query else ""), headers=headers,
                                             method="GET")
        try:
            status, answer_headers, body = self.opener(request, TIMEOUT_SECONDS)
        except (urllib.error.URLError, OSError, ValueError) as error:
            raise SlackError(f"{method}: network error ({type(error).__name__})") from None
        if status == 429:
            wait = _retry_seconds({k.lower(): v for k, v in (answer_headers or {}).items()}.get("retry-after"))
            self.blocked_until = self.clock() + wait
            raise SlackError(f"{method}: rate limited (HTTP 429); no call for {wait} s")
        if status != 200:
            raise SlackError(f"{method}: HTTP {status}")
        try:
            data = json.loads(body)
        except (ValueError, TypeError):
            raise SlackError(f"{method}: the answer is not JSON") from None
        if not isinstance(data, dict) or data.get("ok") is not True:
            error = str(data.get("error") if isinstance(data, dict) else "not an object")[:60]
            if error == "ratelimited":
                self.blocked_until = self.clock() + DEFAULT_RETRY_SECONDS
            raise SlackError(f"{method}: {error}")
        return data

    def _send(self, what: str, request: urllib.request.Request, limit: int | None = None) -> tuple[dict, bytes]:
        """One request to a file URL: (headers, body) for HTTP 200, else SlackError."""
        if limit is not None and self.opener is _urlopen:
            opener = lambda r, t: _urlopen(r, t, limit)  # noqa: E731
        else:
            opener = self.opener
        try:
            status, headers, body = opener(request, TIMEOUT_SECONDS)
        except (urllib.error.URLError, OSError, ValueError) as error:
            raise SlackError(f"{what}: network error ({type(error).__name__})") from None
        if status != 200:
            raise SlackError(f"{what}: HTTP {status}")
        return {k.lower(): str(v) for k, v in (headers or {}).items()}, body or b""

    def download(self, url: str, limit: int, html: bool = False) -> bytes:
        """GET a thread file's private URL with the bot token: its bytes, at most `limit` + 1 read (the caller
        checks the count). SlackError when the URL is not Slack's, on a failed call, and when Slack sends an HTML
        page for a file that is not HTML (`html` False: its login page; the token lacks files:read, so the error
        says missing_scope)."""
        _slack_url("download", url)
        token, why = read_token(self.token_file)
        if token is None:
            raise SlackError(f"bot token: {why}")
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"}, method="GET")
        headers, body = self._send("download", request, limit)
        if not html and headers.get("content-type", "").lower().startswith("text/html"):
            raise SlackError("download: missing_scope (Slack sent its login page, not the file)")
        return body

    def put_bytes(self, url: str, data: bytes) -> None:
        """POST a file's bytes to the upload URL that files.getUploadURLExternal gave. SlackError on a failure."""
        _slack_url("upload", url)
        request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/octet-stream"},
                                         method="POST")
        self._send("upload", request)

    def pages(self, method: str, params: dict, key: str, max_pages: int = MAX_PAGES) -> tuple[list, bool]:
        """Every page of a list method, following `response_metadata.next_cursor`: (the entries of `key`,
        True when pages were left after `max_pages`). Any failed page raises SlackError: nothing is half read."""
        out: list = []
        cursor = ""
        for _page in range(max_pages):
            data = self.call(method, {**params, "cursor": cursor})
            found = data.get(key)
            if not isinstance(found, list):
                raise SlackError(f"{method}: the answer has no {key} list")
            out += found
            meta = data.get("response_metadata") if isinstance(data.get("response_metadata"), dict) else {}
            cursor = meta.get("next_cursor") if isinstance(meta.get("next_cursor"), str) else ""
            if not cursor:
                return out, False
        return out, True


def unescape(text: str) -> str:
    """Slack's three escapes back to plain text."""
    return str(text or "").replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


_FENCE = re.compile(r"(```.*?```|`[^`\n]+`)", re.S)
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$", re.M)
_ITALIC = re.compile(r"(?<![*\w])\*(?![\s*])([^*\n]+?)(?<![\s*])\*(?![*\w])")
_BOLD = re.compile(r"\*\*(?!\s)(.+?)(?<!\s)\*\*")  # not __x__: that would break paths such as ev/__init__.py


def mrkdwn(text: str) -> str:
    """Markdown as agents and EV write it, to Slack mrkdwn: `# heading` and `**bold**` become `*bold*` (`__x__`
    is left as written), a single
    `*italic*` becomes `_italic_`. Code spans and code blocks are left as they are. Lists, links and the rest
    are left: Slack shows them as written."""
    def plain(part: str) -> str:
        part = _ITALIC.sub(r"_\1_", part)  # before bold: the bold pass writes *x*, which is not italic
        part = _BOLD.sub(r"*\1*", part)
        return _HEADING.sub(lambda m: f"*{m.group(1).strip('*')}*", part)
    out = []
    for i, piece in enumerate(_FENCE.split(str(text or ""))):
        is_code = i % 2 == 1  # the split's capture group puts each code span at an odd index
        out.append(piece if is_code else plain(piece))
    return "".join(out)


def escape(text: str) -> str:
    """Plain text for chat.postMessage: Slack's three escapes."""
    return str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _files_of(message: dict) -> list[dict]:
    """A message's files as {id, name, size, url, mimetype, filetype} (url: `url_private_download`, else
    `url_private`; mimetype and filetype as Slack gives them, "" when absent)."""
    found = message.get("files") if isinstance(message.get("files"), list) else []
    return [{"id": str(f.get("id") or ""), "name": str(f.get("name") or f.get("title") or ""),
             "size": f.get("size") if isinstance(f.get("size"), int) else None,
             "url": str(f.get("url_private_download") or f.get("url_private") or ""),
             "mimetype": str(f.get("mimetype") or ""), "filetype": str(f.get("filetype") or "")}
            for f in found if isinstance(f, dict)]


class SlackViaApi(Channel):
    """A Slack gate through the Web API with the bot token. `api` is the test seam. It reads with the bot token
    and drops bot messages, so a reply's author is proven: the owner's words act (`owner_words`)."""

    owner_words = True
    files = True

    def __init__(self, gate: dict, cfg: dict, driver=None, api: SlackApi | None = None) -> None:
        super().__init__(gate, cfg)
        self.api = api or SlackApi(token_path(cfg))
        self._me: dict | None = None
        self._names: dict[str, str] = {}

    # identity, names, intervals

    def identity(self) -> dict | None:
        """{user_id, bot_id} of the bot from `auth.test`, cached after the first good call; None (logged) when
        the call fails. Nothing is read or posted without it."""
        if self._me is None:
            try:
                data = self.api.call("auth.test", {})
            except SlackError as error:
                log.error("%s: auth.test failed: %s; nothing is read or posted", self.name, error)
                return None
            user_id = data.get("user_id") if isinstance(data.get("user_id"), str) else ""
            if not user_id:
                log.error("%s: auth.test gave no user_id; nothing is read or posted", self.name)
                return None
            self._me = {"user_id": user_id, "bot_id": data.get("bot_id") if isinstance(data.get("bot_id"), str)
                        else ""}
        return self._me

    def own(self, message: dict) -> bool:
        """True when the message is EV's own: its `user` is the bot user or its `bot_id` is the bot's."""
        me = self._me or {}
        return bool((me.get("user_id") and message.get("user") == me["user_id"])
                    or (me.get("bot_id") and message.get("bot_id") == me["bot_id"]))

    def _name(self, user_id: str) -> str:
        """The person's display name (`users.info`, cached); the id when it cannot be read."""
        if user_id not in self._names:
            try:
                user = self.api.call("users.info", {"user": user_id}).get("user") or {}
                profile = user.get("profile") if isinstance(user.get("profile"), dict) else {}
                name = next((n for n in (profile.get("display_name"), profile.get("real_name"), user.get("name"))
                             if isinstance(n, str) and n.strip()), "")
            except SlackError as error:
                log.warning("%s: users.info failed: %s; the id is the name", self.name, error)
                return user_id
            self._names[user_id] = name.strip() or user_id
        return self._names[user_id]

    def read_every(self, what: str) -> float:
        """Reads through the API are cheap: `slack_api_poll_seconds` for new messages and for threads alike."""
        value = self.cfg.get("slack_api_poll_seconds", 10)
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 10.0

    def wake_every(self) -> float | None:
        return self.read_every("ingest")

    def _mentioned(self, text: str) -> bool:
        """A real mention of the bot (`<@BOTID>`) counts like the gate's mention text."""
        me = self._me or {}
        return bool(me.get("user_id")) and any(hit == me["user_id"] for hit in _MENTION.findall(str(text or "")))

    def _reply_epoch(self, reply: Reply) -> float | None:
        key = ts_key(reply.ref)
        return None if key is None else key[0] + key[1] / 1e6

    def _person(self, message: dict) -> bool:
        """A message a person wrote: a dict with a ts and a user, not EV's own, no skipped subtype."""
        return (isinstance(message, dict) and ts_key(message.get("ts")) is not None
                and isinstance(message.get("user"), str) and bool(message["user"])
                and not self.own(message) and message.get("subtype") not in SKIP_SUBTYPES)

    # the hooks

    def _ingest(self, cursor: str) -> tuple[list[Item], str]:
        if self.identity() is None:
            return [], cursor
        params = {"channel": self.gate["channel"], "limit": PAGE_LIMIT,
                  "oldest": cursor if ts_key(cursor) else ""}
        try:
            messages, more = self.api.pages("conversations.history", params, "messages")
        except SlackError as error:
            log.error("%s: ingest failed: %s; the cursor stays", self.name, error)
            return [], cursor
        if more:
            log.warning("%s: ingest read %s pages and more are left; the oldest are passed", self.name, MAX_PAGES)
        fresh = [m for m in messages if isinstance(m, dict) and ts_key(m.get("ts")) is not None
                 and (ts_key(cursor) is None or ts_key(m["ts"]) > ts_key(cursor))]
        fresh.sort(key=lambda m: ts_key(m["ts"]))
        found = [Item(gate=self.name, ref=m["ts"], author_id=m["user"], author=self._name(m["user"]),
                      text=unescape(m.get("text", "")), link="", at=m["ts"]) for m in fresh
                 if self._person(m) and m.get("thread_ts") in (None, m["ts"])]
        return found, (fresh[-1]["ts"] if fresh else cursor)

    def _changed(self, threads: list[str], marks: dict) -> list[str] | None:
        """The threads to read: those whose parent's `latest_reply` is newer than the mark, and those whose parent
        the scan did not find (read to be safe). None when the scan failed."""
        oldest = min(threads, key=ts_key)
        params = {"channel": self.gate["channel"], "limit": PAGE_LIMIT, "oldest": oldest, "inclusive": "true"}
        try:
            parents, _more = self.api.pages("conversations.history", params, "messages")
        except SlackError as error:
            log.error("%s: thread scan failed: %s; nothing read", self.name, error)
            return None
        latest = {m["ts"]: str(m.get("latest_reply") or "") for m in parents
                  if isinstance(m, dict) and isinstance(m.get("ts"), str)}
        out = []
        for thread in threads:
            if thread not in latest:
                out.append(thread)
            elif ts_key(latest[thread]) is not None and (ts_key(str(marks.get(thread, ""))) is None
                                                        or ts_key(latest[thread]) > ts_key(str(marks[thread]))):
                out.append(thread)
        return out

    def _read_replies(self, threads: list[str], cursor: str) -> tuple[list[Reply], str]:
        if self.identity() is None:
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
        wanted = self._changed(every, marks)
        if wanted is None:
            return [], cursor
        found: list[Reply] = []
        new_marks = dict(marks)
        for thread in wanted:
            mark = str(marks.get(thread, ""))
            params = {"channel": self.gate["channel"], "ts": thread, "limit": PAGE_LIMIT,
                      "oldest": mark if ts_key(mark) else ""}
            try:
                messages, _more = self.api.pages("conversations.replies", params, "messages")
            except SlackError as error:
                log.error("%s: replies of thread %s not read: %s; its mark stays", self.name, thread, error)
                continue
            newest = mark
            for m in sorted((m for m in messages if isinstance(m, dict) and ts_key(m.get("ts")) is not None),
                            key=lambda m: ts_key(m["ts"])):
                if m["ts"] == thread or (ts_key(mark) is not None and ts_key(m["ts"]) <= ts_key(mark)):
                    continue
                newest = m["ts"]
                if self._person(m):
                    found.append(Reply(gate=self.name, thread=thread, ref=m["ts"], author_id=m["user"],
                                       author=self._name(m["user"]), text=unescape(m.get("text", "")), at=m["ts"],
                                       files=_files_of(m)))
            if ts_key(newest) is not None:
                new_marks[thread] = newest
        found.sort(key=lambda r: ts_key(r.ref))
        return found, json.dumps(new_marks, sort_keys=True)

    def _download(self, url: str, limit: int, html: bool = False) -> bytes | str:
        try:
            return self.api.download(url, limit, html)
        except SlackError as error:
            log.error("%s: file download failed: %s", self.name, error)
            return str(error)

    def _upload(self, thread: str, path: Path, name: str, text: str) -> str:
        """files.getUploadURLExternal (filename, length), a POST of the bytes to its upload_url, then
        files.completeUploadExternal in the thread with `text` as the initial comment. "" when sent, else why."""
        if self.identity() is None:
            return "auth.test failed"
        data = path.read_bytes()
        try:
            got = self.api.call("files.getUploadURLExternal", {"filename": name, "length": len(data)})
            url, file_id = got.get("upload_url"), got.get("file_id")
            if not isinstance(url, str) or not isinstance(file_id, str) or not file_id:
                return "files.getUploadURLExternal: no upload_url or file_id"
            self.api.put_bytes(url, data)
            done = {"files": [{"id": file_id, "title": name}], "channel_id": self.gate["channel"],
                    "thread_ts": thread}
            if text:
                done["initial_comment"] = escape(text)
            self.api.call("files.completeUploadExternal", done, post=True)
        except SlackError as error:
            return str(error)
        return ""

    def _post(self, thread: str, text: str) -> bool | str:
        """One `markdown` block (Slack renders Markdown and tables; spike S0) with the text escaped and not
        converted, and the mrkdwn `text` as the fallback. When Slack refuses the block (`invalid_blocks`,
        `msg_blocks_too_long`), the text alone is sent once more."""
        if self.identity() is None:
            return False
        payload = {"channel": self.gate["channel"], "thread_ts": thread, "text": escape(mrkdwn(text)),
                   "blocks": [{"type": "markdown", "text": escape(text)}], "unfurl_links": False,
                   "unfurl_media": False}
        try:
            try:
                data = self.api.call("chat.postMessage", payload, post=True)
            except SlackError as error:
                if "invalid_blocks" not in str(error) and "msg_blocks_too_long" not in str(error):
                    raise
                log.error("%s: block refused in thread %s (%s); sending the text alone", self.name, thread, error)
                payload.pop("blocks")
                data = self.api.call("chat.postMessage", payload, post=True)
        except SlackError as error:
            log.error("%s: post to thread %s not sent: %s", self.name, thread, error)
            return False
        ts = data.get("ts")
        return ts if isinstance(ts, str) and ts_key(ts) else True


def doctor_lines(cfg: dict, api: SlackApi | None = None) -> list[tuple[bool, str]]:
    """The checks of the bot token, as (passed, text). No token file is fine: Slack is then read through the
    connector. With a file: its mode and owner, `auth.test`, and for each Slack gate that the bot is a member of
    the channel (`conversations.info`)."""
    path = token_path(cfg)
    if not path.exists() and not path.is_symlink():
        return [(True, f"slack bot token: none at {path}; Slack is read through the connector "
                       "(one model call of about 200k tokens a read)")]
    token, why = read_token(path)
    if token is None:
        return [(False, f"slack bot token: {why}")]
    out: list[tuple[bool, str]] = [(True, f"slack bot token {path} (mode 600, yours)")]
    api = api or SlackApi(path)
    try:
        data = api.call("auth.test", {})
    except SlackError as error:
        return out + [(False, f"slack auth.test: {error}")]
    out.append((True, f"slack auth.test: bot user {data.get('user_id', '')} in team {data.get('team', '')}"))
    for gate in cfg.get("gates") or []:
        if not isinstance(gate, dict) or gate.get("kind") != "slack":
            continue
        channel = str(gate.get("channel") or "")
        try:
            info = api.call("conversations.info", {"channel": channel}).get("channel") or {}
        except SlackError as error:
            out.append((False, f"slack bot in channel {channel}: {error}"))
            continue
        if info.get("is_member") is True:
            out.append((True, f"slack bot in channel {channel}"))
        else:
            out.append((False, f"slack bot in channel {channel}: not a member; invite the app to the channel"))
    return out


def configured(cfg: dict) -> bool:
    """True when a bot token file exists at the configured place: the Slack gates then use the API (a file that
    is refused makes every call fail closed, and `ev doctor` says why); else the connector."""
    path = token_path(cfg)
    return path.exists() or path.is_symlink()


__all__ = ["SlackApi", "SlackError", "SlackViaApi", "configured", "doctor_lines", "escape", "read_token",
           "token_path", "unescape"]
