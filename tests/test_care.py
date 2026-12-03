"""Tests of ev/care.py: the compact suggestion, the agent's ping, and the compact-regain sequence (FakeDriver only)."""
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


class Hint(CareCase):
    """Owner ruling 2026-12-03: EV only suggests a compact; the agent decides when."""

    def test_above_the_limit_the_hint_is_a_suggestion_with_the_command(self) -> None:
        self.big_turn()
        text = care.hint(self.row(), self.cfg)
        self.assertIn("suggestion, not an order", text)
        self.assertIn("ev pi compact", text)
        self.assertIn(str(paths.handoff(self.pid)), text)
        self.assertIn("You decide when", text)

    def test_below_the_limit_there_is_no_hint(self) -> None:
        self.big_turn(tokens=900)
        self.assertEqual(care.hint(self.row(), self.cfg), "")

    def test_no_hint_while_care_is_in_progress_or_a_care_ask_is_live(self) -> None:
        self.big_turn()
        self.assertEqual(care.hint(items.set_project(self.pid, care="compact"), self.cfg), "")
        items.set_project(self.pid, care="")
        status, _ = asks.add_once(asks.runner_ask(self.pid, "care", "Care stopped?", "The compact failed."))
        self.assertEqual(status, 200)
        self.assertEqual(care.hint(self.row(), self.cfg), "")

    def test_after_a_hint_again_only_after_n_more_turns(self) -> None:
        self.big_turn()
        items.set_project(self.pid, **care.hint_mark(self.pid))
        for _ in range(care.HINT_EVERY_TURNS - 1):
            self.big_turn()
            self.assertEqual(care.hint(self.row(), self.cfg), "")
        self.big_turn()
        self.assertNotEqual(care.hint(self.row(), self.cfg), "")

    def test_a_compact_after_the_hint_makes_a_new_crossing(self) -> None:
        items.set_project(self.pid, care_hint_at=time.time() - 5, care_hint_n=0)
        fake = FakeDriver(self.cfg, [Turn(ok=True, text="back", tokens=5000)])
        fake.send(self.pid, self.project["session_id"], self.repo, "regain", "care:regain",
                  driver_module.pi_opts(self.cfg, self.project))
        self.assertNotEqual(care.hint(self.row(), self.cfg), "")

    def test_the_hint_names_the_stash_skill_of_the_repo(self) -> None:
        folder = self.repo / ".claude" / "skills" / "pre-compact-stashaway"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("---\nname: pre-compact-stashaway\n---\n", encoding="utf-8")
        self.big_turn()
        text = care.hint(self.row(), {**self.cfg, "stash_skill": "pre-compact-stashaway"})
        self.assertIn("run the skill `pre-compact-stashaway`", text)

    def test_no_ping_no_compact_however_many_turns(self) -> None:
        fake = FakeDriver(self.cfg, [Turn(ok=True, tokens=5000)] * 12)
        for _ in range(12):
            fake.send(self.pid, self.project["session_id"], self.repo, "continue", "continue",
                      driver_module.pi_opts(self.cfg, self.project))
            care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.purposes(fake), ["continue"] * 12)
        self.assertEqual(self.row()["care"], "")


class Request(CareCase):
    """`ev pi compact`: the agent's ping. The hand-off must be written in the current turn."""

    def ping_in_turn(self, write: str | None = HANDOFF, age: float = 0.0) -> list:
        """Run care.request_compact inside a live turn of the project; returns its problems."""
        out = []

        def turn(call: dict) -> Turn:
            if write is not None:
                path = paths.handoff(self.pid)
                path.write_text(write, encoding="utf-8")
                if age:
                    os.utime(path, (time.time() - age, time.time() - age))
            out.extend(care.request_compact(self.pid))
            return Turn(ok=True, tokens=5000)

        FakeDriver(self.cfg, [turn]).send(self.pid, self.project["session_id"], self.repo, "go", "continue",
                                          driver_module.pi_opts(self.cfg, self.project))
        return out

    def test_a_good_hand_off_records_the_request(self) -> None:
        self.assertEqual(self.ping_in_turn(), [])
        self.assertEqual(self.row()["care"], "compact")

    def test_a_stale_hand_off_is_refused_and_nothing_is_written(self) -> None:
        problems = self.ping_in_turn(age=100)
        self.assertTrue(any("older than the start of this turn" in p for p in problems), problems)
        self.assertEqual(self.row()["care"], "")

    def test_a_hand_off_with_no_next_action_is_refused(self) -> None:
        problems = self.ping_in_turn(write="Goal: x.\n")
        self.assertTrue(any("Next action:" in p for p in problems), problems)
        self.assertEqual(self.row()["care"], "")

    def test_no_live_turn_is_refused(self) -> None:
        paths.handoff(self.pid).parent.mkdir(parents=True, exist_ok=True)
        paths.handoff(self.pid).write_text(HANDOFF, encoding="utf-8")
        self.assertTrue(any("no live turn" in p for p in care.request_compact(self.pid)))
        self.assertEqual(self.row()["care"], "")

    def test_a_second_request_while_care_runs_is_refused(self) -> None:
        self.assertEqual(self.ping_in_turn(), [])
        self.assertTrue(any("already in progress" in p for p in self.ping_in_turn()))

    def test_an_old_stash_state_is_cleared_and_sends_nothing(self) -> None:
        with open(paths.projects(), "a", encoding="utf-8") as out:
            out.write(json.dumps({**self.row(), "care": "stash", "at": rows.now()}) + "\n")
        fake = FakeDriver(self.cfg)
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.row()["care"], "")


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
    def requested(self) -> None:
        """The agent's ping was recorded (as `ev pi compact` does after a good hand-off)."""
        paths.handoff(self.pid).parent.mkdir(parents=True, exist_ok=True)
        paths.handoff(self.pid).write_text(HANDOFF, encoding="utf-8")
        items.set_project(self.pid, care="compact", care_since=time.time())

    def test_compact_then_regain_in_one_session_and_no_start(self) -> None:
        self.requested()
        fake = FakeDriver(self.cfg, [Turn(ok=True, compacted=True), Turn(ok=True)])
        for expected in ("regain", ""):
            care.step(self.row(), fake, self.cfg)
            self.assertEqual(self.row()["care"], expected)
        self.assertEqual(self.purposes(fake), ["care:compact", "care:regain"])
        self.assertEqual({call["kind"] for call in fake.calls}, {"send"})
        self.assertEqual({call["session_id"] for call in fake.calls}, {self.project["session_id"]})
        self.assertEqual({str(call["cwd"]) for call in fake.calls}, {str(self.repo)})
        self.assertTrue(fake.calls[0]["prompt"].startswith("/compact Keep the path "))
        self.assertIn(str(paths.handoff(self.pid)), fake.calls[1]["prompt"])
        self.assertEqual(self.care_asks(), [])

    def test_no_care_state_sends_nothing(self) -> None:
        fake = FakeDriver(self.cfg)
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(fake.calls, [])

    def test_compact_without_compacted_is_one_care_ask_and_no_regain(self) -> None:
        self.requested()
        fake = FakeDriver(self.cfg, [Turn(ok=True, compacted=False), Turn(ok=True)])
        care.step(self.row(), fake, self.cfg)
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.purposes(fake), ["care:compact"])
        self.assertEqual(len(self.care_asks()), 1)
        self.assertIn("compact", self.care_asks()[0]["why_now"])
        self.assertEqual(self.row()["care"], "")

    def test_refused_send_changes_nothing(self) -> None:
        self.requested()
        fake = FakeDriver(self.cfg, [Turn(ok=True, compacted=True), Turn(ok=True)])
        before = self.lines(paths.turns())
        with open(paths.session_lock(self.project["session_id"]), "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            care.step(self.row(), fake, self.cfg)
            self.assertEqual(self.row()["care"], "compact")
            self.assertEqual(self.care_asks(), [])
            self.assertEqual(self.lines(paths.turns()), before)
        care.step(self.row(), fake, self.cfg)
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.purposes(fake), ["care:compact", "care:regain"])
        self.assertEqual(self.row()["care"], "")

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

    def test_kill_after_the_compact_turn_ended_does_not_compact_again(self) -> None:
        self.requested()
        fake = FakeDriver(self.cfg, [Turn(ok=True, compacted=True), Turn(ok=True)])
        care.step(self.row(), fake, self.cfg)
        items.set_project(self.pid, care="compact")
        care.step(self.row(), fake, self.cfg)
        self.assertEqual(self.purposes(fake), ["care:compact"])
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
