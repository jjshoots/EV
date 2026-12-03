"""Tests of ev/care.py: when care is due, and the stash-compact-regain sequence (FakeDriver only)."""
import fcntl
import json
import os
import time

from ev import asks, care, config, driver as driver_module, items, paths, rows
from ev.driver import FakeDriver, Turn
from tests.fakes import EvCase

HANDOFF = "Goal: tide tables.\nState: two gauges read.\nNext action: read the south pier.\n"


def an_item() -> dict:
    return {"gate": "slack:tides", "ref": "1700.01", "author_id": "U0001", "author": "Sam",
            "text": "Is the north pier tide late?", "link": "https://example.org/thread/1"}


class CareCase(EvCase):
    def setUp(self) -> None:
        super().setUp()
        cfg = config.load()
        cfg["repos"] = [str(self.repo)]
        cfg["compact_at_tokens"] = 1000
        self.assertEqual(config.save(cfg), [])
        self.cfg = config.load()
        status, ask = items.add_item_with_intake(an_item())
        self.assertEqual(status, 200, ask)
        status, answer = rows.end_ask(ask["id"], "answer", "accept", "", by="owner", via="page")
        self.assertEqual(status, 200, answer)
        status, self.project = items.accept(ask, answer, self.cfg)
        self.assertEqual(status, 200, self.project)
        self.pid = self.project["id"]
        rows.append(paths.agent_sessions(), {"session_id": self.project["session_id"], "project": self.pid,
                                             "purpose": "start", "at": rows.now()})

    def row(self) -> dict:
        return items.projects()[self.pid]

    def write_status(self, **data) -> None:
        path = paths.status(self.pid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def big_turn(self, tokens: int = 5000) -> dict:
        """One ended ok turn of the project with this many tokens; returns driver.last_turn."""
        fake = FakeDriver(self.cfg, [Turn(ok=True, text="done", tokens=tokens)])
        fake.send(self.pid, self.project["session_id"], self.repo, "continue", "continue",
                  driver_module.pi_opts(self.cfg, self.project))
        return driver_module.last_turn(self.pid)

    def write_handoff(self, call: dict) -> Turn:
        paths.handoff(self.pid).write_text(HANDOFF, encoding="utf-8")
        return Turn(ok=True, text="written")

    def care_asks(self) -> list[dict]:
        found, decisions, _ = rows.read_all()
        return [a for a in rows.live_asks(found, decisions) if a["project"] == self.pid and a["kind"] == "care"]

    def purposes(self, fake: FakeDriver) -> list[str]:
        return [call["purpose"] for call in fake.calls]


class Due(CareCase):
    def test_above_the_limit_at_a_boundary_is_due(self) -> None:
        last = self.big_turn()
        self.write_status(state="working", step_boundary=True, next="x")
        self.assertTrue(care.due(self.row(), last, care.read_status(self.pid), self.cfg))

    def test_not_at_a_boundary_is_not_due(self) -> None:
        last = self.big_turn()
        self.write_status(state="working", step_boundary=False, next="x")
        self.assertFalse(care.due(self.row(), last, care.read_status(self.pid), self.cfg))

    def test_below_the_limit_is_not_due(self) -> None:
        last = self.big_turn(tokens=900)
        self.write_status(state="working", step_boundary=True, next="x")
        self.assertFalse(care.due(self.row(), last, care.read_status(self.pid), self.cfg))

    def test_no_status_is_not_due(self) -> None:
        self.assertFalse(care.due(self.row(), self.big_turn(), None, self.cfg))

    def test_care_in_progress_is_not_due(self) -> None:
        last = self.big_turn()
        self.write_status(state="working", step_boundary=True, next="x")
        row = items.set_project(self.pid, care="compact")
        self.assertFalse(care.due(row, last, care.read_status(self.pid), self.cfg))

    def test_a_boundary_served_by_the_last_care_is_not_due_again(self) -> None:
        self.write_status(state="working", step_boundary=True, next="x")
        fake = FakeDriver(self.cfg, [Turn(ok=True, text="back", tokens=5000)])
        fake.send(self.pid, self.project["session_id"], self.repo, "regain", "care:regain",
                  driver_module.pi_opts(self.cfg, self.project))
        last = self.big_turn()
        self.assertFalse(care.due(self.row(), last, care.read_status(self.pid), self.cfg))
        later = time.time() + 60
        os.utime(paths.status(self.pid), (later, later))
        self.assertTrue(care.due(self.row(), last, care.read_status(self.pid), self.cfg))

    def test_a_live_care_ask_blocks_due(self) -> None:
        last = self.big_turn()
        self.write_status(state="working", step_boundary=True, next="x")
        status, _ = asks.add_once(asks.runner_ask(self.pid, "care", "Care stopped?", "The hand-off failed."))
        self.assertEqual(status, 200)
        self.assertTrue(care.blocked(self.pid))
        self.assertFalse(care.due(self.row(), last, care.read_status(self.pid), self.cfg))


class ReadStatus(CareCase):
    def test_missing_is_none(self) -> None:
        self.assertIsNone(care.read_status(self.pid))

    def test_not_json_is_none(self) -> None:
        path = paths.status(self.pid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{state: working", encoding="utf-8")
        self.assertIsNone(care.read_status(self.pid))

    def test_bad_state_is_none(self) -> None:
        self.write_status(state="sleeping", step_boundary=True)
        self.assertIsNone(care.read_status(self.pid))

    def test_step_boundary_string_is_not_true(self) -> None:
        self.write_status(state="working", step_boundary="true", next="x")
        status = care.read_status(self.pid)
        self.assertIs(status["step_boundary"], False)

    def test_good_status_has_mtime(self) -> None:
        self.write_status(state="waiting", step_boundary=True, next="x")
        status = care.read_status(self.pid)
        self.assertIs(status["step_boundary"], True)
        self.assertEqual(status["_mtime"], os.stat(paths.status(self.pid)).st_mtime)


class Sequence(CareCase):
    def test_stash_compact_regain_in_one_session_and_no_start(self) -> None:
        fake = FakeDriver(self.cfg, [self.write_handoff, Turn(ok=True, compacted=True), Turn(ok=True)])
        for expected in ("stash", "regain", ""):
            care.step(self.row(), fake, self.cfg)
            self.assertEqual(self.row()["care"], expected)
        self.assertEqual(self.purposes(fake), ["care:stash", "care:compact", "care:regain"])
        self.assertEqual({call["kind"] for call in fake.calls}, {"send"})
        self.assertNotIn("start", [call["kind"] for call in fake.calls])
        self.assertEqual({call["session_id"] for call in fake.calls}, {self.project["session_id"]})
        self.assertEqual({str(call["cwd"]) for call in fake.calls}, {str(self.repo)})
        self.assertTrue(fake.calls[1]["prompt"].startswith("/compact Keep the path "))
        self.assertIn(str(paths.handoff(self.pid)), fake.calls[0]["prompt"])
        self.assertIn(str(paths.handoff(self.pid)), fake.calls[2]["prompt"])
        self.assertEqual(self.care_asks(), [])

    def test_failed_verify_is_one_care_ask_and_no_compact(self) -> None:
        cases = {
            "no file": lambda call: Turn(ok=True),
            "no next action": lambda call: (paths.handoff(self.pid).write_text("Goal: x.\n", encoding="utf-8"),
                                            Turn(ok=True))[1],
        }
        for name, stash in cases.items():
            with self.subTest(name):
                paths.handoff(self.pid).unlink(missing_ok=True)
                fake = FakeDriver(self.cfg, [stash, Turn(ok=True, compacted=True)])
                care.step(self.row(), fake, self.cfg)
                care.step(self.row(), fake, self.cfg)
                self.assertEqual(self.purposes(fake), ["care:stash"])
                self.assertEqual(len(self.care_asks()), 1)
                self.assertEqual(self.row()["care"], "")
                ask = self.care_asks()[0]
                self.assertEqual(ask["level"], "interrupt")
                self.assertIn("hand-off", ask["why_now"])
                rows.end_ask(ask["id"], "withdrawn", reason="Reset for the next case.", by="owner")

    def test_handoff_older_than_the_stash_start_fails(self) -> None:
        path = paths.handoff(self.pid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(HANDOFF, encoding="utf-8")
        old = time.time() - 100
        os.utime(path, (old, old))
        fake = FakeDriver(self.cfg, [Turn(ok=True), Turn(ok=True, compacted=True)])
        care.step(self.row(), fake, self.cfg)
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.purposes(fake), ["care:stash"])
        self.assertEqual(len(self.care_asks()), 1)
        self.assertIn("older", self.care_asks()[0]["why_now"])

    def test_verify_failing_twice_is_still_one_live_care_ask(self) -> None:
        fake = FakeDriver(self.cfg, [Turn(ok=True), Turn(ok=True)])
        care.step(self.row(), fake, self.cfg)
        care.step(self.row(), fake, self.cfg)
        items.set_project(self.pid, care="stash", care_since=time.time())
        care.step(self.row(), fake, self.cfg)
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(len(self.care_asks()), 1)
        self.assertNotIn("care:compact", self.purposes(fake))

    def test_compact_without_compacted_is_one_care_ask_and_no_regain(self) -> None:
        fake = FakeDriver(self.cfg, [self.write_handoff, Turn(ok=True, compacted=False), Turn(ok=True)])
        care.step(self.row(), fake, self.cfg)
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.purposes(fake), ["care:stash", "care:compact"])
        self.assertEqual(len(self.care_asks()), 1)
        self.assertIn("compact", self.care_asks()[0]["why_now"])
        self.assertEqual(self.row()["care"], "")
        self.write_status(state="working", step_boundary=True, next="x")
        last = {"ended": rows.now(), "ok": True, "tokens": 5000}
        self.assertFalse(care.due(self.row(), last, care.read_status(self.pid), self.cfg))

    def test_refused_send_changes_nothing(self) -> None:
        fake = FakeDriver(self.cfg, [self.write_handoff, Turn(ok=True, compacted=True), Turn(ok=True)])
        care.step(self.row(), fake, self.cfg)
        before = (self.lines(paths.turns()), self.row()["care"])
        with open(paths.session_lock(self.project["session_id"]), "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            care.step(self.row(), fake, self.cfg)
            self.assertEqual(self.row()["care"], "compact")
            self.assertEqual(self.care_asks(), [])
            self.assertEqual(self.lines(paths.turns()), before[0])
        self.assertEqual(self.purposes(fake), ["care:stash"])
        care.step(self.row(), fake, self.cfg)
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.purposes(fake), ["care:stash", "care:compact", "care:regain"])
        self.assertEqual(self.row()["care"], "")
        self.assertEqual(self.care_asks(), [])

    def test_refused_regain_keeps_regain(self) -> None:
        items.set_project(self.pid, care="regain", care_since=time.time())
        fake = FakeDriver(self.cfg, [Turn(ok=True)])
        with open(paths.session_lock(self.project["session_id"]), "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.row()["care"], "regain")
        self.assertEqual(fake.calls, [])

    def test_failed_regain_is_resent_then_one_care_ask(self) -> None:
        items.set_project(self.pid, care="regain", care_since=time.time())
        fake = FakeDriver(self.cfg, [Turn(ok=False, error="boom"), Turn(ok=False, error="boom"), Turn(ok=True)])
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.row()["care"], "regain")
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.row()["care"], "regain")
        self.assertEqual(self.care_asks(), [])
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.purposes(fake), ["care:regain", "care:regain"])
        self.assertEqual(len(self.care_asks()), 1)
        self.assertIn("read the hand-off back", self.care_asks()[0]["ask"])
        self.assertEqual(self.row()["care"], "")

    def test_regain_ok_after_one_failure_clears_care(self) -> None:
        items.set_project(self.pid, care="regain", care_since=time.time())
        fake = FakeDriver(self.cfg, [Turn(ok=False, error="boom"), Turn(ok=True)])
        care.step(self.row(), fake, self.cfg)
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.row()["care"], "")
        self.assertEqual(self.care_asks(), [])

    def test_failed_stash_is_resent_then_one_care_ask(self) -> None:
        def written_but_not_ok(call: dict) -> Turn:
            self.write_handoff(call)
            return Turn(ok=False, error="boom")

        fake = FakeDriver(self.cfg, [written_but_not_ok, written_but_not_ok, Turn(ok=True, compacted=True)])
        care.step(self.row(), fake, self.cfg)
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.row()["care"], "stash")
        self.assertEqual(self.care_asks(), [])
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.purposes(fake), ["care:stash", "care:stash"])
        self.assertEqual(len(self.care_asks()), 1)
        self.assertEqual(self.row()["care"], "")

    def test_care_ask_not_written_leaves_care_and_logs(self) -> None:
        fake = FakeDriver(self.cfg, [Turn(ok=True)])
        care.step(self.row(), fake, self.cfg)
        with paths.asks().open("a", encoding="utf-8") as out:
            out.write("not json\n")
        with self.assertLogs("ev.care", "ERROR") as logged:
            care.step(self.row(), fake, self.cfg)
        self.assertIn(self.pid, logged.output[0])
        self.assertEqual(self.row()["care"], "stash")
        self.assertEqual(self.purposes(fake), ["care:stash"])

    def test_kill_after_stash_row_before_send_sends_the_stash(self) -> None:
        items.set_project(self.pid, care="stash", care_since=time.time())
        fake = FakeDriver(self.cfg, [self.write_handoff])
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.purposes(fake), ["care:stash"])
        self.assertEqual(self.row()["care"], "stash")

    def test_kill_after_the_compact_turn_ended_does_not_compact_again(self) -> None:
        fake = FakeDriver(self.cfg, [self.write_handoff, Turn(ok=True, compacted=True), Turn(ok=True)])
        care.step(self.row(), fake, self.cfg)
        care.step(self.row(), fake, self.cfg)
        items.set_project(self.pid, care="compact")
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.purposes(fake), ["care:stash", "care:compact"])
        self.assertEqual(self.row()["care"], "regain")


class Verify(CareCase):
    def test_good_and_bad_files(self) -> None:
        path = self.tmp / "handoff.md"
        since = time.time() - 5
        self.assertTrue(care.verify_handoff(path, since))
        path.write_text("", encoding="utf-8")
        self.assertTrue(any("empty" in p for p in care.verify_handoff(path, since)))
        path.write_text(HANDOFF, encoding="utf-8")
        self.assertEqual(care.verify_handoff(path, since), [])
        self.assertTrue(any("older" in p for p in care.verify_handoff(path, time.time() + 100)))
