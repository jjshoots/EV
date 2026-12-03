"""Tests of ev/items.py: intake, accept, projects, findings, chat, feedback."""
import json
import uuid
from unittest import mock

from ev import asks, config, items, paths, rows
from tests.fakes import EvCase, make_repo


def an_item(**changes) -> dict:
    item = {"gate": "slack:tides", "ref": "1700.01", "author_id": "U0001", "author": "Sam",
            "text": "Are the bridge loads within the limit? Check the east span first.",
            "link": "https://example.org/thread/1"}
    item.update(changes)
    return item


class ItemCase(EvCase):
    """A config with self.repo."""

    def append_depths(self, call) -> list[tuple[str, int]]:
        """Run call() and return (file name, lock depth) of each rows.append it made."""
        seen, real = [], rows.append

        def spy(path, row) -> None:
            seen.append((path.name, getattr(rows._local, "depth", 0)))
            real(path, row)

        with mock.patch.object(rows, "append", spy):
            call()
        return seen

    def setUp(self) -> None:
        super().setUp()
        self.cfg = config.load()
        self.cfg["repos"] = [str(self.repo)]
        self.assertEqual(config.save(self.cfg), [])

    def intake(self, **changes) -> dict:
        status, ask = items.add_item_with_intake(an_item(**changes))
        self.assertEqual(status, 200, ask)
        return ask

    def answer(self, ask: dict, key: str = "accept", **extra) -> dict:
        status, row = rows.end_ask(ask["id"], "answer", key, "", by="owner", via="page", extra=extra or None)
        self.assertEqual(status, 200, row)
        return row

    def accepted(self, **extra) -> tuple[dict, dict, dict]:
        ask = self.intake()
        answer = self.answer(ask, **extra)
        status, project = items.accept(ask, answer, self.cfg)
        self.assertEqual(status, 200, project)
        return ask, answer, project

    def grants(self) -> list[dict]:
        return [json.loads(line) for line in self.lines(paths.spend())]


class Intake(ItemCase):
    def test_item_and_intake_ask_are_written(self) -> None:
        ask = self.intake()
        self.assertEqual(ask["id"], "intake-intake-1")
        stored = json.loads(self.lines(paths.items())[0])
        self.assertEqual((stored["id"], stored["ask_id"]), ("item-1", ask["id"]))
        self.assertEqual(ask["item_id"], "item-1")
        self.assertEqual(ask["question"], "Are the bridge loads within the limit?")
        self.assertEqual(ask["choices"][0]["usd"], config.DEFAULTS["budget_default_usd"])
        self.assertIn("slack:tides", ask["why_now"])

    def test_intake_ask_reads_back_as_a_good_row_with_the_request(self) -> None:
        self.intake()
        found, _, bad = rows.read_all()
        self.assertEqual(bad, [])
        self.assertEqual(items.bad_lines(), [])
        self.assertEqual(found[0]["request"], {"text": an_item()["text"], "author": "Sam", "author_id": "U0001",
                                               "link": "https://example.org/thread/1"})
        self.assertEqual(asks.refusals(found[0]), [])

    def test_question_and_budget_arguments(self) -> None:
        status, ask = items.add_item_with_intake(an_item(), question="Q" * 300, budget_usd=12)
        self.assertEqual(status, 200, ask)
        self.assertEqual(ask["question"], "Q" * 200)
        self.assertEqual(ask["choices"][0]["usd"], 12)

    def test_second_call_for_the_same_gate_and_ref_is_409(self) -> None:
        first = self.intake()
        before = (self.lines(paths.items()), self.lines(paths.asks()))
        status, body = items.add_item_with_intake(an_item(text="Another text."))
        self.assertEqual(status, 409, body)
        self.assertEqual(body["ask_id"], first["id"])
        self.assertEqual((self.lines(paths.items()), self.lines(paths.asks())), before)

    def test_another_ref_is_a_new_item(self) -> None:
        self.intake()
        ask = self.intake(ref="1700.02")
        self.assertEqual((ask["id"], ask["item_id"]), ("intake-intake-2", "item-2"))

    def test_empty_text_refused(self) -> None:
        status, body = items.add_item_with_intake(an_item(text="   "))
        self.assertEqual(status, 400)
        self.assertTrue(body["error"].startswith("text:"), body)
        self.assertEqual((self.lines(paths.items()), self.lines(paths.asks())), ([], []))

    def test_no_gate_refused(self) -> None:
        status, body = items.add_item_with_intake(an_item(gate=""))
        self.assertEqual(status, 400)
        self.assertIn("gate", body["error"])
        self.assertEqual(self.lines(paths.items()), [])

    def test_no_ref_refused(self) -> None:
        status, body = items.add_item_with_intake(an_item(ref=""))
        self.assertEqual(status, 400)
        self.assertIn("ref", body["error"])
        self.assertEqual(self.lines(paths.items()), [])

    def refused_field(self, field: str, budget_usd=None, **changes) -> None:
        status, body = items.add_item_with_intake(an_item(**changes), budget_usd=budget_usd)
        self.assertEqual(status, 400, body)
        self.assertTrue(body["error"].startswith(f"{field}:"), body)
        self.assertEqual((self.lines(paths.items()), self.lines(paths.asks())), ([], []))

    def test_negative_budget_refused(self) -> None:
        self.refused_field("budget_usd", budget_usd=-1)

    def test_budget_that_is_not_a_number_refused(self) -> None:
        for bad in ("20", True, float("inf"), float("nan")):
            self.refused_field("budget_usd", budget_usd=bad)

    def test_author_id_not_a_string_refused(self) -> None:
        self.refused_field("author_id", author_id=1001)

    def test_author_not_a_string_refused(self) -> None:
        self.refused_field("author", author=["Sam"])

    def test_link_not_a_string_refused(self) -> None:
        self.refused_field("link", link=7)

    def test_item_and_ask_are_written_under_the_lock(self) -> None:
        seen = self.append_depths(lambda: self.assertEqual(items.add_item_with_intake(an_item())[0], 200))
        self.assertEqual([name for name, _ in seen], ["items.jsonl", "asks.jsonl"])
        self.assertTrue(all(depth > 0 for _, depth in seen), seen)

    def test_bad_link_refused_with_nothing_written(self) -> None:
        status, body = items.add_item_with_intake(an_item(link="javascript:alert(1)"))
        self.assertEqual(status, 400)
        self.assertIn("request.link", body["error"])
        self.assertEqual((self.lines(paths.items()), self.lines(paths.asks())), ([], []))

    def test_manual_item_gets_a_ref(self) -> None:
        self.intake(gate="manual", ref="")
        self.intake(gate="manual", ref="")
        self.assertEqual([i["ref"] for i in items.items()], ["manual-1", "manual-2"])
        self.assertEqual(items.item_by_ref("manual", "manual-2")["id"], "item-2")

    def test_long_text_is_cut(self) -> None:
        ask = self.intake(text="x" * 5000)
        self.assertEqual(len(ask["request"]["text"]), 4000)
        self.assertEqual(len(items.items()[0]["text"]), 4000)

    def test_half_state_item_without_ask_is_repaired(self) -> None:
        rows.append(paths.items(), {"id": "item-1", **an_item(), "ask_id": "intake-intake-1", "at": rows.now()})
        status, ask = items.add_item_with_intake(an_item())
        self.assertEqual(status, 200, ask)
        self.assertEqual((ask["id"], ask["item_id"]), ("intake-intake-1", "item-1"))
        self.assertEqual(len(self.lines(paths.items())), 1)
        status, body = items.add_item_with_intake(an_item())
        self.assertEqual(status, 409)
        self.assertEqual(len(self.lines(paths.asks())), 1)

    def test_repair_fixes_a_stale_ask_id_on_the_item(self) -> None:
        rows.append(paths.items(), {"id": "item-1", **an_item(), "ask_id": "intake-intake-1", "at": rows.now()})
        self.intake(ref="other")
        status, ask = items.add_item_with_intake(an_item())
        self.assertEqual(status, 200, ask)
        self.assertEqual(items.item_by_ref("slack:tides", "1700.01")["ask_id"], ask["id"])


class Accept(ItemCase):
    def test_accept_writes_project_and_grant(self) -> None:
        ask, _, project = self.accepted()
        self.assertEqual(project["id"], "p1")
        self.assertEqual((project["state"], project["care"], project["error"]), ("start", "", ""))
        self.assertEqual(project["repo"], str(self.repo))
        self.assertEqual((project["item_id"], project["ask_id"]), ("item-1", ask["id"]))
        self.assertEqual((project["gate"], project["thread"]), ("slack:tides", "1700.01"))
        self.assertEqual(len(project["token"]), 32)
        self.assertEqual(str(uuid.UUID(project["session_id"])), project["session_id"])
        grant = self.grants()
        self.assertEqual(len(grant), 1)
        self.assertEqual((grant[0]["project"], grant[0]["type"], grant[0]["usd"], grant[0]["source"], grant[0]["by"]),
                         ("p1", "grant", config.DEFAULTS["budget_default_usd"], f"intake {ask['id']}", "owner"))

    def test_project_and_grant_are_written_under_the_lock(self) -> None:
        ask = self.intake()
        answer = self.answer(ask)
        seen = self.append_depths(lambda: self.assertEqual(items.accept(ask, answer, self.cfg)[0], 200))
        self.assertEqual([name for name, _ in seen], ["projects.jsonl", "spend.jsonl"])
        self.assertTrue(all(depth > 0 for _, depth in seen), seen)

    def test_grant_from_the_answer_budget(self) -> None:
        self.accepted(budget_usd=20)
        self.assertEqual(self.grants()[0]["usd"], 20)

    def test_accept_twice_one_project_one_grant(self) -> None:
        ask, answer, project = self.accepted()
        status, again = items.accept(ask, answer, self.cfg)
        self.assertEqual((status, again), (200, project))
        self.assertEqual(len(self.lines(paths.projects())), 1)
        self.assertEqual(len(self.grants()), 1)

    def test_half_state_project_without_grant_is_repaired(self) -> None:
        ask = self.intake()
        answer = self.answer(ask, budget_usd=7)
        row = {"id": "p1", "item_id": "item-1", "ask_id": ask["id"], "repo": str(self.repo), "question": "q",
               "session_id": str(uuid.uuid4()), "token": "a" * 32, "state": "start", "care": "", "gate": "g",
               "thread": "t", "error": "", "at": rows.now()}
        rows.append(paths.projects(), row)
        status, project = items.accept(ask, answer, self.cfg)
        self.assertEqual((status, project["id"]), (200, "p1"))
        self.assertEqual(len(self.lines(paths.projects())), 1)
        self.assertEqual([(g["project"], g["usd"]) for g in self.grants()], [("p1", 7)])
        items.accept(ask, answer, self.cfg)
        self.assertEqual(len(self.grants()), 1)

    def test_session_id_differs_per_project(self) -> None:
        _, _, first = self.accepted()
        ask = self.intake(ref="1700.02")
        status, second = items.accept(ask, self.answer(ask), self.cfg)
        self.assertEqual((status, second["id"]), (200, "p2"))
        self.assertNotEqual(first["session_id"], second["session_id"])
        self.assertNotEqual(first["token"], second["token"])

    def test_two_repos_and_no_repo_in_the_answer_stops_with_no_grant(self) -> None:
        other = make_repo(self.tmp, "other")
        self.cfg["repos"] = [str(self.repo), str(other)]
        _, _, project = self.accepted()
        self.assertEqual(project["state"], "stopped")
        self.assertIn("more than one repo", project["error"])
        self.assertEqual(self.grants(), [])

    def test_two_repos_and_a_repo_in_the_answer(self) -> None:
        other = make_repo(self.tmp, "other")
        self.cfg["repos"] = [str(self.repo), str(other)]
        _, _, project = self.accepted(repo=str(other))
        self.assertEqual((project["state"], project["repo"]), ("start", str(other)))
        self.assertEqual(len(self.grants()), 1)

    def test_repo_not_in_config_stops_with_no_grant(self) -> None:
        other = make_repo(self.tmp, "other")
        _, _, project = self.accepted(repo=str(other))
        self.assertEqual((project["state"], project["repo"]), ("stopped", ""))
        self.assertIn("not in config", project["error"])
        self.assertEqual(self.grants(), [])

    def refused(self, ask: dict, answer: dict) -> None:
        status, body = items.accept(ask, answer, self.cfg)
        self.assertEqual(status, 400, body)
        self.assertEqual((self.lines(paths.projects()), self.grants()), ([], []))

    def test_refuses_a_non_intake_ask(self) -> None:
        ask = self.intake()
        answer = self.answer(ask)
        self.refused({**ask, "kind": "close"}, answer)

    def test_refuses_a_drop_answer(self) -> None:
        ask = self.intake()
        self.refused(ask, self.answer(ask, key="drop"))

    def test_refuses_a_withdraw(self) -> None:
        ask = self.intake()
        self.refused(ask, {"ask_id": ask["id"], "end": "withdrawn", "key": "accept"})

    def test_refuses_an_answer_of_another_ask(self) -> None:
        ask = self.intake()
        other = self.intake(ref="1700.02")
        self.refused(ask, self.answer(other))


class ResolveRepo(ItemCase):
    def test_cases(self) -> None:
        other = make_repo(self.tmp, "other")
        self.assertEqual(items.resolve_repo(self.cfg, ""), (self.repo, ""))
        self.assertEqual(items.resolve_repo(self.cfg, str(self.repo))[0], self.repo)
        self.assertIsNone(items.resolve_repo(self.cfg, str(other))[0])
        self.assertIn("not in config", items.resolve_repo(self.cfg, str(other))[1])
        self.assertIn("no repo", items.resolve_repo({"repos": []}, "")[1])
        two = {"repos": [str(self.repo), str(other)]}
        self.assertIsNone(items.resolve_repo(two, "")[0])
        self.assertEqual(items.resolve_repo(two, str(other) + "/")[0], other)


class OpenTalk(ItemCase):
    def item_of(self, ask: dict) -> dict:
        return next(i for i in items.items() if i["ask_id"] == ask["id"])

    def test_an_item_of_a_channel_thread_opens_a_talk_project(self) -> None:
        status, project = items.open_talk(self.item_of(self.intake())["id"], self.cfg)
        self.assertEqual((status, project["state"]), (200, items.TALK), project)

    def test_an_item_whose_intake_ask_ended_is_409(self) -> None:
        ask = self.intake()
        self.answer(ask, "drop")
        status, body = items.open_talk(self.item_of(ask)["id"], self.cfg)
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"], "item: its intake ask ended; nobody talks about it any more.")
        self.assertEqual(items.projects(), {})

    def test_a_manual_item_is_400(self) -> None:
        ask = self.intake(gate=items.MANUAL, ref="")
        status, body = items.open_talk(self.item_of(ask)["id"], self.cfg)
        self.assertEqual((status, body), (400, {"error": "item: only an item of a channel thread can talk."}))
        self.assertEqual(items.projects(), {})


class Projects(ItemCase):
    def test_set_project_latest_wins(self) -> None:
        _, _, project = self.accepted()
        items.set_project("p1", state="run")
        row = items.set_project("p1", care="compact")
        self.assertEqual((row["state"], row["care"]), ("run", "compact"))
        self.assertEqual(items.projects()["p1"]["care"], "compact")
        self.assertEqual(items.projects()["p1"]["session_id"], project["session_id"])

    def test_set_project_unknown_id(self) -> None:
        self.assertIsNone(items.set_project("p9", state="run"))
        self.assertEqual(self.lines(paths.projects()), [])

    def test_set_project_bad_state(self) -> None:
        self.accepted()
        with self.assertRaisesRegex(ValueError, "state"):
            items.set_project("p1", state="paused")
        self.assertEqual(len(self.lines(paths.projects())), 1)

    def test_set_project_bad_care(self) -> None:
        self.accepted()
        with self.assertRaisesRegex(ValueError, "care"):
            items.set_project("p1", care="nap")
        self.assertEqual(len(self.lines(paths.projects())), 1)

    def test_set_project_fixed_fields(self) -> None:
        self.accepted()
        for name in ("id", "session_id", "token"):
            with self.assertRaisesRegex(ValueError, name):
                items.set_project("p1", **{name: "x"})
        self.assertEqual(len(self.lines(paths.projects())), 1)

    def test_project_by_token(self) -> None:
        _, _, project = self.accepted()
        self.assertEqual(items.project_by_token("p1", project["token"])["id"], "p1")
        self.assertIsNone(items.project_by_token("p1", "b" * 32))
        self.assertIsNone(items.project_by_token("p1", ""))
        self.assertIsNone(items.project_by_token("p9", project["token"]))

    def test_bad_lines_are_reported(self) -> None:
        self.accepted()
        with paths.projects().open("a") as out:
            out.write("not json\n")
        self.assertIn("p1", items.projects())
        self.assertEqual([(b["file"], b["why"]) for b in items.bad_lines()], [("projects.jsonl", "not JSON")])


class Findings(ItemCase):
    def setUp(self) -> None:
        super().setUp()
        self.accepted()

    def refused(self, *args, word: str) -> None:
        status, body = items.add_finding(*args)
        self.assertEqual(status, 400, body)
        self.assertIn(word, body["error"])
        self.assertEqual(self.lines(paths.findings()), [])

    def test_read_back(self) -> None:
        status, row = items.add_finding("p1", "y" * 700, "moderate", "notes/findings.md:1", "pi")
        self.assertEqual(status, 200, row)
        self.assertEqual(len(row["text"]), 600)
        self.assertEqual(items.findings(), [row])

    def test_no_text(self) -> None:
        self.refused("p1", " ", "weak", "notes/findings.md:1", "pi", word="text")

    def test_bad_sure(self) -> None:
        self.refused("p1", "Late tide.", "certain", "notes/findings.md:1", "pi", word="sure")

    def test_no_source(self) -> None:
        self.refused("p1", "Late tide.", "weak", "", "pi", word="source")

    def test_no_by(self) -> None:
        self.refused("p1", "Late tide.", "weak", "notes/findings.md:1", "", word="by")

    def test_unknown_project(self) -> None:
        self.refused("p9", "Late tide.", "weak", "notes/findings.md:1", "pi", word="project")


class Chat(ItemCase):
    def setUp(self) -> None:
        super().setUp()
        self.accepted()

    def test_add_set_fold_order(self) -> None:
        first = items.add_chat("p1", "owner", "Why the east span?")
        self.assertEqual((first["state"], len(first["id"])), ("queued", 12))
        second = items.add_chat("p1", "pi", "It carries the most load.", reply_to=first["id"])
        self.assertEqual(second["state"], "answered")
        items.set_chat("p1", first["id"], "delivered")
        items.set_chat("p1", first["id"], "answered")
        got = items.chat("p1")
        self.assertEqual([(c["id"], c["state"]) for c in got], [(first["id"], "answered"), (second["id"], "answered")])
        self.assertEqual(got[1]["reply_to"], first["id"])

    def test_long_text_is_cut(self) -> None:
        self.assertEqual(len(items.add_chat("p1", "owner", "z" * 9000)["text"]), 8000)

    def test_unknown_project_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "project"):
            items.add_chat("p9", "owner", "Hello there.")
        self.assertEqual(items.chat("p9"), [])

    def test_bad_from_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "frm"):
            items.add_chat("p1", "someone", "Hello there.")
        self.assertEqual(items.chat("p1"), [])

    def test_empty_text_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "text"):
            items.add_chat("p1", "owner", "  ")
        self.assertEqual(items.chat("p1"), [])

    def test_set_chat_unknown_id_and_bad_state(self) -> None:
        row = items.add_chat("p1", "owner", "Hello there.")
        self.assertIsNone(items.set_chat("p1", "0" * 12, "delivered"))
        with self.assertRaisesRegex(ValueError, "state"):
            items.set_chat("p1", row["id"], "lost")
        self.assertEqual(len(self.lines(paths.chat("p1"))), 1)


class Feedback(ItemCase):
    def test_dedupe_by_gate_and_ref(self) -> None:
        first = items.add_feedback("U0002", "Kim", "Nice idea.", "slack:tides", ask_id="intake-intake-1", ref="r1")
        again = items.add_feedback("U0002", "Kim", "Nice idea, again.", "slack:tides", ask_id="intake-intake-1",
                                   ref="r1")
        self.assertEqual(again, first)
        self.assertEqual(len(items.feedback()), 1)
        items.add_feedback("U0002", "Kim", "Other.", "slack:tides", project="p1", ref="r2")
        items.add_feedback("U0002", "Kim", "No ref.", "slack:tides", project="p1")
        items.add_feedback("U0002", "Kim", "No ref.", "slack:tides", project="p1")
        self.assertEqual(len(items.feedback()), 4)
        self.assertEqual(items.feedback()[0]["ref"], "r1")

    def test_empty_text_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "text"):
            items.add_feedback("U0002", "Kim", " ", "slack:tides", ask_id="a")
        self.assertEqual(items.feedback(), [])
