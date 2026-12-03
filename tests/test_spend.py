"""Tests of ev/spend.py: refusals, totals, left, check, and agents (live turns and transcript times)."""
import builtins
import inspect
import io
import json
import os
import pathlib
import time
from unittest import mock

from ev import asks, config, paths, rows, spend
from tests.fakes import EvCase, good_ask


class SpendCase(EvCase):
    def setUp(self) -> None:
        super().setUp()
        cfg = config.load()
        cfg["repos"] = [str(self.repo)]
        self.assertEqual(config.save(cfg), [])
        rows.append(paths.projects(), {"id": "tide-tables", "repo": str(self.repo), "state": "run", "at": rows.now()})

    def row(self, project: str, kind: str, usd: float, by: str = "") -> None:
        by = by or ("owner" if kind == "grant" else "a test")
        body = spend.add({"project": project, "type": kind, "usd": usd, "source": "owner said", "by": by})
        self.assertEqual(body[0], 200, body)

    def spend_rows(self) -> list[dict]:
        return rows.read_rows(paths.spend(), spend.SPEND_NEED)[0]

    def totals(self) -> dict:
        found, decisions, _ = rows.read_all()
        return spend.totals(self.spend_rows(), rows.live_asks(found, decisions))

    def add_ask(self, **changes) -> str:
        status, row = asks.add(good_ask(**changes))
        self.assertEqual(status, 200, row)
        return row["id"]

    def refused(self, row: dict) -> None:
        status, body = spend.add(row)
        self.assertEqual(status, 400, body)
        self.assertEqual(self.lines(paths.spend()), [], "a refused row must append nothing")


GOOD = {"project": "tide-tables", "type": "spend", "usd": 1, "source": "notes/findings.md:1-2", "by": "a test"}


class Spend(SpendCase):
    def test_totals_arithmetic(self) -> None:
        self.row("tide-tables", "grant", 50)
        self.row("tide-tables", "grant", 50)
        self.row("tide-tables", "spend", 90)
        self.row("tide-tables", "spend", 7)
        self.row("tide-tables", "plan", 1)
        self.row("other", "spend", 4)
        self.add_ask()  # the pick costs $2.50
        got = self.totals()
        first, second = got["projects"]
        self.assertEqual((first["project"], first["budget"], first["current"], first["projected"]),
                         ("tide-tables", 100, 97, 100.5))
        self.assertEqual((first["at_least"], first["over"]), (False, True))
        self.assertEqual((second["project"], second["budget"], second["current"], second["projected"], second["over"]),
                         ("other", None, 4, 4, False))
        self.assertEqual(got["total"], {"budget": 100, "current": 101, "projected": 104.5, "at_least": False,
                                        "no_budget": ["other"]})

    def test_a_pick_with_a_cost_that_is_not_known_makes_projected_at_least(self) -> None:
        self.row("tide-tables", "grant", 100)
        self.row("tide-tables", "spend", 97)
        self.add_ask(pick="Look")
        got = self.totals()
        self.assertEqual((got["projects"][0]["projected"], got["projects"][0]["at_least"], got["projects"][0]["over"]),
                         (97, True, False))
        self.assertTrue(got["total"]["at_least"])

    def test_an_answered_ask_leaves_the_projection(self) -> None:
        self.row("tide-tables", "spend", 10)
        ask_id = self.add_ask()
        self.assertEqual(self.totals()["projects"][0]["projected"], 12.5)
        rows.end_ask(ask_id, "answer", "Close", "", "owner")
        self.assertEqual(self.totals()["projects"][0]["projected"], 10)

    def test_an_ask_with_no_pick_adds_nothing(self) -> None:
        self.row("tide-tables", "spend", 10)
        self.add_ask(kind="stopped", pick="", pick_by="none")
        got = self.totals()
        self.assertEqual(([p["project"] for p in got["projects"]], got["projects"][0]["projected"]),
                         (["tide-tables"], 10))
        self.assertFalse(got["total"]["at_least"])

    def test_bad_rows_are_refused_by_add(self) -> None:
        for change in ({"usd": "five"}, {"usd": None}, {"usd": float("nan")}, {"source": ""}, {"source": "somewhere"},
                       {"source": "data/ledger.md:1"}, {"project": ""}, {"by": ""}):
            status, body = spend.add({**GOOD, **change})
            self.assertEqual(status, 400, change)
        self.assertEqual(self.lines(paths.spend()), [])
        self.assertEqual(spend.add(GOOD)[0], 200)

    def test_negative_usd(self) -> None:
        self.refused({**GOOD, "usd": -1})

    def test_usd_that_is_not_finite(self) -> None:
        for bad in (float("inf"), json.loads("1e400")):
            self.refused({**GOOD, "usd": bad})

    def test_check_names_a_project_whose_repo_left_the_config(self) -> None:
        self.assertEqual(spend.add(GOOD)[0], 200)
        cfg = config.load()
        cfg["repos"] = []
        self.assertEqual(config.save(cfg), [])
        self.assertEqual(spend.check(), ["spend row 1 (tide-tables): project: no repo in config for tide-tables"])

    def test_unknown_type(self) -> None:
        self.refused({**GOOD, "type": "refund"})

    def test_grant_by_someone_other_than_the_owner(self) -> None:
        self.refused({**GOOD, "type": "grant", "by": "pi"})

    def test_source_under_a_blocked_folder(self) -> None:
        self.refused({**GOOD, "source": "data/ledger.md:1"})

    def test_grant_by_owner_from_an_intake_is_accepted(self) -> None:
        status, row = spend.add({"project": "tide-tables", "type": "grant", "usd": 20, "source": "intake intake-intake-1",
                                 "by": "owner"})
        self.assertEqual((status, row["by"], row["source"]), (200, "owner", "intake intake-intake-1"))

    def test_left_arithmetic(self) -> None:
        self.row("tide-tables", "grant", 20)
        self.row("tide-tables", "grant", 5.5)
        self.row("tide-tables", "spend", 3.25)
        self.row("tide-tables", "plan", 100)
        self.row("other", "spend", 4)
        found = self.spend_rows()
        self.assertEqual(spend.left("tide-tables", found), 22.25)
        self.assertEqual(spend.left("other", found), -4)
        self.assertEqual(spend.left("nobody", found), 0)

    def test_check(self) -> None:
        self.assertEqual(spend.add(GOOD)[0], 200)
        self.assertEqual(spend.check(), [])
        rows.append(paths.spend(), {**GOOD, "source": "notes/gone.md:1", "at": rows.now()})
        rows.append(paths.spend(), {**GOOD, "type": "grant", "at": rows.now()})
        with paths.spend().open("a") as out:
            out.write("{not json\n")
        problems = spend.check()
        self.assertEqual(problems[0], "bad line: spend.jsonl line 4 (not JSON)")
        self.assertTrue(any("does not exist" in p for p in problems), problems)
        self.assertTrue(any("grant is made by the owner" in p for p in problems), problems)


class Agents(SpendCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.tmp / "transcripts"
        (self.root / "work-a").mkdir(parents=True)
        (self.root / "work-b").mkdir(parents=True)
        patcher = mock.patch.object(spend, "transcripts_root", return_value=self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def session(self, session_id: str, project: str = "tide-tables") -> None:
        rows.append(paths.agent_sessions(), {"session_id": session_id, "project": project, "purpose": "pi",
                                             "at": rows.now()})

    def touch(self, path: pathlib.Path, age: float, at: float) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("never read")
        os.utime(path, (at - age, at - age))

    def turn(self, turn_id: str, project: str, session_id: str, ended: bool = False) -> None:
        rows.append(paths.turns(), {"turn_id": turn_id, "project": project, "session_id": session_id,
                                    "purpose": "continue", "pid": 0, "started": rows.now()})
        if ended:
            rows.append(paths.turns(), {"turn_id": turn_id, "ended": rows.now(), "ok": True, "tokens": 10,
                                        "compacted": False, "error": ""})

    def test_fresh_time_counts_and_old_does_not(self) -> None:
        at = time.time()
        self.session("s1")
        self.touch(self.root / "work-a" / "s1.jsonl", 5, at)
        self.touch(self.root / "work-a" / "s1" / "subagents" / "agent-a.jsonl", spend.ACTIVE_SECONDS - 10, at)
        self.touch(self.root / "work-a" / "s1" / "subagents" / "agent-b.jsonl", spend.ACTIVE_SECONDS + 10, at)
        self.touch(self.root / "work-a" / "s1" / "subagents" / "notes.txt", 1, at)
        self.touch(self.root / "work-b" / "other.jsonl", 1, at)
        got = spend.agents(at)
        self.assertEqual((got["helpers"], got["problems"]), (2, []))
        self.assertEqual(spend.agents(at + 3600)["helpers"], 0)
        self.assertEqual(spend.ACTIVE_SECONDS, 120)

    def test_live_turn_counts_per_project_and_ended_turn_does_not(self) -> None:
        self.turn("t1", "tide-tables", "s1")
        self.turn("t2", "tide-tables", "s1", ended=True)
        self.turn("t3", "bridge-loads", "s2")
        self.turn("t4", "", "s3")
        self.turn("t5", "bridge-loads", "s2", ended=True)
        got = spend.agents()
        self.assertEqual((got["total"], got["by_project"]), (3, {"tide-tables": 1, "bridge-loads": 1}))

    def test_missing_transcript_of_a_live_session_is_reported(self) -> None:
        self.session("s9")
        self.turn("t1", "tide-tables", "s9")
        got = spend.agents()
        self.assertEqual((got["helpers"], got["total"]), (0, 1))
        self.assertEqual(got["problems"], ["no transcript found for a live turn of tide-tables"])

    def test_unsafe_session_id_is_reported_without_the_id(self) -> None:
        self.session("../x9")
        self.assertEqual(spend.agents()["problems"], ["agent_sessions.jsonl: a session id is not a safe name"])

    def test_bad_line_is_reported(self) -> None:
        paths.ensure()
        paths.turns().write_text("{not json\n")
        self.assertEqual(spend.agents()["problems"], ["bad line: turns.jsonl line 1 (not JSON)"])

    def test_no_transcript_is_opened(self) -> None:
        for function in (spend.agents, spend._session_times, spend._stat_files):
            code = inspect.getsource(function)
            for word in ("open(", "read_text", "read_bytes", ".read("):
                self.assertNotIn(word, code, f"{function.__name__} must not read a file")
        at = time.time()
        self.session("s2")
        transcript = self.root / "work-a" / "s2.jsonl"
        self.touch(transcript, 1, at)
        self.touch(self.root / "work-a" / "s2" / "subagents" / "agent-a.jsonl", 1, at)
        os.chmod(transcript, 0)  # a file that cannot be opened still counts: only its time is read
        self.addCleanup(os.chmod, transcript, 0o600)
        opened = []
        real_open, real_io_open, real_path_open = builtins.open, io.open, pathlib.Path.open

        def guard(real):
            def call(target, *args, **kwargs):
                if isinstance(target, (str, os.PathLike)) and str(self.root) in os.fspath(target):
                    opened.append(os.fspath(target))
                    raise AssertionError(f"a transcript was opened: {target}")
                return real(target, *args, **kwargs)
            return call

        with mock.patch("builtins.open", guard(real_open)), mock.patch("io.open", guard(real_io_open)), \
                mock.patch.object(pathlib.Path, "open", guard(real_path_open)):
            got = spend.agents(at)
        self.assertEqual((got["helpers"], opened), (2, []))
