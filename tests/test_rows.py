"""Tests of ev.paths and ev.rows. Run: python3 -m unittest tests.test_rows"""
import json
import os
import stat
import threading
import time
from pathlib import Path

from ev import paths, rows
from tests.fakes import EvCase, good_ask, good_intake


class Paths(EvCase):
    def test_ev_home_is_honoured(self) -> None:
        self.assertEqual(paths.home(), self.home)
        self.assertEqual(paths.asks(), self.home / "asks.jsonl")
        self.assertEqual(paths.chat("tide-tables"), self.home / "chat" / "tide-tables.jsonl")
        self.assertEqual(paths.status("tide-tables"), self.home / "handoff" / "tide-tables" / "status.json")
        self.assertEqual(paths.session_lock("abc-1"), self.home / "sessions" / "abc-1.lock")
        self.assertEqual(paths.pid_file("runner"), self.home / "run" / "runner.pid")

    def test_default_is_under_the_home_folder(self) -> None:
        os.environ.pop("EV_HOME")
        self.assertEqual(paths.home(), Path.home() / ".ev")
        os.environ["EV_HOME"] = ""
        self.assertEqual(paths.home(), Path.home() / ".ev")

    def test_ensure_makes_private_folders(self) -> None:
        self.home.mkdir()
        os.chmod(self.home, 0o755)
        self.assertEqual(paths.ensure(), self.home)
        for folder in (self.home, *(self.home / n for n in ("chat", "handoff", "sessions", "run"))):
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700, folder)

    def test_safe_name_refuses_an_escape(self) -> None:
        for bad in ("../x", "a/b", "", "a..b", ".hidden"):
            with self.assertRaises(ValueError, msg=bad) as caught:
                paths.safe_name(bad, "project")
            self.assertIn("project", str(caught.exception))
        with self.assertRaises(ValueError):
            paths.chat("../x")
        with self.assertRaises(ValueError):
            paths.session_lock("a/b")
        self.assertEqual(paths.safe_name("tide-tables_2.v1"), "tide-tables_2.v1")


class ReadRows(EvCase):
    def test_bad_line_is_reported_and_the_file_never_reads_as_empty(self) -> None:
        path = self.home / "asks.jsonl"
        path.parent.mkdir()
        path.write_text(json.dumps({"a": 1}) + "\n{not json\n[1]\n")
        got, bad = rows.read_rows(path)
        self.assertEqual(got, [{"a": 1}])
        self.assertEqual([(b["line"], b["why"]) for b in bad], [(2, "not JSON"), (3, "not a row")])

    def test_missing_field_line_is_reported(self) -> None:
        path = self.home / "decisions.jsonl"
        path.parent.mkdir()
        path.write_text(json.dumps({"ask_id": "x", "end": "answer", "by": "", "at": "t"}) + "\n")
        got, bad = rows.read_rows(path, rows.DECISION_NEED)
        self.assertEqual(got, [])
        self.assertEqual([(b["file"], b["line"]) for b in bad], [("decisions.jsonl", 1)])
        self.assertIn("by", bad[0]["why"])

    def test_intake_row_with_no_evidence_and_no_pick_is_good(self) -> None:
        status, row = rows.add_ask(good_intake())
        self.assertEqual(status, 200, row)
        asks, decisions, bad = rows.read_all()
        self.assertEqual((len(asks), bad), (1, []))
        self.assertEqual(asks[0]["rests_on"], [])

    def test_latest_row_wins(self) -> None:
        got = rows.latest([{"id": "a", "state": "start", "x": 1}, {"id": "b"}, {"state": "none"}, {"id": "a", "state": "run"}], "id")
        self.assertEqual(got, {"a": {"id": "a", "state": "run"}, "b": {"id": "b"}})


class Lock(EvCase):
    def test_re_entrant_in_one_thread(self) -> None:
        done = threading.Event()

        def nested() -> None:
            with rows.locked():
                with rows.locked():
                    rows.append(paths.items(), {"id": "i1"})
            done.set()

        worker = threading.Thread(target=nested, daemon=True)
        worker.start()
        worker.join(5)
        self.assertTrue(done.is_set(), "a nested lock in one thread must not block")
        self.assertEqual(len(self.lines(paths.items())), 1)

    def test_exclusive_between_threads(self) -> None:
        a_in, release, order = threading.Event(), threading.Event(), []

        def first() -> None:
            with rows.locked():
                a_in.set()
                release.wait(5)
                order.append("a out")

        def second() -> None:
            a_in.wait(5)
            with rows.locked():
                order.append("b in")

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        [t.start() for t in threads]
        a_in.wait(5)
        time.sleep(0.2)
        self.assertEqual(order, [], "the second thread must wait")
        release.set()
        [t.join(5) for t in threads]
        self.assertEqual(order, ["a out", "b in"])

    def test_append_writes_one_line_per_row(self) -> None:
        rows.append(paths.findings(), {"project": "p", "text": "Tide is late."})
        rows.append(paths.findings(), {"project": "p", "text": "Gauge is fine."})
        self.assertEqual([json.loads(line)["text"] for line in self.lines(paths.findings())], ["Tide is late.", "Gauge is fine."])

    def test_append_makes_the_parent_folder(self) -> None:
        rows.append(paths.chat("tide-tables"), {"id": "c1"})
        self.assertEqual(len(self.lines(paths.chat("tide-tables"))), 1)

    def test_append_after_a_partial_line_loses_only_the_partial_row(self) -> None:
        rows.append(paths.findings(), {"project": "p", "text": "Tide is late."})
        with paths.findings().open("a", encoding="utf-8") as out:
            out.write('{"project": "p", "te')
        rows.append(paths.findings(), {"project": "p", "text": "Gauge is fine."})
        found, bad = rows.read_rows(paths.findings(), ("project", "text"))
        self.assertEqual([r["text"] for r in found], ["Tide is late.", "Gauge is fine."])
        self.assertEqual(bad, [{"file": "findings.jsonl", "line": 2, "why": "not JSON"}])


class Json(EvCase):
    def test_round_trip_and_mode(self) -> None:
        self.assertEqual(rows.read_json(paths.cursors(), {}), {})
        rows.write_json(paths.cursors(), {"slack": "c1"})
        rows.write_json(paths.cursors(), {"slack": "c2"})
        self.assertEqual(rows.read_json(paths.cursors(), {}), {"slack": "c2"})
        self.assertEqual(stat.S_IMODE(paths.cursors().stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in self.home.iterdir() if p.is_file()), [".lock", "cursors.json"])

    def test_not_json_raises_naming_the_file(self) -> None:
        paths.ensure()
        paths.config().write_text("{not json")
        with self.assertRaises(ValueError) as caught:
            rows.read_json(paths.config(), {})
        self.assertIn("config.json", str(caught.exception))


class AddAsk(EvCase):
    def refused(self, status_wanted: int, ask: dict, replaces: str = "") -> dict:
        before = (self.lines(paths.asks()), self.lines(paths.decisions()))
        status, body = rows.add_ask(ask, replaces)
        self.assertEqual(status, status_wanted, body)
        self.assertEqual((self.lines(paths.asks()), self.lines(paths.decisions())), before, "a refused ask must append nothing")
        return body

    def test_id_sequence(self) -> None:
        ids = [rows.add_ask(good_ask())[1]["id"] for _ in range(2)]
        ids.append(rows.add_ask(good_ask(kind="budget"))[1]["id"])
        ids.append(rows.add_ask(good_ask(id="made-up-9"))[1]["id"])
        self.assertEqual(ids, ["tide-tables-close-1", "tide-tables-close-2", "tide-tables-budget-1", "tide-tables-close-3"])
        self.assertTrue(all(json.loads(line)["at"] for line in self.lines(paths.asks())))

    def test_no_project(self) -> None:
        body = self.refused(400, good_ask(project=""))
        self.assertIn("project", body["error"])

    def test_no_kind(self) -> None:
        body = self.refused(400, good_ask(kind=""))
        self.assertIn("kind", body["error"])

    def test_bad_line_is_503(self) -> None:
        rows.add_ask(good_ask())
        with paths.asks().open("a") as out:
            out.write("{not json\n")
        self.refused(503, good_ask())

    def test_replaces_writes_the_new_ask_and_the_withdraw(self) -> None:
        first = rows.add_ask(good_ask())[1]["id"]
        status, row = rows.add_ask(good_ask(), replaces=first)
        self.assertEqual((status, row["id"], row["replaces"]), (200, "tide-tables-close-2", first))
        ended = [json.loads(line) for line in self.lines(paths.decisions())]
        self.assertEqual([(d["ask_id"], d["end"], d["by"], d["via"]) for d in ended], [(first, "withdrawn", "pi", "")])
        asks, decisions, _ = rows.read_all()
        self.assertEqual([a["id"] for a in rows.live_asks(asks, decisions)], ["tide-tables-close-2"])

    def test_replaces_by_a_writer_not_on_the_list_is_withdrawn_by_the_runner(self) -> None:
        first = rows.add_ask(good_ask())[1]["id"]
        rows.add_ask(good_ask(by="a script"), replaces=first)
        self.assertEqual(json.loads(self.lines(paths.decisions())[0])["by"], "runner")

    def test_replaces_whose_withdraw_is_refused_writes_nothing(self) -> None:
        first = rows.add_ask(good_ask())[1]["id"]
        body = self.refused(400, good_ask(by="person"), replaces=first)
        self.assertIn("author_id", body["error"])
        asks, decisions, _ = rows.read_all()
        self.assertEqual([a["id"] for a in rows.live_asks(asks, decisions)], [first])

    def test_replaces_of_an_ask_that_is_not_live_is_409(self) -> None:
        first = rows.add_ask(good_ask())[1]["id"]
        rows.add_ask(good_ask(), replaces=first)
        self.refused(409, good_ask(), replaces=first)
        self.refused(409, good_ask(), replaces="tide-tables-close-99")


class EndAsk(EvCase):
    def add(self, **changes) -> str:
        status, row = rows.add_ask(good_ask(**changes))
        self.assertEqual(status, 200, row)
        return row["id"]

    def refused(self, status_wanted: int, *args, **kwargs) -> dict:
        before = self.lines(paths.decisions())
        status, body = rows.end_ask(*args, **kwargs)
        self.assertEqual(status, status_wanted, body)
        self.assertEqual(self.lines(paths.decisions()), before, "a refused end must append nothing")
        return body

    def test_answer_is_appended(self) -> None:
        ask_id = self.add()
        status, row = rows.end_ask(ask_id, "answer", "Close", "", "owner", via="page")
        self.assertEqual((status, row["by"], row["end"], row["key"], row["via"]), (200, "owner", "answer", "Close", "page"))
        self.assertNotIn("author_id", row)
        self.assertEqual(json.loads(self.lines(paths.decisions())[0]), row)

    def test_bad_line_is_503(self) -> None:
        ask_id = self.add()
        with paths.asks().open("a") as out:
            out.write("{not json\n")
        self.refused(503, ask_id, "answer", "Close", "", "owner")

    def test_unknown_ask(self) -> None:
        self.add()
        self.refused(404, "no-such-ask-1", "answer", "Close", "", "owner")

    def test_ask_that_is_not_live(self) -> None:
        ask_id = self.add()
        self.assertEqual(rows.end_ask(ask_id, "withdrawn", reason="It was wrong, sorry.", by="pi")[0], 200)
        self.refused(409, ask_id, "answer", "Close", "", "owner")
        self.refused(409, ask_id, "withdrawn", reason="A second withdraw here.", by="pi")

    def test_second_answer_returns_the_first(self) -> None:
        ask_id = self.add()
        rows.end_ask(ask_id, "answer", "Close", "", "owner")
        body = self.refused(409, ask_id, "answer", "Continue", "", "owner")
        self.assertEqual(body["first"]["key"], "Close")

    def test_interrupt_with_no_reason(self) -> None:
        ask_id = self.add(level="interrupt")
        body = self.refused(400, ask_id, "answer", "Close", "", "owner")
        self.assertIn("reason", body["error"])
        self.assertEqual(rows.end_ask(ask_id, "answer", "Close", "The gauge is right here.", "owner")[0], 200)

    def test_withdraw_with_no_reason(self) -> None:
        ask_id = self.add()
        body = self.refused(400, ask_id, "withdrawn", reason="Wrong.", by="pi")
        self.assertIn("reason", body["error"])

    def test_key_that_is_not_a_choice(self) -> None:
        ask_id = self.add()
        body = self.refused(400, ask_id, "answer", "Something else", "", "owner")
        self.assertIn("key", body["error"])

    def test_by_not_on_the_list(self) -> None:
        ask_id = self.add()
        body = self.refused(400, ask_id, "answer", "Close", "", "lead")
        self.assertIn("by", body["error"])
        body = self.refused(400, ask_id, "closed", "Close", "", "owner")
        self.assertIn("end", body["error"])

    def test_two_threads_answer_at_once_one_row(self) -> None:
        ask_id = self.add()
        start, results = threading.Barrier(8), []

        def answer(key: str) -> None:
            start.wait()
            results.append(rows.end_ask(ask_id, "answer", key, "", "owner")[0])

        threads = [threading.Thread(target=answer, args=(["Close", "Continue"][n % 2],)) for n in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(results), [200] + [409] * 7)
        self.assertEqual(len(self.lines(paths.decisions())), 1)

    def test_person_answer_records_the_author(self) -> None:
        ask_id = self.add()
        status, row = rows.end_ask(ask_id, "answer", "Close", "", "person", via="slack", author_id="U0002", author="Kim")
        self.assertEqual((status, row["by"], row["via"], row["author_id"], row["author"]), (200, "person", "slack", "U0002", "Kim"))

    def test_person_answer_without_author_id(self) -> None:
        ask_id = self.add()
        body = self.refused(400, ask_id, "answer", "Close", "", "person", via="slack", author="Kim")
        self.assertIn("author_id", body["error"])

    def test_intake_extra_is_recorded(self) -> None:
        ask_id = rows.add_ask(good_intake())[1]["id"]
        status, row = rows.end_ask(ask_id, "answer", "accept", "", "owner", via="page", extra={"budget_usd": 35, "repo": "repo"})
        self.assertEqual((status, row["budget_usd"], row["repo"]), (200, 35, "repo"))
        self.assertEqual(json.loads(self.lines(paths.decisions())[0])["budget_usd"], 35)

    def test_extra_on_a_non_intake_ask(self) -> None:
        ask_id = self.add()
        body = self.refused(400, ask_id, "answer", "Close", "", "owner", extra={"budget_usd": 5})
        self.assertIn("extra", body["error"])

    def test_unknown_extra_key(self) -> None:
        ask_id = rows.add_ask(good_intake())[1]["id"]
        body = self.refused(400, ask_id, "answer", "accept", "", "owner", extra={"budget_usd": 5, "model": "x"})
        self.assertIn("extra.model", body["error"])

    def test_negative_budget(self) -> None:
        ask_id = rows.add_ask(good_intake())[1]["id"]
        for bad in (-1, True, "20"):
            body = self.refused(400, ask_id, "answer", "accept", "", "owner", extra={"budget_usd": bad})
            self.assertIn("budget_usd", body["error"])

    def test_budget_that_is_not_finite(self) -> None:
        ask_id = rows.add_ask(good_intake())[1]["id"]
        for bad in (float("inf"), float("nan"), json.loads("1e400")):
            body = self.refused(400, ask_id, "answer", "accept", "", "owner", extra={"budget_usd": bad})
            self.assertIn("budget_usd", body["error"])

    def test_extra_that_is_not_an_object(self) -> None:
        self.assertEqual(rows._check_extra(["budget_usd"]), "extra: must be an object.")
        ask_id = rows.add_ask(good_intake())[1]["id"]
        body = self.refused(400, ask_id, "answer", "accept", "", "owner", extra=[20])
        self.assertIn("extra", body["error"])

    def test_empty_repo(self) -> None:
        ask_id = rows.add_ask(good_intake())[1]["id"]
        body = self.refused(400, ask_id, "answer", "accept", "", "owner", extra={"repo": " "})
        self.assertIn("repo", body["error"])
