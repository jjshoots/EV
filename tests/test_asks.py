"""Tests of ev/asks.py: refusals, copied lines and hash, intake asks, add_once, runner_ask, check."""
import builtins
import json
import os
import pathlib
from unittest import mock

from ev import asks, config, items, paths, rows, runner
from tests.fakes import EvCase, good_ask, good_intake


class AskCase(EvCase):
    """A config with self.repo, and a project row for tide-tables in that repo."""

    def setUp(self) -> None:
        super().setUp()
        cfg = config.load()
        cfg["repos"] = [str(self.repo)]
        self.assertEqual(config.save(cfg), [])
        rows.append(paths.projects(), {"id": "tide-tables", "repo": str(self.repo), "state": "run", "at": rows.now()})
        self.source = self.repo / "notes" / "findings.md"

    def add(self, ask: dict | None = None, **changes) -> dict:
        status, row = asks.add(ask if ask is not None else good_ask(**changes))
        self.assertEqual(status, 200, row)
        return row

    def nothing_written(self) -> None:
        self.assertEqual(self.lines(paths.asks()), [], "a refused ask must append nothing")
        self.assertEqual(self.lines(paths.decisions()), [])

    def refused(self, ask: dict, word: str = "") -> dict:
        status, body = asks.add(ask)
        self.assertEqual(status, 400, body)
        self.assertTrue(body["problems"], body)
        if word:
            self.assertIn(word, body["error"])
        self.nothing_written()
        return body


class AddRefusals(AskCase):
    def change(self, fn) -> dict:
        ask = good_ask()
        fn(ask)
        return ask

    def test_good_ask_is_written_with_copied_lines_and_hash(self) -> None:
        row = self.add()
        stored = json.loads(self.lines(paths.asks())[0])
        self.assertEqual(row["id"], "tide-tables-close-1")
        claim = stored["rests_on"][0]
        self.assertEqual([c["t"] for c in claim["copied"]],
                         ["High tide at the north pier came 12 minutes late.", "The gauge was read twice a day."])
        self.assertEqual(len(claim["sha256"]), 64)
        self.assertEqual(stored["usd"], 2.5)

    def test_evs_own_keys_are_refused_on_an_ask_not_raised_by_the_runner(self) -> None:
        for key in ("stop", "close_project"):
            with self.subTest(key=key):
                body = self.refused(self.change(lambda a: a["choices"][1].update(key=key)), f"choices[1].key: {key}")
                self.assertIn("EV's own key", body["error"])
        self.add(asks.runner_ask("tide-tables", "stopped", "Look at it?", "It waits."))

    def test_evs_own_keys_are_the_closing_keys(self) -> None:
        self.assertEqual(set(asks.EV_KEYS), {"stop", items.CLOSE_KEY})
        self.assertEqual(set(runner.CLOSING_KEYS), set(asks.EV_KEYS))

    def test_no_ask(self) -> None:
        self.refused(self.change(lambda a: a.update(ask="")))

    def test_no_question(self) -> None:
        self.refused(self.change(lambda a: a.pop("question")))

    def test_no_answer_so_far(self) -> None:
        self.refused(self.change(lambda a: a.update(answer_so_far=" ")))

    def test_no_sure(self) -> None:
        self.refused(self.change(lambda a: a.pop("sure")))

    def test_no_pick(self) -> None:
        self.refused(self.change(lambda a: a.pop("pick")), "no pick")

    def test_no_by(self) -> None:
        self.refused(self.change(lambda a: a.pop("by")), "no by")

    def test_bad_pick_by(self) -> None:
        self.refused(self.change(lambda a: a.update(pick_by="someone")), "pick_by")

    def test_choice_with_no_consequence(self) -> None:
        self.refused(self.change(lambda a: a["choices"][0].pop("consequence")))

    def test_choice_with_no_cost(self) -> None:
        self.refused(self.change(lambda a: a["choices"][1].pop("usd")))

    def test_not_known_cost_with_no_note(self) -> None:
        self.refused(self.change(lambda a: a["choices"][2].pop("note")))

    def test_pick_with_no_why(self) -> None:
        self.refused(self.change(lambda a: a.update(why=" ")), "no why for the pick")

    def test_pick_with_no_would_change(self) -> None:
        self.refused(self.change(lambda a: a.pop("would_change")), "no would_change for the pick")

    def test_cost_that_is_not_finite(self) -> None:
        for bad in (float("inf"), float("nan"), json.loads("1e400")):
            self.refused(self.change(lambda a: a["choices"][1].update(usd=bad)), "choice Continue: no cost")

    def test_claim_with_no_lines(self) -> None:
        self.refused(self.change(lambda a: a["rests_on"][0].pop("lines")), "a claim with no lines")

    def test_more_than_five_rests_on(self) -> None:
        self.refused(self.change(lambda a: a.update(rests_on=[{"type": "open", "text": f"Point {n}."} for n in range(6)])))

    def test_link_that_is_not_http_or_local(self) -> None:
        self.refused(self.change(lambda a: a.update(demo="javascript:alert(1)")))

    def test_http_link_and_local_path_are_accepted(self) -> None:
        self.add(demo="https://example.org/demo")
        self.add(demo="notes/demo.html")
        self.assertEqual(len(self.lines(paths.asks())), 2)

    def test_unknown_kind(self) -> None:
        self.refused(good_ask(kind="party"), "kind")

    def test_non_intake_with_empty_rests_on(self) -> None:
        self.refused(good_ask(rests_on=[]), "rests_on")

    def test_non_intake_on_the_intake_project(self) -> None:
        self.refused(good_ask(project="intake", rests_on=[{"type": "open", "text": "Nothing yet."}]), "project")

    def test_pick_by_none_with_a_pick(self) -> None:
        self.refused(good_ask(kind="stopped", pick_by="none"), "pick")

    def test_pick_by_none_with_empty_pick_accepted_for_stopped(self) -> None:
        row = self.add(kind="stopped", pick="", pick_by="none")
        self.assertEqual((row["id"], row["pick"]), ("tide-tables-stopped-1", ""))
        self.assertNotIn("usd", row)

    def test_path_under_a_blocked_part_refused_without_touching_the_folder(self) -> None:
        secret = self.repo / "data" / "cases.md"
        secret.parent.mkdir()
        secret.write_text("one\ntwo\n")
        touched = []
        real = {"open": builtins.open, "stat": os.stat, "lstat": os.lstat, "scandir": os.scandir,
                "path_open": pathlib.Path.open}

        def watch(name):
            def call(target, *args, **kwargs):
                text = str(os.fspath(target)) if isinstance(target, (str, os.PathLike)) else str(target)
                if "data" in pathlib.PurePath(text).parts:
                    touched.append((name, text))
                return real[name](target, *args, **kwargs)
            return call

        with mock.patch("builtins.open", watch("open")), mock.patch("os.stat", watch("stat")), \
                mock.patch("os.lstat", watch("lstat")), mock.patch("os.scandir", watch("scandir")), \
                mock.patch.object(pathlib.Path, "open", watch("path_open")):
            body = self.refused(self.change(lambda a: a["rests_on"][0].update(path="data/cases.md", lines="1-2")),
                                "blocked folder")
        self.assertEqual(touched, [])
        self.assertIn("rests_on 1", body["problems"][0])

    def test_blocked_parts_come_from_config(self) -> None:
        (self.repo / "vault").mkdir()
        (self.repo / "vault" / "x.md").write_text("one\n")
        cfg = config.load()
        cfg["blocked_parts"] = ["vault"]
        self.assertEqual(config.save(cfg), [])
        self.refused(self.change(lambda a: a["rests_on"][0].update(path="vault/x.md", lines="1")), "blocked folder")

    def test_claim_path_that_escapes_the_repo(self) -> None:
        outside = self.tmp / "outside.md"
        outside.write_text("one\ntwo\n")
        self.refused(self.change(lambda a: a["rests_on"][0].update(path="../outside.md", lines="1")), "inside the repo")

    def test_claim_path_through_a_symlink_that_escapes_the_repo(self) -> None:
        outside = self.tmp / "outside.md"
        outside.write_text("one\ntwo\n")
        (self.repo / "notes" / "link.md").symlink_to(outside)
        self.refused(self.change(lambda a: a["rests_on"][0].update(path="notes/link.md", lines="1")), "inside the repo")

    def test_claim_for_a_project_with_no_project_row(self) -> None:
        self.refused(good_ask(project="bridge-loads"), "no repo in config for bridge-loads")

    def test_claim_for_a_project_whose_repo_is_not_in_config(self) -> None:
        rows.append(paths.projects(), {"id": "bridge-loads", "repo": str(self.tmp / "elsewhere"), "state": "run",
                                       "at": rows.now()})
        self.refused(good_ask(project="bridge-loads"), "no repo in config for bridge-loads")

    def test_incoming_copied_sha256_id_at_are_overwritten(self) -> None:
        ask = good_ask(id="tide-tables-close-99", at="yesterday", usd=999)
        ask["rests_on"][0].update(copied=[{"n": 1, "t": "made up"}], sha256="0" * 64)
        ask["rests_on"].append({"type": "open", "text": "The cause.", "copied": "x", "sha256": "y"})
        row = self.add(ask)
        self.assertEqual(row["id"], "tide-tables-close-1")
        self.assertNotEqual(row["at"], "yesterday")
        self.assertEqual(row["usd"], 2.5)
        claim = row["rests_on"][0]
        self.assertEqual(claim["copied"][0]["t"], "High tide at the north pier came 12 minutes late.")
        self.assertNotEqual(claim["sha256"], "0" * 64)
        self.assertNotIn("copied", row["rests_on"][1])
        self.assertNotIn("sha256", row["rests_on"][1])


class Intake(AskCase):
    def test_pick_less_intake_is_a_good_row_with_no_bad_line(self) -> None:
        row = self.add(good_intake())
        self.assertEqual((row["id"], row["pick"], row["rests_on"]), ("intake-intake-1", "", []))
        found, _, bad = rows.read_all()
        self.assertEqual((len(found), bad), (1, []))
        self.assertEqual(asks.check(), [])

    def test_intake_with_a_pick(self) -> None:
        self.refused(good_intake(pick="accept"), "pick")

    def test_intake_with_rests_on_allowed(self) -> None:
        self.add(good_intake(rests_on=[{"type": "open", "text": "The request names no gauge."}]))

    def test_intake_on_another_project(self) -> None:
        self.refused(good_intake(project="tide-tables"), "project")

    def test_intake_with_no_request_text(self) -> None:
        ask = good_intake()
        ask["request"]["text"] = " "
        self.refused(ask, "request.text")

    def test_intake_with_no_request(self) -> None:
        ask = good_intake()
        ask.pop("request")
        self.refused(ask, "request")

    def test_intake_with_other_choice_keys(self) -> None:
        ask = good_intake()
        ask["choices"][1]["key"] = "later"
        self.refused(ask, "accept and drop")

    def test_intake_with_a_pick_by(self) -> None:
        self.refused(good_intake(pick_by="pi"), "pick_by")


class Once(AskCase):
    def stopped(self) -> dict:
        return asks.runner_ask("tide-tables", "stopped", "The agent stopped. Continue?", "No status after a turn.")

    def test_runner_ask_passes_refusals(self) -> None:
        self.assertEqual(asks.refusals(self.stopped()), [])
        ask = self.stopped()
        self.assertEqual((ask["by"], ask["pick"], ask["pick_by"], ask["level"]), ("runner", "", "none", "interrupt"))
        self.assertEqual([c["key"] for c in ask["choices"]], ["continue", "stop"])

    def test_add_once_twice_gives_one_row_and_the_same_id(self) -> None:
        first = asks.add_once(self.stopped())
        second = asks.add_once(self.stopped())
        self.assertEqual((first[0], second[0]), (200, 200))
        self.assertEqual(first[1]["id"], second[1]["id"])
        self.assertEqual(len(self.lines(paths.asks())), 1)

    def test_add_once_after_the_first_ended_writes_a_second(self) -> None:
        first = asks.add_once(self.stopped())[1]
        self.assertEqual(rows.end_ask(first["id"], "answer", "continue", "Go on with it.", "owner")[0], 200)
        status, second = asks.add_once(self.stopped())
        self.assertEqual(status, 200, second)
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(len(self.lines(paths.asks())), 2)

    def test_add_once_refuses_a_bad_ask(self) -> None:
        ask = self.stopped()
        ask["by"] = ""
        status, body = asks.add_once(ask)
        self.assertEqual(status, 400)
        self.assertIn("no by", body["problems"])
        self.nothing_written()


class Scope(AskCase):
    """A scope question (design 3.4, S5): 2500 characters, one live per project, outside the cap of two."""

    def scope(self, text: str = "1. Which pier?", **changes) -> dict:
        return {**asks.question_ask("tide-tables", text, "It picks the pier.", "pi"), "scope": True, **changes}

    def test_a_scope_question_up_to_the_scope_cap_is_written(self) -> None:
        row = self.add(self.scope("x" * asks.MAX_SCOPE_ASK))
        self.assertIs(row["scope"], True)

    def test_a_scope_question_over_the_scope_cap_is_refused(self) -> None:
        self.refused(self.scope("x" * (asks.MAX_SCOPE_ASK + 1)), "a scope question has at most 2500 characters")

    def test_a_scope_flag_that_is_not_a_bool_is_refused(self) -> None:
        self.refused(self.scope(scope="yes"), "scope: must be true or false")

    def test_an_intake_question_is_not_a_scope_question(self) -> None:
        ask = {**asks.question_ask("intake", "Which pier?", "It picks the pier.", "runner", item_id="i1"),
               "scope": True}
        self.refused(ask, "is not a scope question")

    def test_a_second_live_scope_question_is_refused_and_two_questions_still_fit(self) -> None:
        self.add(self.scope())
        status, body = asks.add(self.scope("1. Which gauge?"))
        self.assertEqual(status, 409, body)
        self.assertIn("already has a live scope question", body["error"])
        for text in ("Which pier?", "Which weeks?"):
            self.add(asks.question_ask("tide-tables", text, "It picks the pier.", "pi"))
        self.assertEqual(len(self.lines(paths.asks())), 3)


class Reads(AskCase):
    def test_check_fails_when_a_cited_source_changed(self) -> None:
        self.add()
        self.assertEqual(asks.check(), [])
        self.source.write_text("High tide at the north pier came 19 minutes late.\nThe gauge was read twice a day.\n")
        problems = asks.check()
        self.assertEqual(len(problems), 1)
        self.assertIn("source changed since written", problems[0])

    def test_an_ended_ask_is_not_checked(self) -> None:
        row = self.add()
        rows.end_ask(row["id"], "answer", "Close", "", "owner")
        self.source.write_text("changed\n")
        self.assertEqual(asks.check(), [])

    def test_check_names_a_project_whose_repo_left_the_config(self) -> None:
        row = self.add()
        cfg = config.load()
        cfg["repos"] = []
        self.assertEqual(config.save(cfg), [])
        self.assertEqual(asks.check(), [f"project: no repo in config for tide-tables (ask {row['id']})"])

    def test_bad_line_is_reported(self) -> None:
        self.add()
        with paths.asks().open("a") as out:
            out.write("{not json\n")
        problems = asks.check()
        self.assertEqual(problems, ["bad line: asks.jsonl line 2 (not JSON)"])

    def test_replaces_writes_the_new_ask_and_the_withdraw(self) -> None:
        first = self.add()["id"]
        status, row = asks.add(good_ask(), replaces=first)
        self.assertEqual((status, row["id"]), (200, "tide-tables-close-2"))
        ended = [json.loads(line) for line in self.lines(paths.decisions())]
        self.assertEqual([(d["ask_id"], d["end"]) for d in ended], [(first, "withdrawn")])
