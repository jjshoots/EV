"""Tests of ev/ledger.py, `ev ledger`, and what the page server takes from it: synthetic rows in a temp EV_HOME."""
import contextlib
import io
import json

from ev import cli, ledger, paths, rows, server
from tests.fakes import EvCase, good_ask
from tests.test_server import ServerCase

EARLY = "2020-01-01T00:00:00+00:00"
LATE = "2099-01-01T00:00:00+00:00"
NOTE = "The agent read the owner's reply as Close."
OWNER_WORDS = "Close it, the data we have is enough."


class LedgerCase(EvCase):
    def add(self, **changes) -> str:
        status, row = rows.add_ask(good_ask(**changes))
        self.assertEqual(status, 200, row)
        return row["id"]

    def answer(self, ask_id: str, key: str = "Close", reason: str = "", by: str = "owner", **more) -> dict:
        status, row = rows.end_ask(ask_id, "answer", key, reason, by=by, via=more.pop("via", "page"), **more)
        self.assertEqual(status, 200, row)
        return row

    def pick(self, ask_id: str, **changes) -> None:
        row = {"ask_id": ask_id, "pick": "Look", "why": "w", "would_change": "c", "sure": "weak",
               "ask_instead": "no", "error": "", "at": rows.now()}
        rows.append(paths.picks(), {**row, **changes})

    def review(self, ask_id: str, at: str, **changes) -> None:
        row = {"ask_id": ask_id, "project": "tide-tables", "points": [{"lens": "baseline", "text": "No baseline.",
                                                                      "cites": ["notes/findings.md:1-2"]}],
               "own_option": None, "open": [], "prompt_sha": "abc", "model": "opus", "error": "", "at": at}
        rows.append(paths.checkpoints(), {**row, **changes})

    def reply(self, ref: str = "1700.5", sent_at: float | None = None, text: str = OWNER_WORDS) -> None:
        row = {"id": "c" + ref.replace(".", ""), "from": "owner", "text": text, "state": "queued", "reply_to": "",
               "via": "slack:tides", "ref": ref, "at": rows.now()}
        if sent_at is not None:
            row["sent_at"] = sent_at
        rows.append(paths.chat("tide-tables"), row)

    def by_agent(self, ask_id: str, ref: str = "1700.5") -> dict:
        return self.answer(ask_id, "Close", NOTE, by="agent", via="slack:tides", reply_ref=ref)

    def one(self, ask_id: str) -> dict:
        found, bad = ledger.build()
        self.assertEqual(bad, [])
        return next(r for r in found if r["ask_id"] == ask_id)


class Build(LedgerCase):
    def test_agree_override_and_no_pick(self) -> None:
        agree, override, none = self.add(), self.add(), self.add(pick="", pick_by="", why="", would_change="",
                                                                 pick_sure="")
        self.answer(agree, "Continue")
        self.answer(override, "Close", "The week costs too much.")
        self.answer(none, "Close")
        row = self.one(agree)
        self.assertEqual((row["agent_pick"], row["owner_key"], row["agrees_agent"], row["agrees_proxy"]),
                         ("Continue", "Continue", True, None))
        row = self.one(override)
        self.assertEqual((row["agrees_agent"], row["reason"], row["reason_by"]),
                         (False, "The week costs too much.", "owner"))
        row = self.one(none)
        self.assertEqual((row["agent_pick"], row["agrees_agent"], row["agrees_proxy"], row["shown_pick"]),
                         (None, None, None, None))
        self.assertEqual(row["reason_by"], "none")
        found, _ = ledger.build()
        self.assertEqual([r["ask_id"] for r in found], [agree, override, none])
        self.assertEqual(ledger.totals(found), {"answered": 3, "with_agent_pick": 2, "overrides": 1,
                                                "overrides_with_reason": 1, "card_overrides": 1, "review_shown": 0})
        text = ledger.table(found)
        self.assertIn(override, text)
        self.assertIn("3 answered, 2 with an agent pick, 1 overrides (1 with a reason), 0 with a review shown.", text)

    def test_the_proxy_pick_is_the_shown_pick_unless_it_failed(self) -> None:
        shown, failed = self.add(), self.add()
        self.pick(shown)
        self.pick(shown, pick="Close")  # a second row is not read: the first row per ask
        self.pick(failed, pick="", error="timeout")
        self.answer(shown, "Look")
        self.answer(failed, "Look")
        row = self.one(shown)
        self.assertEqual((row["proxy_pick"], row["shown_pick"], row["shown_pick_by"], row["agrees_proxy"],
                          row["agrees_agent"]), ("Look", "Look", "proxy", True, False))
        row = self.one(failed)
        self.assertEqual((row["proxy_pick"], row["proxy_error"], row["shown_pick"], row["shown_pick_by"],
                          row["agrees_proxy"]), (None, "timeout", "Continue", "agent", None))

    def test_a_thread_answer_takes_the_owners_words_not_the_agents_note(self) -> None:
        ask_id = self.add()
        self.reply()
        self.by_agent(ask_id)
        row = self.one(ask_id)
        self.assertEqual((row["by"], row["reason"], row["reason_by"], row["agent_note"]),
                         ("agent", OWNER_WORDS, "owner reply", NOTE))

    def test_a_thread_answer_from_a_collaborator_takes_the_collaborators_words(self) -> None:
        ask_id = self.add()
        rows.append(paths.chat("tide-tables"), {"id": "c17006", "from": "collaborator", "text": OWNER_WORDS,
                                                "state": "queued", "reply_to": "", "via": "slack:tides",
                                                "ref": "1700.6", "author_id": "U0COLLAB", "at": rows.now()})
        self.by_agent(ask_id, ref="1700.6")
        row = self.one(ask_id)
        self.assertEqual((row["reason"], row["reason_by"], row["agent_note"]),
                         (OWNER_WORDS, "collaborator reply", NOTE))

    def test_a_review_before_the_answer_is_shown(self) -> None:
        ask_id = self.add()
        self.review(ask_id, EARLY)
        self.answer(ask_id)
        review = self.one(ask_id)["checkpoint"]
        self.assertTrue(review["shown"])
        self.assertEqual((review["prompt_sha"], review["at"], review["points"][0]["lens"]), ("abc", EARLY, "baseline"))
        self.assertEqual(ledger.totals(ledger.build()[0])["review_shown"], 1)

    def test_a_review_after_the_answer_or_with_an_error_is_not_shown(self) -> None:
        late, failed, none = self.add(), self.add(), self.add()
        self.review(late, LATE)
        self.review(failed, EARLY, points=[], error="points: not a list")
        for ask_id in (late, failed, none):
            self.answer(ask_id)
        self.assertFalse(self.one(late)["checkpoint"]["shown"])
        self.assertFalse(self.one(failed)["checkpoint"]["shown"])
        self.assertEqual(self.one(failed)["checkpoint"]["error"], "points: not a list")
        self.assertIsNone(self.one(none)["checkpoint"])

    def test_a_review_with_points_and_an_error_or_with_no_points_is_not_shown(self) -> None:
        errored, empty = self.add(), self.add()
        self.review(errored, EARLY, error="late repair")
        self.review(empty, EARLY, points=[])
        for ask_id in (errored, empty):
            self.answer(ask_id)
            self.assertFalse(self.one(ask_id)["checkpoint"]["shown"])

    def test_the_answer_time_of_a_thread_answer_is_the_replys_sent_at(self) -> None:
        ask_id = self.add()
        self.review(ask_id, "2020-01-03T00:00:00+00:00")
        self.reply(sent_at=rows.epoch("2020-01-02T00:00:00+00:00"))
        self.by_agent(ask_id)
        self.assertFalse(self.one(ask_id)["checkpoint"]["shown"])
        other = self.add()
        self.review(other, "2020-01-01T00:00:00+00:00")
        self.reply("1700.6", sent_at=rows.epoch("2020-01-02T00:00:00+00:00"))
        self.by_agent(other, "1700.6")
        self.assertTrue(self.one(other)["checkpoint"]["shown"])

    def test_withdrawn_question_and_intake_asks_are_not_rulings(self) -> None:
        withdrawn, kept = self.add(), self.add()
        self.assertEqual(rows.end_ask(withdrawn, "withdrawn", "", "Replaced by a better ask.", by="pi")[0], 200)
        question = self.add(kind="question", choices=[], pick="", pick_by="", why="", would_change="",
                            pick_sure="")
        self.assertEqual(rows.end_ask(question, "answer", "", "", by="owner", text="Yes, the north pier.")[0], 200)
        self.answer(kept)
        self.assertEqual([r["ask_id"] for r in ledger.build()[0]], [kept])
        self.assertEqual(ledger.build("other-project")[0], [])
        self.assertEqual([r["ask_id"] for r in ledger.build("tide-tables")[0]], [kept])

    def test_a_bad_line_is_reported(self) -> None:
        ask_id = self.add()
        self.answer(ask_id)
        for path in (paths.picks(), paths.checkpoints()):
            with path.open("a") as out:
                out.write("{not json\n")
        found, bad = ledger.build()
        self.assertEqual([r["ask_id"] for r in found], [ask_id])
        self.assertEqual(sorted(b["file"] for b in bad), ["checkpoints.jsonl", "picks.jsonl"])

    def test_the_command_prints_the_table_or_json_and_fails_on_a_bad_line(self) -> None:
        ask_id = self.add()
        self.answer(ask_id, "Close", "The week costs too much.")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["ledger", "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())[0]["reason"], "The week costs too much.")
        with paths.checkpoints().open("a") as bad:
            bad.write("{not json\n")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["ledger", "--project", "tide-tables"]), 1)
        self.assertIn(ask_id, out.getvalue())
        self.assertIn("checkpoints.jsonl line 1", err.getvalue())


class Server(ServerCase):
    def test_answers_show_the_owners_words_for_a_thread_answer(self) -> None:
        project = self.project["id"]
        rows.append(paths.chat(project), {"id": "c1", "from": "owner", "text": OWNER_WORDS, "state": "queued",
                                          "reply_to": "", "via": "slack:tides", "ref": "1700.5", "at": rows.now()})
        status, row = rows.end_ask(self.ask_id, "answer", "Close", NOTE, by="agent", via="slack:tides",
                                   reply_ref="1700.5")
        self.assertEqual(status, 200, row)
        answer = next(a for a in server.current_state()["answers"] if a["ask_id"] == self.ask_id)
        self.assertEqual((answer["reason"], answer["agent_note"]), (OWNER_WORDS, NOTE))

    def test_a_live_ask_carries_its_checkpoint_review(self) -> None:
        self.assertNotIn("checkpoint", server.current_state()["asks"][0])
        review = {"ask_id": self.ask_id, "points": [{"lens": "claims", "text": "One week is thin.", "cites": []}],
                  "own_option": {"text": "Read two weeks.", "why": "Tides vary."}, "open": ["Is the gauge right?"],
                  "prompt_sha": "abc", "model": "opus", "error": "", "at": rows.now()}
        rows.append(paths.checkpoints(), review)
        rows.append(paths.checkpoints(), {**review, "points": [], "error": "second"})
        got = server.current_state()["asks"][0]["checkpoint"]
        self.assertEqual(got, {name: review[name] for name in ledger.CHECKPOINT_FIELDS})
        with paths.checkpoints().open("a") as out:
            out.write("{not json\n")
        self.assertIn("checkpoints.jsonl", [b["file"] for b in server.current_state()["other_bad_lines"]])

    def test_the_pick_on_a_live_ask_is_the_first_row(self) -> None:
        first = {"ask_id": self.ask_id, "pick": "Look", "why": "first", "would_change": "c", "sure": "weak",
                 "ask_instead": "no", "error": "", "at": rows.now()}
        rows.append(paths.picks(), first)
        rows.append(paths.picks(), {**first, "pick": "Close", "why": "second"})
        self.assertEqual(server.current_state()["asks"][0]["proxy_pick"]["why"], "first")


del ServerCase
