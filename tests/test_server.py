"""Tests of ev/server.py and the page source: the gate, the page token, state, answer and chat."""
import http.client
import json
import os
import re
import stat
import threading
from pathlib import Path
from unittest import mock

from ev import config, items, paths, rows, server, spend
from ev import asks as ask_rows
from tests.fakes import EvCase, good_ask

WEB = Path(server.__file__).resolve().parent / "web"


def an_item(ref: str = "1700.01") -> dict:
    return {"gate": "slack:tides", "ref": ref, "author_id": "U0001", "author": "Sam",
            "text": "Are the bridge loads within the limit? Check the east span first.",
            "link": "https://example.org/thread/1"}


class ServerCase(EvCase):
    """A config with self.repo, a project p1 with a claim ask, and a real server on a spare port."""

    def setUp(self) -> None:
        super().setUp()
        cfg = config.load()
        cfg["repos"] = [str(self.repo)]
        self.assertEqual(config.save(cfg), [])
        self.cfg = config.load()
        self.project = self.accepted_project()
        self.ask_id = self.add()
        self.httpd = server.make_server(0)
        self.port = self.httpd.server_port
        self.token = paths.page_token().read_text()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def accepted_project(self) -> dict:
        status, ask = items.add_item_with_intake(an_item("seed"))
        self.assertEqual(status, 200, ask)
        status, answer = rows.end_ask(ask["id"], "answer", "accept", "", by="owner", via="page")
        self.assertEqual(status, 200, answer)
        status, project = items.accept(ask, answer, self.cfg)
        self.assertEqual(status, 200, project)
        return project

    def add(self, level: str = "planned", **changes) -> str:
        status, row = ask_rows.add(good_ask(level, project=self.project["id"], **changes))
        self.assertEqual(status, 200, row)
        return row["id"]

    def call(self, method: str, path: str, body: bytes | None = None, **headers) -> tuple[int, str]:
        """One request. A GET carries the page token unless the test sets X_EV_Token (None sends none)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest(method, path, skip_host=True)
        token = {"X_EV_Token": self.token} if method == "GET" else {}
        for name, value in {"Host": f"127.0.0.1:{self.port}", **token, **headers}.items():
            if value is not None:
                conn.putheader(name.replace("_", "-"), value)
        if body is not None:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        response = conn.getresponse()
        text = response.read().decode()
        conn.close()
        return response.status, text

    def post(self, body: dict | bytes, path: str = "/api/answer", **headers) -> tuple[int, str]:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        defaults = {"Origin": f"http://127.0.0.1:{self.port}", "Content_Type": "application/json",
                    "X_EV_Token": self.token}
        return self.call("POST", path, data, **{**defaults, **headers})

    def state(self, query: str = "") -> dict:
        status, text = self.call("GET", "/api/state" + query)
        self.assertEqual(status, 200, text)
        return json.loads(text)

    def answer(self, key: str = "Close") -> dict:
        return {"ask_id": self.ask_id, "key": key, "reason": ""}

    def decisions(self) -> list[dict]:
        return [json.loads(line) for line in self.lines(paths.decisions())]

    def no_row(self) -> None:
        self.assertEqual([d["ask_id"] for d in self.decisions()], ["intake-intake-1"])

    def start_session(self) -> None:
        rows.append(paths.agent_sessions(), {"session_id": self.project["session_id"], "project": self.project["id"],
                                             "purpose": "start", "at": rows.now()})


class Server(ServerCase):
    def test_state_and_page_are_served(self) -> None:
        state = self.state()
        self.assertEqual([a["id"] for a in state["asks"]], [self.ask_id])
        self.assertEqual(self.call("GET", "/", Host=f"localhost:{self.port}")[0], 200)
        self.assertEqual(self.call("GET", "/tokens.css")[0], 200)
        self.assertEqual(self.call("GET", "/queue.html")[0], 200)

    def test_other_host_on_get(self) -> None:
        self.assertEqual(self.call("GET", "/api/state", Host="evil.example")[0], 403)
        self.assertEqual(self.call("GET", "/", Host=f"evil.example:{self.port}")[0], 403)

    def test_other_host_on_post(self) -> None:
        self.assertEqual(self.post(self.answer(), Host="evil.example")[0], 403)
        self.no_row()

    def test_post_with_no_origin(self) -> None:
        self.assertEqual(self.post(self.answer(), Origin=None)[0], 403)
        self.assertEqual(self.post(self.answer(), Origin="http://evil.example")[0], 403)
        self.no_row()

    def test_text_plain_body(self) -> None:
        self.assertEqual(self.post(self.answer(), Content_Type="text/plain")[0], 415)
        self.no_row()

    def test_body_over_16_kb(self) -> None:
        big = {**self.answer(), "reason": "x" * (16 * 1024)}
        self.assertEqual(self.post(big)[0], 413)
        self.no_row()

    def test_unlisted_path_is_404_with_no_listing(self) -> None:
        for path in ("/monitor.html", "/web/queue.html", "/web/", "/ev/", "/server.py", "/../asks.jsonl",
                     "/config.json", "/page_token", "/api/feedback", "/tokens.css/"):
            status, text = self.call("GET", path)
            self.assertEqual(status, 404, path)
            self.assertNotIn("<li>", text)
            self.assertNotIn("Directory listing", text)
        self.assertEqual(self.post(b"{}", path="/api/feedback")[0], 404)

    def test_second_answer_gets_409_and_the_owner_is_set_by_the_server(self) -> None:
        status, text = self.post({**self.answer(), "by": "proxy"})
        row = json.loads(text)
        self.assertEqual((status, row["by"], row["via"]), (200, "owner", "page"))
        status, text = self.post(self.answer("Continue"))
        self.assertEqual((status, json.loads(text)["first"]["key"]), (409, "Close"))
        self.assertEqual(len(self.decisions()), 2)
        self.assertEqual(self.state()["asks"], [])

    def test_bad_spend_line_does_not_hide_the_asks(self) -> None:
        with paths.spend().open("a") as out:
            out.write("{not json\n")
        state = self.state()
        self.assertEqual(state["spend"]["bad_lines"], [{"file": "spend.jsonl", "line": 2, "why": "not JSON"}])
        self.assertEqual([a["id"] for a in state["asks"]], [self.ask_id])
        self.assertEqual(state["bad_lines"], [])


class Strict(ServerCase):
    def strict(self, text: str):
        def refuse(word: str):
            raise ValueError(f"{word} is not JSON")
        return json.loads(text, parse_constant=refuse)

    def test_a_follow_up_question_is_answered_with_a_text_through_the_page_call(self) -> None:
        status, ask = items.raise_ask(ask_rows.question_ask(self.project["id"], "Which span is meant?",
                                                            "The spans have different limits.", "pi"), items.AGENT)
        self.assertEqual(status, 200, ask)
        card = next(a for a in self.state()["asks"] if a["id"] == ask["id"])
        self.assertEqual((card["kind"], card["free_text"], card["choices"]), ("question", True, []))
        self.assertEqual(self.post({"ask_id": ask["id"], "text": "The east span."}, X_EV_Token=None)[0], 403)
        self.assertEqual(self.post({"ask_id": ask["id"], "key": "east"})[0], 400)
        self.assertEqual(self.post({"ask_id": ask["id"], "text": ["east"]})[0], 400)
        status, text = self.post({"ask_id": ask["id"], "text": "The east span.", "by": "pi", "via": "claude"})
        self.assertEqual(status, 200, text)
        row = self.decisions()[-1]
        self.assertEqual((row["ask_id"], row["by"], row["via"], row["key"], row["text"]),
                         (ask["id"], "owner", "page", "", "The east span."))
        status, text = self.post({"ask_id": ask["id"], "text": "The west span."})
        self.assertEqual((status, json.loads(text)["first"]["text"]), (409, "The east span."))
        self.assertNotIn(ask["id"], [a["id"] for a in self.state()["asks"]])
        self.assertEqual([e["kind"] for e in items.events(project=self.project["id"])], ["question", "answered"])

    def test_body_that_is_not_an_object(self) -> None:
        for body in (b"[1]", b'"accept"', b"7"):
            status, text = self.post(body)
            self.assertEqual(status, 400, text)
            self.assertEqual(json.loads(text)["error"], "The body is not a JSON object.")
        self.no_row()

    def test_budget_of_1e400_is_refused(self) -> None:
        status, ask = items.add_item_with_intake(an_item("1700.03"))
        self.assertEqual(status, 200, ask)
        body = ('{"ask_id": "%s", "key": "accept", "reason": "", "budget_usd": 1e400}' % ask["id"]).encode()
        status, text = self.post(body)
        self.assertEqual(status, 400, text)
        self.assertIn("budget_usd", json.loads(text)["error"])
        self.no_row()
        self.strict(self.call("GET", "/api/state")[1])

    def test_a_number_json_cannot_carry_is_a_500_with_a_plain_error(self) -> None:
        rows.append(paths.spend(), {"project": self.project["id"], "type": "plan", "usd": float("inf"),
                                    "source": "owner said", "by": "a test", "at": rows.now()})
        status, text = self.call("GET", "/api/state")
        self.assertEqual(status, 500, text)
        self.assertIn("infinity or NaN", self.strict(text)["error"])


class Token(ServerCase):
    def test_post_without_the_page_token_is_refused(self) -> None:
        self.assertEqual(self.post(self.answer(), X_EV_Token=None)[0], 403)
        self.no_row()

    def test_post_with_a_wrong_token_is_refused(self) -> None:
        self.assertEqual(self.post(self.answer(), X_EV_Token=("y" if self.token[0] == "x" else "x") + self.token[1:])[0], 403)
        self.assertEqual(self.post({"project": self.project["id"], "text": "hi"}, path="/api/chat",
                                   X_EV_Token="wrong")[0], 403)
        self.no_row()

    def test_served_page_holds_the_token_not_the_placeholder(self) -> None:
        status, page = self.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(f'<meta name="ev-token" content="{self.token}">', page)
        self.assertNotIn(server.PLACEHOLDER, page)
        self.assertIn(server.PLACEHOLDER, (WEB / "queue.html").read_text())

    def test_token_file_is_0600(self) -> None:
        self.assertEqual(stat.S_IMODE(os.stat(paths.page_token()).st_mode), 0o600)
        self.assertGreaterEqual(len(self.token), 32)


class Chat(ServerCase):
    def chat_rows(self) -> list[str]:
        return self.lines(paths.chat(self.project["id"]))

    def test_chat_refused_for_a_project_with_no_session(self) -> None:
        status, text = self.post({"project": self.project["id"], "text": "Why the north pier?"}, path="/api/chat")
        self.assertEqual((status, json.loads(text)["error"]), (409, "No agent yet."))
        self.assertEqual(self.chat_rows(), [])

    def test_chat_refused_for_an_unknown_project(self) -> None:
        status, text = self.post({"project": "p99", "text": "Hello"}, path="/api/chat")
        self.assertEqual(status, 400)
        self.assertIn("project", json.loads(text)["error"])
        self.assertFalse((paths.home() / "chat" / "p99.jsonl").exists())

    def test_chat_accepted_once_the_session_exists(self) -> None:
        self.start_session()
        status, text = self.post({"project": self.project["id"], "text": "Why the north pier?", "from": "pi"},
                                 path="/api/chat")
        row = json.loads(text)
        self.assertEqual((status, row["from"], row["state"]), (200, "owner", "queued"))
        self.assertEqual(len(self.chat_rows()), 1)
        state = self.state(f"?project={self.project['id']}")
        self.assertEqual([m["text"] for m in state["chat"]], ["Why the north pier?"])
        self.assertTrue(next(p for p in state["projects"] if p["id"] == self.project["id"])["has_session"])
        self.assertEqual(self.state()["chat"], [])


class IntakeAnswer(ServerCase):
    def intake(self) -> str:
        status, ask = items.add_item_with_intake(an_item("1700.02"))
        self.assertEqual(status, 200, ask)
        return ask["id"]

    def test_accept_with_budget_and_repo_is_recorded(self) -> None:
        ask_id = self.intake()
        status, text = self.post({"ask_id": ask_id, "key": "accept", "reason": "", "budget_usd": 12.5,
                                  "repo": self.repo.name})
        self.assertEqual(status, 200, text)
        row = self.decisions()[-1]
        self.assertEqual((row["ask_id"], row["budget_usd"], row["repo"], row["via"], row["by"]),
                         (ask_id, 12.5, str(self.repo), "page", "owner"))
        answers = self.state()["answers"]
        self.assertEqual((answers[0]["ask_id"], answers[0]["repo"]), (ask_id, self.repo.name))

    def test_accept_with_a_repo_not_in_config_is_refused(self) -> None:
        ask_id = self.intake()
        other = self.tmp / "other"
        other.mkdir()
        for repo in (str(other), "other"):
            status, text = self.post({"ask_id": ask_id, "key": "accept", "reason": "", "budget_usd": 3, "repo": repo})
            self.assertEqual(status, 400, text)
            self.assertTrue(json.loads(text)["error"].startswith("repo"))
        self.no_row()


class State(ServerCase):
    def test_state_holds_no_token_session_id_or_absolute_path(self) -> None:
        self.start_session()
        items.add_chat(self.project["id"], "owner", "Check the gauge.")
        items.add_finding(self.project["id"], "The tide came late.", "strong", "notes/findings.md:1", "pi")
        text = self.call("GET", f"/api/state?project={self.project['id']}")[1]
        for word in ('"token"', '"session_id"', self.project["token"], self.project["session_id"], self.token,
                     str(self.repo), str(self.tmp)):
            self.assertNotIn(word, text)
        state = json.loads(text)
        self.assertEqual(state["config"]["repos"], [self.repo.name])
        self.assertEqual(state["projects"][0]["repo_name"], self.repo.name)
        self.assertEqual([f["text"] for f in state["findings"]], ["The tide came late."])

    def test_state_names_no_session_id_of_a_live_turn_with_no_transcript(self) -> None:
        empty = self.tmp / "transcripts"
        empty.mkdir()
        self.start_session()
        rows.append(paths.turns(), {"turn_id": "t1", "project": self.project["id"],
                                    "session_id": self.project["session_id"], "purpose": "start", "pid": 0,
                                    "started": rows.now()})
        with mock.patch.object(spend, "transcripts_root", return_value=empty):
            state = server.current_state()
        self.assertEqual(state["agents"]["problems"], [f"no transcript found for a live turn of {self.project['id']}"])
        self.assertNotIn(self.project["session_id"], json.dumps(state))

    def test_bad_lines_of_posts_turns_and_agent_sessions_are_reported(self) -> None:
        paths.ensure()
        for path in (paths.posts(), paths.turns(), paths.agent_sessions()):
            path.write_text("{not json\n", encoding="utf-8")
        files = [b["file"] for b in server.current_state()["other_bad_lines"]]
        self.assertEqual(files, ["posts.jsonl", "turns.jsonl", "agent_sessions.jsonl"])

    def test_runner_off_with_no_heartbeat_and_on_with_a_fresh_one(self) -> None:
        runner = self.state()["runner"]
        self.assertTrue(runner["off"])
        self.assertEqual(runner["tick_seconds"], self.cfg["tick_seconds"])
        rows.write_json(paths.heartbeat(), {"at": rows.now(), "tick": 1, "pid": 1})
        self.assertFalse(self.state()["runner"]["off"])
        rows.write_json(paths.heartbeat(), {"at": "2020-01-01T00:00:00+00:00", "tick": 1, "pid": 1})
        self.assertTrue(self.state()["runner"]["off"])

    def test_proxy_pick_is_joined_onto_the_ask(self) -> None:
        self.assertNotIn("proxy_pick", self.state()["asks"][0])
        rows.append(paths.picks(), {"ask_id": self.ask_id, "pick": "Look", "why": "The cause matters.",
                                    "would_change": "A cost above the budget.", "sure": "weak", "ask_instead": "no",
                                    "skill": "skills/decide", "error": "", "at": rows.now()})
        pick = self.state()["asks"][0]["proxy_pick"]
        self.assertEqual(pick, {"pick": "Look", "why": "The cause matters.", "would_change": "A cost above the budget.",
                                "sure": "weak", "ask_instead": "no", "error": ""})


class Reads(ServerCase):
    def test_with_a_bad_line_the_state_shows_no_asks_and_no_empty_state(self) -> None:
        with paths.asks().open("a") as out:
            out.write("{not json\n")
        state = server.current_state()
        self.assertEqual(state["bad_lines"], [{"file": "asks.jsonl", "line": 3, "why": "not JSON"}])
        self.assertEqual((state["asks"], state["answers"]), ([], []))
        self.assertEqual(rows.end_ask(self.ask_id, "answer", "Close", "", by="owner")[0], 503)
        self.no_row()

    def test_empty_state_only_when_no_ask_is_live(self) -> None:
        self.assertEqual([a["id"] for a in server.current_state()["asks"]], [self.ask_id])
        rows.end_ask(self.ask_id, "answer", "Close", "", by="owner", via="page")
        state = server.current_state()
        self.assertEqual((state["asks"], state["bad_lines"]), ([], []))
        self.assertEqual(state["answers"][0]["ask_id"], self.ask_id)


class PageSource(EvCase):
    def test_page_source_has_no_markup_strings_and_no_external_requests(self) -> None:
        for name in ("queue.html", "tokens.css"):
            text = (WEB / name).read_text()
            for word in ("innerHTML", "insertAdjacentHTML", "outerHTML", "document.write", "http://", "https://"):
                self.assertNotIn(word, text, f"{name} holds {word}")
            self.assertIsNone(re.search(r"@import|url\(\s*['\"]?(?!data:)", text), name)
