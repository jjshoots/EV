"""Files in Slack research threads (design 3.5, F1-F8; owner ask 5, 2026-12-08).

A fake HTTP layer only: no network. Each test uses a temp EV_HOME and its own token file.
"""
import contextlib
import hashlib
import io
import json
import logging
import os
import stat
import urllib.parse
from pathlib import Path
from unittest import mock

from ev import cli, config, items, paths, rows, runner
from ev.channels import FakeChannel, Reply, base, handle_reply
from ev.channels.slack_api import SlackApi, SlackViaApi
from tests.fakes import EvCase, make_repo
from tests.test_slack_api import AUTH, TOKEN, USERS, msg, write_token

OWNER = "U0001"
WILSON = "U08PE0KQJKX"
OTHER = "U0OTHER1"
THREAD = "1700.000001"
GATE = {"kind": "slack", "channel": "tides", "owner_user_id": OWNER, "mention": "", "post": True}
FILE_HOST = "https://files.slack.com/files-pri/T1-"
UPLOAD_URL = "https://files.slack.com/upload/v1/ABC"


class Http:
    """The HTTP layer: Web API methods answer from `api` (one answer per call; the last repeats); any other URL
    answers from `files` as (status, headers, body). Records each request."""

    def __init__(self, api: dict | None = None, files: dict | None = None) -> None:
        answers = {"auth.test": AUTH, "users.info": USERS, "chat.postMessage": {"ok": True, "ts": "1700.900000"},
                   **(api or {})}
        self.api = {k: list(v) if isinstance(v, list) else [v] for k, v in answers.items()}
        self.files = files or {}
        self.requests: list[dict] = []

    def __call__(self, request, timeout):
        url = request.full_url
        entry = {"url": url, "http": request.get_method(), "headers": dict(request.header_items()),
                 "data": request.data}
        self.requests.append(entry)
        if "/api/" not in url:
            return self.files.get(url, (404, {}, b""))
        entry["method"] = url.split("/api/", 1)[1].split("?", 1)[0]
        entry["params"] = (json.loads(request.data) if request.data
                           else dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)))
        queue = self.api.get(entry["method"]) or [{"ok": False, "error": "unknown_method"}]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        return 200, {}, json.dumps(answer).encode()

    def methods(self) -> list[str]:
        return [r.get("method", r["url"]) for r in self.requests]


def a_file(n: int = 1, name: str = "tides.csv", size: int | None = 11) -> dict:
    return {"id": f"F{n:04d}", "name": name, "size": size, "url": f"{FILE_HOST}F{n:04d}/{n}"}


def served(body: bytes = b"day,late\n1,", kind: str = "text/csv") -> tuple:
    return 200, {"Content-Type": kind}, body


class FilesCase(EvCase):
    """A Slack gate that posts, the bot token, and project p1 accepted from the thread THREAD."""

    def setUp(self) -> None:
        super().setUp()
        paths.ensure()
        cfg = config.load()
        cfg.update({"repos": [str(self.repo)], "gates": [GATE], "front_desk": False})
        self.assertEqual(config.save(cfg), [])
        self.cfg = config.load()
        write_token(paths.slack_bot_token())
        status, ask = items.add_item_with_intake({"gate": "slack:tides", "ref": THREAD, "author_id": OWNER,
                                                  "author": "Sam", "text": "How late is the tide?", "link": ""})
        self.assertEqual(status, 200, ask)
        status, answer = rows.end_ask(ask["id"], "answer", "accept", by="owner", via="page")
        self.assertEqual(status, 200, answer)
        status, project = items.accept(ask, answer, self.cfg)
        self.assertEqual(status, 200, project)
        self.project = project
        self.item = items.item_by_ref("slack:tides", THREAD)

    def channel(self, http: Http) -> SlackViaApi:
        return SlackViaApi(GATE, self.cfg, None, api=SlackApi(paths.slack_bot_token(), opener=http))

    def reply(self, files: list, text: str = "Here is the gauge data.", author: str = OWNER,
              ref: str = "1700.000050") -> Reply:
        return Reply(gate="slack:tides", thread=THREAD, ref=ref, author_id=author, author="Sam", text=text, at=ref,
                     files=files)

    def chat_row(self) -> dict:
        found = [m for m in items.chat("p1") if m.get("from") in items.STEER_FROM]
        self.assertEqual(len(found), 1, found)
        return found[0]

    def posts(self, kind: str) -> list[dict]:
        return [r for r in rows.read_rows(paths.posts())[0] if r.get("kind") == kind]

    def saved(self) -> list[str]:
        folder = paths.files("p1")
        return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


class Read(FilesCase):
    def test_read_replies_puts_a_messages_files_on_the_reply(self) -> None:
        shared = [{"id": "F1", "name": "a.csv", "size": 3, "url_private_download": "https://files.slack.com/d/1",
                   "url_private": "https://files.slack.com/p/1", "mimetype": "text/csv", "filetype": "csv"},
                  {"id": "F2", "title": "b.png", "size": 4, "url_private": "https://files.slack.com/p/2"}]
        http = Http({"conversations.history": {"ok": True, "messages": [msg(THREAD, "parent",
                                                                            latest_reply="1700.000060")]},
                     "conversations.replies": {"ok": True, "messages": [msg(THREAD, "parent"),
                                                                        msg("1700.000060", "", files=shared)]}})
        found, _cursor = self.channel(http).read_replies([THREAD], "")
        self.assertEqual(found[0].files, [{"id": "F1", "name": "a.csv", "size": 3, "url": "https://files.slack.com/d/1",
                                           "mimetype": "text/csv", "filetype": "csv"},
                                          {"id": "F2", "name": "b.png", "size": 4, "url": "https://files.slack.com/p/2",
                                           "mimetype": "", "filetype": ""}])
        self.assertEqual(Reply("g", "t", "r", "a", "b", "c", "d").files, [])


class Download(FilesCase):
    def test_the_owners_file_is_saved_and_named_at_the_end_of_the_chat(self) -> None:
        http = Http(files={f"{FILE_HOST}F0001/1": served()})
        self.assertEqual(handle_reply(self.channel(http), self.reply([a_file()]), self.cfg), "chat")
        dest = paths.files("p1") / "F0001_tides.csv"
        self.assertEqual(dest.read_bytes(), b"day,late\n1,")
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o600)
        row = self.chat_row()
        self.assertEqual(row["text"], f"Here is the gauge data.\n\nFile: {dest} (tides.csv, 11 bytes)")
        self.assertEqual(row["files"], [{"path": str(dest), "name": "tides.csv", "size": 11}])
        got = next(r for r in http.requests if r["url"].startswith(FILE_HOST))
        self.assertEqual((got["http"], got["headers"].get("Authorization")), ("GET", f"Bearer {TOKEN}"))
        self.assertIn("File: ", runner.chat_prompt("p1", [row]))

    def test_a_file_over_the_cap_by_its_size_is_not_fetched(self) -> None:
        http = Http(files={f"{FILE_HOST}F0001/1": served()})
        handle_reply(self.channel(http), self.reply([a_file(size=base.MAX_FILE_BYTES + 1)]), self.cfg)
        self.assertEqual([r for r in http.requests if r["url"].startswith(FILE_HOST)], [])
        self.assertEqual(self.saved(), [])
        self.assertTrue(self.chat_row()["text"].endswith("File not saved: tides.csv (over 20.0 MB)"))

    def test_a_file_over_the_cap_by_its_bytes_is_not_saved(self) -> None:
        http = Http(files={f"{FILE_HOST}F0001/1": served(b"x" * 101)})
        with mock.patch.object(base, "MAX_FILE_BYTES", 100):
            handle_reply(self.channel(http), self.reply([a_file(size=10)]), self.cfg)
        self.assertEqual(self.saved(), [])
        self.assertTrue(self.chat_row()["text"].endswith("File not saved: tides.csv (over 100 bytes)"))

    def test_eleven_files_ten_saved_one_named(self) -> None:
        files = [a_file(n, f"f{n}.txt") for n in range(11)]
        http = Http(files={f["url"]: served(b"abc") for f in files})
        handle_reply(self.channel(http), self.reply(files), self.cfg)
        self.assertEqual(len(self.saved()), 10)
        lines = self.chat_row()["text"].split("\n")
        self.assertEqual(lines[-1], "File not saved: f10.txt (at most 10 files a message are saved)")
        self.assertEqual(len([line for line in lines if line.startswith("File: ")]), 10)

    def test_slacks_login_page_is_not_saved_and_the_scope_is_posted_once(self) -> None:
        page = served(b"<html>sign in</html>", "text/html; charset=utf-8")
        http = Http(files={f"{FILE_HOST}F0001/1": page, f"{FILE_HOST}F0002/2": page})
        channel = self.channel(http)
        with self.assertLogs("ev", logging.ERROR) as logs:
            handle_reply(channel, self.reply([a_file(1)]), self.cfg)
            handle_reply(channel, self.reply([a_file(2)], ref="1700.000051"), self.cfg)
        self.assertTrue(any("files:read" in line for line in logs.output))
        self.assertEqual(self.saved(), [])
        sent = [r for r in http.requests if r.get("method") == "chat.postMessage"]
        self.assertEqual(len(sent), 1)
        self.assertIn(base.SCOPE_POSTS["read"], sent[0]["params"]["text"])
        self.assertEqual(sent[0]["params"]["thread_ts"], THREAD)
        texts = [m["text"] for m in items.chat("p1") if m.get("from") == "owner"]
        self.assertTrue(all(t.endswith("(the Slack app needs the scope files:read)") for t in texts), texts)

    def test_an_html_file_is_saved_and_no_scope_is_posted(self) -> None:
        page = served(b"<html><body>report</body></html>", "text/html; charset=utf-8")
        files = [{**a_file(1, "report.html"), "mimetype": "text/html"},
                 {**a_file(2, "notes.html"), "filetype": "html"}]
        http = Http(files={f"{FILE_HOST}F0001/1": page, f"{FILE_HOST}F0002/2": page})
        self.assertEqual(handle_reply(self.channel(http), self.reply(files), self.cfg), "chat")
        self.assertEqual(self.saved(), ["F0001_report.html", "F0002_notes.html"])
        self.assertEqual(self.posts("files_scope"), [])
        self.assertNotIn("File not saved", self.chat_row()["text"])

    def test_unsafe_names_stay_in_the_folder(self) -> None:
        files = [a_file(1, "../../x"), a_file(2, "/etc/passwd"), a_file(3, "a" * 300 + ".csv"), a_file(4, "..")]
        files.append({**a_file(5), "id": "../F5"})
        http = Http(files={f["url"]: served(b"abc") for f in files})
        handle_reply(self.channel(http), self.reply(files), self.cfg)
        folder = paths.files("p1")
        names = self.saved()
        self.assertEqual(names[:2], ["F0001_x", "F0002_passwd"])
        self.assertEqual(len(names[2]), len("F0003_") + paths.MAX_FILE_NAME)
        self.assertEqual(names[3], "F0004_file")
        self.assertEqual(len(names), 4)
        self.assertEqual(sorted(p.name for p in folder.parent.iterdir()), ["files"])
        self.assertIn("File not saved: tides.csv (file id: not a Slack file id", self.chat_row()["text"])

    def test_a_collaborators_file_is_saved_and_another_persons_is_not(self) -> None:
        items.set_project("p1", collaborators=[WILSON])
        http = Http(files={f"{FILE_HOST}F0001/1": served(), f"{FILE_HOST}F0002/2": served()})
        channel = self.channel(http)
        self.assertEqual(handle_reply(channel, self.reply([a_file(1)], author=WILSON), self.cfg), "chat")
        self.assertEqual(handle_reply(channel, self.reply([a_file(2, "mine.csv")], author=OTHER, ref="1700.000051"),
                                      self.cfg), "feedback")
        self.assertEqual(self.saved(), ["F0001_tides.csv"])
        self.assertEqual(self.chat_row()["files"][0]["name"], "tides.csv")
        self.assertFalse(any(r["url"].endswith("F0002/2") for r in http.requests))
        said = [f["text"] for f in items.feedback() if f.get("author_id") == OTHER]
        self.assertTrue(said[0].endswith("File not saved: mine.csv (only the owner's and collaborators' files are "
                                         "saved)"), said)

    def test_files_with_no_text_are_chat(self) -> None:
        http = Http(files={f"{FILE_HOST}F0001/1": served()})
        self.assertEqual(handle_reply(self.channel(http), self.reply([a_file()], text=""), self.cfg), "chat")
        self.assertTrue(self.chat_row()["text"].startswith("File: "))

    def test_a_desk_message_carries_its_files_to_the_pi(self) -> None:
        cfg = {**self.cfg, "front_desk": True}
        http = Http(files={f"{FILE_HOST}F0001/1": served()})
        self.assertEqual(handle_reply(self.channel(http), self.reply([a_file()]), cfg), "desk")
        self.assertEqual(items.desk("p1")[0]["files"][0]["name"], "tides.csv")
        self.assertEqual(items.desk_forward("p1", "1700.000050")[0], 200)
        self.assertEqual(self.chat_row()["files"][0]["name"], "tides.csv")

    def test_a_close_word_downloads_no_file_and_names_it(self) -> None:
        http = Http(files={f"{FILE_HOST}F0001/1": served()})
        reply = self.reply([a_file()], text="close\nThe gauge data is final.")
        self.assertEqual(handle_reply(self.channel(http), reply, self.cfg), "word")
        self.assertEqual(items.projects()["p1"]["state"], "done")
        self.assertEqual(self.saved(), [])
        self.assertFalse(any(FILE_HOST in r["url"] for r in http.requests))
        reason, = [m for m in items.chat("p1") if m.get("from") == "owner"]
        self.assertEqual((reason["text"], reason["state"]),
                         (f"The gauge data is final.\n\nFile not saved: tides.csv ({base.WORD_FILES})", "answered"))

    def test_a_restart_words_files_are_saved_and_reach_the_pi_in_the_restart_text(self) -> None:
        items.close_project("p1", "done", "close:test")
        http = Http(files={f"{FILE_HOST}F0001/1": served()})
        reply = self.reply([a_file()], text="restart\nRead this too.")
        self.assertEqual(handle_reply(self.channel(http), reply, self.cfg), "word")
        self.assertEqual(items.projects()["p1"]["state"], "start")
        self.assertEqual(self.saved(), ["F0001_tides.csv"])
        dest = paths.files("p1") / "F0001_tides.csv"
        self.assertEqual(self.chat_row()["text"], f"Read this too.\n\nFile: {dest} (tides.csv, 11 bytes)")

    def test_a_refused_restart_word_is_posted_once_in_the_thread(self) -> None:
        items.close_project("p1", "stopped", "close:test")
        cfg = config.load()
        cfg["repos"] = [str(make_repo(self.tmp, "other"))]
        self.assertEqual(config.save(cfg), [])
        http = Http()
        channel = self.channel(http)
        with self.assertLogs("ev.channels", logging.ERROR):
            self.assertEqual(handle_reply(channel, self.reply([], text="restart", ref="1700.000060"), self.cfg),
                             "word")
            handle_reply(channel, self.reply([], text="restart", ref="1700.000060"), self.cfg)
        self.assertEqual(items.projects()["p1"]["state"], "stopped")
        sent = [r["params"]["text"] for r in http.requests if r.get("method") == "chat.postMessage"]
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0].startswith(base.RESTART_REFUSED), sent)
        self.assertEqual([(r["kind"], r["ask_id"]) for r in self.posts("word")][:1],
                         [("word", "restart_refused:1700.000060")])

    def test_a_gate_without_files_saves_nothing_and_names_them(self) -> None:
        channel = FakeChannel(GATE, self.cfg, echo=False)
        self.assertEqual(handle_reply(channel, self.reply([a_file()]), self.cfg), "chat")
        self.assertEqual(self.saved(), [])
        self.assertTrue(self.chat_row()["text"].endswith(f"File not saved: tides.csv ({base.NO_FILES})"))


class Upload(FilesCase):
    def setUp(self) -> None:
        super().setUp()
        for name in ("EV_PROJECT", "EV_TOKEN"):
            self.addCleanup(os.environ.pop, name, None)
        os.environ["EV_PROJECT"], os.environ["EV_TOKEN"] = "p1", self.project["token"]
        self.plot = self.repo / "notes" / "plot.png"
        self.plot.write_bytes(b"\x89PNG tide plot")

    def ev(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def good_http(self) -> Http:
        return Http({"files.getUploadURLExternal": {"ok": True, "upload_url": UPLOAD_URL, "file_id": "F9"},
                     "files.completeUploadExternal": {"ok": True, "files": [{"id": "F9"}]}},
                    files={UPLOAD_URL: (200, {}, b"OK")})

    def test_upload_sends_three_calls_and_writes_the_rows(self) -> None:
        http = self.good_http()
        with mock.patch("ev.channels.make", return_value=self.channel(http)):
            code, out, err = self.ev("pi", "upload", "--file", str(self.plot), "--text", "The tide plot.")
        self.assertEqual(code, 0, err)
        self.assertIn("Sent: plot.png", out)
        calls = [r for r in http.requests if r.get("method") != "auth.test"]
        self.assertEqual([r.get("method", r["url"]) for r in calls],
                         ["files.getUploadURLExternal", UPLOAD_URL, "files.completeUploadExternal"])
        self.assertEqual(calls[0]["params"], {"filename": "plot.png", "length": str(len(b"\x89PNG tide plot"))})
        self.assertEqual((calls[1]["http"], calls[1]["data"]), ("POST", b"\x89PNG tide plot"))
        self.assertEqual(calls[2]["params"], {"files": [{"id": "F9", "title": "plot.png"}], "channel_id": "tides",
                                              "thread_ts": THREAD, "initial_comment": "The tide plot."})
        found = self.posts("file")
        self.assertEqual([r["ok"] for r in found], [None, True])
        self.assertEqual((found[1]["name"], found[1]["size"], found[1]["sha256"]),
                         ("plot.png", 14, hashlib.sha256(b"\x89PNG tide plot").hexdigest()))
        event, = [e for e in items.events(project="p1") if e["kind"] == "file"]
        self.assertEqual(event["text"], "The agent sent a file: plot.png.")
        self.assertIsNone(runner._event_post(self.cfg, self.channel(http), self.item, event, {}))

    def refused(self, path, why: str) -> None:
        http = self.good_http()
        with mock.patch("ev.channels.make", return_value=self.channel(http)):
            code, _out, err = self.ev("pi", "upload", "--file", str(path))
        self.assertEqual(code, 1)
        self.assertIn("--file: ", err)
        self.assertIn(why, err)
        self.assertEqual((self.posts("file"), [r for r in http.requests if "upload" in r["url"].lower()]), ([], []))

    def test_a_file_outside_the_repo_is_refused(self) -> None:
        outside = self.tmp / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        self.refused(outside, "outside the project's repo")

    def test_a_file_in_a_blocked_folder_is_refused(self) -> None:
        (self.repo / "data").mkdir()
        (self.repo / "data" / "raw.csv").write_text("patient,1\n", encoding="utf-8")
        self.refused(self.repo / "data" / "raw.csv", "blocked folder (data)")

    def test_a_symlink_out_of_the_repo_is_refused(self) -> None:
        outside = self.tmp / "secret.txt"
        outside.write_text("x", encoding="utf-8")
        (self.repo / "notes" / "link.txt").symlink_to(outside)
        self.refused(self.repo / "notes" / "link.txt", "outside the project's repo")

    def test_a_directory_is_refused(self) -> None:
        self.refused(self.repo / "notes", "not a regular file")

    def test_a_file_over_the_cap_is_refused(self) -> None:
        with mock.patch.object(base, "MAX_FILE_BYTES", 5):
            self.refused(self.plot, "at most 5 bytes")

    def test_a_missing_file_is_refused(self) -> None:
        self.refused(self.repo / "notes" / "none.csv", "does not exist")

    def test_a_file_in_the_handoff_folder_may_be_sent(self) -> None:
        report = paths.handoff_dir("p1") / "report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("# Report\n", encoding="utf-8")
        http = self.good_http()
        with mock.patch("ev.channels.make", return_value=self.channel(http)):
            code, _out, err = self.ev("pi", "upload", "--file", str(report))
        self.assertEqual(code, 0, err)
        # p16: with no --text, the file's first heading goes with it.
        done, = [r for r in http.requests if r.get("method") == "files.completeUploadExternal"]
        self.assertEqual(done["params"]["initial_comment"], "Report")
        self.assertEqual(self.posts("file")[1]["text"], "File: report.md: Report")

    def test_the_line_of_a_file_is_its_heading_or_first_line(self) -> None:
        self.assertEqual(base.file_line(b"intro text\n\n## Final WER of Gemini vs scribe\nbody"),
                         "Final WER of Gemini vs scribe")
        self.assertEqual(base.file_line(b"\n\n  patient_id,  wer\n1,0.2\n"), "patient_id, wer")
        self.assertEqual(base.file_line(b"#hashtag only\n"), "#hashtag only")
        self.assertEqual(base.file_line(b"\x89PNG tide plot"), "")
        self.assertEqual(base.file_line(b"a\x00b"), "")
        self.assertEqual(base.file_line(b""), "")
        long = base.file_line(("# " + "word " * 60).encode())
        self.assertLessEqual(len(long), base.FILE_LINE)
        self.assertTrue(long.endswith("word…"), long)
        cut = ("x" * (base.FILE_READ - 1) + "é").encode()  # é is cut in half by FILE_READ
        self.assertEqual(base.file_line(cut), "x" * (base.FILE_LINE - 1) + "…")

    def test_a_missing_scope_is_false_and_posted_once(self) -> None:
        http = Http({"files.getUploadURLExternal": {"ok": False, "error": "missing_scope"}})
        channel = self.channel(http)
        with self.assertLogs("ev.channels", logging.ERROR) as logs:
            self.assertFalse(channel.upload(self.item, self.plot, "plot.png", ""))
            self.assertFalse(channel.upload(self.item, self.plot, "plot.png", ""))
        self.assertTrue(any("files:write" in line for line in logs.output))
        sent = [r for r in http.requests if r.get("method") == "chat.postMessage"]
        self.assertEqual(len(sent), 1)
        self.assertIn(base.SCOPE_POSTS["write"], sent[0]["params"]["text"])
        self.assertEqual([r["ok"] for r in self.posts("file")], [None, False, None, False])
        self.assertEqual([e for e in items.events(project="p1") if e["kind"] == "file"], [])

    def test_the_base_channel_cannot_send_files(self) -> None:
        channel = FakeChannel(GATE, self.cfg)
        with self.assertLogs("ev.channels", logging.ERROR):
            self.assertFalse(channel.upload(self.item, self.plot, "plot.png", ""))
        self.assertEqual((self.posts("file"), channel.sent), ([], []))

    def test_the_text_is_one_line(self) -> None:
        code, _out, err = self.ev("pi", "upload", "--file", str(self.plot), "--text", "one\ntwo")
        self.assertEqual(code, 1)
        self.assertIn("--text: one line", err)


if __name__ == "__main__":
    import unittest
    unittest.main()
