"""The restart contract (design 3.2, R1-R3, R6): items.restart and what the runner does after it. FakeDriver and
FakeChannel only; a temp EV_HOME."""
import os
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest import mock

from ev import config, items, paths, rows, runner
from ev.channels import FakeChannel
from ev.driver import FakeDriver, Turn
from tests.fakes import make_repo
from tests.test_runner import GATE, RunnerCase, channel_item


@contextmanager
def earlier(seconds: int = 30):
    """Rows written inside are dated `seconds` ago: they happened well before a restart."""
    stamp = (datetime.now().astimezone() - timedelta(seconds=seconds)).isoformat(timespec="seconds")
    with mock.patch.object(rows, "now", return_value=stamp):
        yield


class RestartCase(RunnerCase):
    def close_ask(self) -> dict:
        found = [a for a in self.runner_asks(kind="close", live_only=True) if a["by"] == "runner"]
        self.assertEqual(len(found), 1)
        return found[0]

    def done_by_owner(self, script=()) -> FakeDriver:
        """p1 started, wrote status done, and the owner closed it on the page, all well before now."""
        fake = self.started([self.status_turn("done"), *script])
        with earlier():
            self.tick(fake)
            items.end_ask(self.close_ask()["id"], "answer", runner.CLOSE_KEY, by="owner", via="page")
            self.tick(fake)
        old = time.time() - 30
        os.utime(paths.status("p1"), (old, old))
        self.assertEqual(self.project()["state"], "done")
        return fake

    def restarted(self, text: str = "Now read span 3.") -> dict:
        status, row = items.restart("p1", text, "cli")
        self.assertEqual(status, 200, row)
        return row


class Refusals(RestartCase):
    def test_a_running_project_does_not_restart(self) -> None:
        self.started([self.status_turn("working")])
        status, body = items.restart("p1", "", "cli")
        self.assertEqual(status, 409)
        self.assertIn("only a done or stopped project restarts", body["error"])
        self.assertEqual(self.project()["state"], "run")

    def test_an_unknown_project_does_not_restart(self) -> None:
        self.assertEqual(items.restart("p9", "", "cli")[0], 400)

    def test_a_repo_that_does_not_resolve_does_not_restart(self) -> None:
        self.done_by_owner()
        cfg = config.load()
        cfg["repos"] = [str(make_repo(self.tmp, "other"))]
        self.assertEqual(config.save(cfg), [])
        status, body = items.restart("p1", "", "cli")
        self.assertEqual(status, 409)
        self.assertIn("not in config repos", body["error"])
        self.assertEqual(self.project()["state"], "done")
        self.assertEqual([e for e in items.events(project="p1") if e["kind"] == "restarted"], [])


class Fields(RestartCase):
    def test_the_row_keeps_its_ids_and_gets_state_start(self) -> None:
        self.done_by_owner()
        items.add_finding("p1", "Span 1 is within the limit.", "strong", "a.csv", "pi")
        before = self.project()
        row = self.restarted()
        for name in ("id", "session_id", "token", "thread", "item_id", "gate"):
            self.assertEqual(row[name], before[name], name)
        self.assertEqual((row["state"], row["error"], row["repo"]), ("start", "", str(self.repo)))
        self.assertTrue(row["restarted_at"])
        self.assertEqual(self.project()["restarted_at"], row["restarted_at"])
        self.assertEqual(len([f for f in items.findings() if f["project"] == "p1"]), 1)
        self.assertEqual(items.now_state(project="p1"), "running")
        chat = [m for m in items.chat("p1") if m["from"] == "owner"]
        self.assertEqual([(m["text"], m["state"], m["via"]) for m in chat], [("Now read span 3.", "queued", "cli")])
        event, = [e for e in items.events(project="p1") if e["kind"] == "restarted"]
        self.assertEqual(event["ref"], f"restart:p1:{row['restarted_at']}:1")
        self.assertEqual(event["text"], items.RESTARTED)

    def test_an_empty_text_queues_the_default_line(self) -> None:
        self.done_by_owner()
        self.restarted("")
        self.assertEqual([m["text"] for m in items.chat("p1")], [items.RESTARTED])

    def test_live_asks_are_withdrawn(self) -> None:
        self.done_by_owner()
        ask = self.pi_ask()
        self.restarted()
        end = next(d for d in rows.read_all()[1] if d["ask_id"] == ask["id"])
        self.assertEqual((end["end"], end["by"], end["reason"]), ("withdrawn", "runner", "The project restarted."))

    def test_two_restarts_write_two_events(self) -> None:
        fake = self.done_by_owner([Turn(ok=True, text="On it."), self.status_turn("done")])
        with earlier(20):
            self.restarted()
            self.tick(fake)
            self.tick(fake)
            items.end_ask(self.close_ask()["id"], "answer", runner.CLOSE_KEY, by="owner", via="page")
            self.tick(fake)
        self.assertEqual(self.project()["state"], "done")
        self.restarted("Once more.")
        refs = [e["ref"] for e in items.events(project="p1") if e["kind"] == "restarted"]
        self.assertEqual(len(set(refs)), 2)


    def test_two_restarts_in_one_second_write_two_events(self) -> None:
        self.started([self.status_turn("working")])
        with mock.patch.object(rows, "now", return_value="2026-12-08T10:00:00+08:00"):
            items.close_project("p1", "done", "word:1.1")
            self.restarted("a")
            items.close_project("p1", "done", "word:1.2")
            self.restarted("b")
        refs = [e["ref"] for e in items.events(project="p1") if e["kind"] == "restarted"]
        self.assertEqual(refs, ["restart:p1:2026-12-08T10:00:00+08:00:1", "restart:p1:2026-12-08T10:00:00+08:00:2"])


class AfterRestart(RestartCase):
    def test_a_done_from_a_turn_that_started_before_the_restart_raises_no_ask(self) -> None:
        def slow_turn(call: dict) -> Turn:
            # while this turn runs, the owner closes and restarts the project; then the old turn writes done
            items.close_project("p1", "done", "word:1.1")
            self.restarted()
            self.write_status("p1", state="done", step_boundary=False, next="finished")
            return Turn(ok=True, text="ok", tokens=10)
        fake = self.started([self.status_turn("working"), slow_turn])
        self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start", "continue"])
        self.assertEqual(self.project()["state"], "start")
        self.assertEqual([a for a in self.runner_asks(kind="close", live_only=True) if a["by"] == "runner"], [])

    def test_an_old_answer_to_a_pi_ask_is_not_delivered_after_the_restart(self) -> None:
        with earlier():
            fake = self.started([self.status_turn("waiting"), Turn(ok=True, text="On it.")])
            ask = self.pi_ask()
            self.assertEqual(items.end_ask(ask["id"], "answer", "Continue", by="owner", via="page")[0], 200)
            items.close_project("p1", "done", "word:1700.40")
        self.restarted()
        self.tick(fake)
        message, = [m for m in items.chat("p1") if m["from"] == "owner"]
        self.assertEqual(self.purposes(fake), ["start", f"chat:{message['id']}"])

    def test_the_first_turn_is_the_chat_turn(self) -> None:
        fake = self.done_by_owner([Turn(ok=True, text="On it.")])
        self.restarted()
        self.tick(fake)
        message, = [m for m in items.chat("p1") if m["from"] == "owner"]
        self.assertEqual(self.purposes(fake), ["start", f"chat:{message['id']}"])
        self.assertEqual(fake.calls[-1]["session_id"], self.project()["session_id"])
        self.assertIn("Now read span 3.", fake.calls[-1]["prompt"])
        self.assertEqual(self.project()["state"], "run")

    def test_an_old_owner_stop_answer_does_not_close_again(self) -> None:
        fake = self.started([self.status_turn("waiting"), Turn(ok=True, text="On it.")])
        with earlier():
            self.tick(fake)
            stopped, = self.runner_asks()
            items.end_ask(stopped["id"], "answer", "stop", "not worth it now", by="owner", via="page")
            self.tick(fake)
        self.assertEqual(self.project()["state"], "stopped")
        self.restarted()
        for _ in range(2):
            self.tick(fake)
        self.assertEqual(self.project()["state"], "run")
        self.assertEqual(len([e for e in items.events(project="p1") if e["kind"] == "stopped"]), 1)
        self.assertNotIn(f"answer:{stopped['id']}", self.purposes(fake))

    def test_an_old_close_project_answer_does_not_close_again(self) -> None:
        fake = self.done_by_owner([Turn(ok=True, text="On it.")])
        self.restarted()
        for _ in range(2):
            self.tick(fake)
        self.assertEqual(self.project()["state"], "run")
        self.assertEqual(len([e for e in items.events(project="p1") if e["kind"] == "done"]), 1)

    def test_an_old_status_done_raises_no_ask(self) -> None:
        fake = self.done_by_owner([Turn(ok=True, text="On it."), Turn(ok=True, text="Reading.")])
        self.restarted()
        for _ in range(3):
            self.tick(fake)
        self.assertEqual([a for a in self.runner_asks(kind="close", live_only=True) if a["by"] == "runner"], [])
        self.assertEqual(self.purposes(fake)[1:], [f"chat:{items.chat('p1')[0]['id']}", "remind"])

    def test_a_status_written_after_the_last_turn_but_before_the_restart_is_not_fresh(self) -> None:
        with earlier(60):
            fake = self.done_by_owner([Turn(ok=True, text="Reading.")])
        row = self.restarted()
        items.set_chat("p1", items.chat("p1")[0]["id"], "answered")
        before = rows.epoch(row["restarted_at"]) - 1
        os.utime(paths.status("p1"), (before, before))
        self.tick(fake)
        self.assertEqual([a for a in self.runner_asks(kind="close", live_only=True) if a["by"] == "runner"], [])
        self.assertEqual(self.purposes(fake), ["start", "remind"])

    def test_an_error_stopped_project_gets_its_repo_and_a_start_turn(self) -> None:
        status, ask = items.add_item_with_intake({"gate": "manual", "ref": "", "author_id": "U0001", "author": "Sam",
                                                  "text": "Is the north pier tide late? More words.", "link": ""})
        rows.end_ask(ask["id"], "answer", "accept", "", by="owner", via="page",
                     extra={"repo": str(self.tmp / "elsewhere")})
        fake = FakeDriver(self.cfg, [self.status_turn("working")])
        self.tick(fake)
        self.assertEqual((self.project()["state"], self.project()["repo"]), ("stopped", ""))
        row = self.restarted()
        self.assertEqual((row["state"], row["repo"], row["error"]), ("start", str(self.repo), ""))
        self.tick(fake)
        self.assertEqual([(c["kind"], c["purpose"]) for c in fake.calls], [("start", "start")])
        self.assertEqual(self.project()["state"], "run")

    def test_a_second_close_after_a_restart_writes_a_second_event_and_post(self) -> None:
        channel = FakeChannel({**GATE, "post": True}, self.cfg, items=[channel_item(1)])
        fake = FakeDriver(self.cfg, [self.status_turn("done"), Turn(ok=True, text="On it."), self.status_turn("done")])
        with earlier(30):
            self.tick(fake, [channel])
            intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"][0]
            rows.end_ask(intake["id"], "answer", "accept", "", by="owner", via="page")
            self.tick(fake, [channel])
            self.tick(fake, [channel])
            items.end_ask(self.close_ask()["id"], "answer", runner.CLOSE_KEY, by="owner", via="page")
            self.tick(fake, [channel])
        self.assertEqual(self.project()["state"], "done")
        self.restarted()
        for _ in range(3):
            self.tick(fake, [channel])
        items.end_ask(self.close_ask()["id"], "answer", runner.CLOSE_KEY, by="owner", via="page")
        self.tick(fake, [channel])
        self.assertEqual(self.project()["state"], "done")
        done = [e for e in items.events(project="p1") if e["kind"] == "done"]
        self.assertEqual(len(done), 2)
        self.assertEqual(len({e["ref"] for e in done}), 2)
        posts = [text for _thread, text in channel.sent if text.startswith("The project is done.")]
        self.assertEqual(len(posts), 2)
        self.assertEqual(len([t for _thread, t in channel.sent if t.startswith(items.RESTARTED)]), 1)

    def test_a_restart_from_the_thread_is_posted_in_that_thread(self) -> None:
        channel = FakeChannel({**GATE, "post": True}, self.cfg, items=[channel_item(1)])
        fake = FakeDriver(self.cfg, [self.status_turn("waiting"), Turn(ok=True, text="On it.")])
        self.tick(fake, [channel])
        intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"][0]
        rows.end_ask(intake["id"], "answer", "accept", "", by="owner", via="page")
        self.tick(fake, [channel])
        items.close_project("p1", "stopped", "close:test")
        status, row = items.restart("p1", "Read span 3.", "slack:tides", "1700.30")
        self.assertEqual(status, 200, row)
        event, = [e for e in items.events(project="p1") if e["kind"] == "restarted"]
        self.assertEqual(event["surface"], items.RUNNER)
        self.assertEqual([m["via"] for m in items.chat("p1")], ["slack:tides"])
        self.tick(fake, [channel])
        posts = [(thread, t) for thread, t in channel.sent if t.startswith(items.RESTARTED)]
        self.assertEqual([thread for thread, _t in posts], ["1700.01"])


if __name__ == "__main__":
    import unittest
    unittest.main()
