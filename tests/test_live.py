"""One live session per PI (design section 19): a fake stream process (tests/fake_claude.py) stands in for the CLI.

It scripts stdout lines like CLI 2.1.336 and records stdin in FAKE_CLAUDE_LOG. No network, no real claude.
"""
import fcntl
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from ev import cli, daemons, items, live, paths, rows, runner, spend
from ev import driver as driver_module
from ev.driver import FakeDriver, SessionOpts, Turn
from tests.test_runner import RunnerCase
from tests.test_talk import run_ev

FAKE = str(Path(__file__).resolve().parent / "fake_claude.py")


def wait_for(check, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return bool(check())


class LiveCase(RunnerCase):
    def setUp(self) -> None:
        super().setUp()
        self.log = self.tmp / "fake.jsonl"
        patch = mock.patch.dict(os.environ, {"FAKE_CLAUDE_LOG": str(self.log)})
        patch.start()
        self.addCleanup(patch.stop)
        self.driver = live.LiveDriver(self.cfg, claude=FAKE)
        self.addCleanup(self.driver.close_all, 5)
        self.opts = SessionOpts(live=True)
        self.sid = str(uuid.uuid4())

    def logged(self, what: str) -> list:
        if not self.log.exists():
            return []
        found = [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]
        return [entry[what] for entry in found if what in entry]

    def send(self, text: str, purpose: str = "continue", opts=None, start: bool = False) -> Turn:
        call = self.driver.start if start else self.driver.send
        return call("p1", self.sid, self.repo, text, purpose, opts or self.opts)

    def merged(self) -> list[dict]:
        return [t for t in driver_module.turns().values() if t.get("project") == "p1"]

    def in_thread(self, text: str, purpose: str = "continue") -> list:
        out: list = []
        thread = threading.Thread(target=lambda: out.append(self.send(text, purpose)), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        return out


class Process(LiveCase):
    def test_turns_share_one_process_and_each_is_one_row_with_its_cost(self) -> None:
        first = self.send("hello", "start", start=True)
        self.assertTrue(first.ok, first.error)
        self.assertEqual(first.text, "reply to: hello")
        pid = self.driver.session("p1").proc.pid
        second = self.send("again")
        self.assertTrue(second.ok, second.error)
        self.assertEqual(self.driver.session("p1").proc.pid, pid)
        turns = self.merged()
        self.assertEqual([(t["purpose"], t["ok"], t["cost_usd"]) for t in turns],
                         [("start", True, 0.01), ("continue", True, 0.01)])
        argv, = self.logged("argv")
        self.assertEqual(argv[:9], ["-p", "--input-format", "stream-json", "--output-format", "stream-json",
                                    "--verbose", "--replay-user-messages", "--session-id", self.sid])
        self.assertEqual([r["session_id"] for r in rows.read_rows(paths.agent_sessions())[0]], [self.sid])
        self.assertEqual(rows.read_json(paths.live_record("p1"), {})["pid"], pid)

    def test_a_second_turn_line_while_one_waits_is_refused(self) -> None:
        self.send("hello", start=True)
        self.in_thread("WORK10")
        self.assertTrue(wait_for(lambda: self.driver.session("p1").waiting()))
        turn = self.send("another")
        self.assertTrue(turn.refused)
        self.assertEqual(turn.error, "session busy")

    def test_a_cwd_outside_the_repos_is_refused(self) -> None:
        turn = self.driver.start("p1", self.sid, self.tmp, "hello", "start", self.opts)
        self.assertTrue(turn.refused)
        self.assertEqual(self.logged("argv"), [])

    def test_a_session_held_elsewhere_is_busy(self) -> None:
        paths.ensure()
        handle = open(paths.session_lock(self.sid), "a")
        self.addCleanup(handle.close)
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(self.send("hello", start=True).error, "session busy")

    def test_a_per_turn_option_set_is_not_live(self) -> None:
        with mock.patch.object(driver_module.ClaudeCliDriver, "_run", return_value=Turn(ok=True, text="x")) as run:
            self.driver.send("p1", self.sid, self.repo, "hi", "talk:start", SessionOpts())
        run.assert_called_once()
        self.assertIsNone(self.driver.session("p1"))


class Steer(LiveCase):
    def test_a_line_sent_mid_turn_is_delivered_at_the_next_tool_round_inside_the_same_turn(self) -> None:
        self.send("hello", start=True)
        out = self.in_thread("WORK8")
        self.assertTrue(wait_for(lambda: len(self.merged()) == 2))
        seen: list = []
        self.assertTrue(self.driver.steer("p1", ("chat:a",), "owner: are you there?", "chat:a",
                                          lambda: seen.append(("delivered", bool(out))),
                                          lambda turn, opened: seen.append(("finish", opened, turn.ok))))
        self.assertFalse(self.driver.steer("p1", ("chat:a",), "again", "chat:a"))
        self.assertTrue(wait_for(lambda: out and len(seen) == 2))
        self.assertEqual(seen, [("delivered", False), ("finish", False, True)])
        self.assertEqual(len(self.merged()), 2)
        self.assertEqual([entry["message"]["content"] for entry in self.logged("line")],
                         ["hello", "WORK8", "owner: are you there?"])

    def test_a_line_sent_while_idle_starts_its_own_turn(self) -> None:
        self.send("hello", start=True)
        seen: list = []
        self.driver.steer("p1", ("chat:b",), "owner: hi", "chat:b", None,
                          lambda turn, opened: seen.append((opened, turn.text)))
        self.assertTrue(wait_for(lambda: seen))
        self.assertEqual(seen, [(True, "reply to: owner: hi")])
        self.assertEqual([t["purpose"] for t in self.merged()], ["continue", "chat:b"])

    def test_no_live_session_no_steer(self) -> None:
        self.assertFalse(self.driver.steer("p1", ("chat:c",), "hi", "chat:c"))


class Wake(LiveCase):
    def test_a_turn_the_cli_starts_by_itself_is_a_wake_turn_with_its_cost(self) -> None:
        self.send("hello WAKE", start=True)
        self.assertTrue(wait_for(lambda: len(self.merged()) == 2 and "ended" in self.merged()[-1]))
        wake = self.merged()[-1]
        self.assertEqual((wake["purpose"], wake["ok"], wake["cost_usd"]), ("wake", True, 0.01))


class Ends(LiveCase):
    def test_a_dead_process_fails_the_turn_and_the_next_send_resumes(self) -> None:
        self.send("hello", start=True)
        turn = self.send("DIE")
        self.assertFalse(turn.ok)
        self.assertIn("process ended (exit 3)", turn.error)
        self.assertTrue(wait_for(lambda: not self.driver.alive("p1")))
        self.assertTrue(wait_for(lambda: not paths.live_record("p1").exists()))
        self.assertTrue(self.send("back").ok)
        argvs = self.logged("argv")
        self.assertEqual(len(argvs), 2)
        self.assertEqual(argvs[1][7:9], ["--resume", self.sid])

    def test_the_turn_limit_closes_stdin_then_kills(self) -> None:
        self.driver.cfg = {**self.cfg, "turn_limit_seconds": 0.5}
        with mock.patch.object(live, "CLOSE_WAIT_SECONDS", 0.5):
            turn = self.send("HANG", start=True)
        self.assertFalse(turn.ok)
        self.assertEqual(turn.error, "turn limit")
        self.assertTrue(wait_for(lambda: not self.driver.alive("p1")))
        self.assertEqual(self.merged()[-1]["error"], "turn limit")

    def test_close_ends_the_process_cleanly_and_frees_the_session(self) -> None:
        self.send("hello WAKE", start=True)
        session = self.driver.session("p1")
        self.driver.close_all(5)
        self.assertEqual(session.proc.returncode, 0)
        self.assertEqual([t["purpose"] for t in self.merged()], ["continue", "wake"])
        self.assertFalse(paths.live_record("p1").exists())
        handle = open(paths.session_lock(self.sid), "a")
        self.addCleanup(handle.close)
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_an_option_change_closes_and_resumes(self) -> None:
        self.send("hello", start=True)
        self.assertTrue(self.send("again", opts=SessionOpts(live=True, model="other")).ok)
        argvs = self.logged("argv")
        self.assertEqual(len(argvs), 2)
        self.assertIn("--resume", argvs[1])
        self.assertIn("other", argvs[1])

    def test_a_spent_budget_closes_the_session_after_the_turn(self) -> None:
        self.driver.after_turn = lambda project, turn: True
        self.send("hello", start=True)
        self.assertTrue(wait_for(lambda: not self.driver.alive("p1")))

    def test_a_compact_line_reports_the_compact(self) -> None:
        self.send("hello", start=True)
        turn = self.send("/compact Keep the path.", "care:compact")
        self.assertTrue(turn.ok and turn.compacted, turn)


class Runner(LiveCase):
    """The runner with a live driver and a real pool."""

    def setUp(self) -> None:
        super().setUp()
        self.driver.delivered_hook = runner.chat_delivered
        self.driver.after_turn = runner.after_live_turn
        self.pool = ThreadPoolExecutor(4)
        self.addCleanup(self.pool.shutdown, True)

    def running(self) -> dict:
        self.accept_item()
        self.tick(self.driver)
        self.assertTrue(wait_for(lambda: self.project()["state"] == "run"))
        self.assertTrue(wait_for(lambda: not driver_module.live_turns() and not runner._turns_in_flight))
        return self.project()

    def chat_state(self, chat_id: str) -> str:
        return next(m["state"] for m in items.chat("p1") if m["id"] == chat_id)

    def test_owner_chat_to_a_busy_pi_is_delivered_mid_turn_then_answered_by_pi_reply(self) -> None:
        row = self.running()
        out: list = []
        threading.Thread(target=lambda: out.append(self.driver.send(
            "p1", row["session_id"], self.repo, "WORK15", "continue", driver_module.pi_opts(self.cfg, row))),
            daemon=True).start()
        self.assertTrue(wait_for(lambda: driver_module.live_turns()))
        message = items.add_chat("p1", "owner", "How far are you?")
        self.tick(self.driver)
        self.assertTrue(wait_for(lambda: self.chat_state(message["id"]) == "delivered"))
        self.assertFalse(out)
        call = {"opts": driver_module.pi_opts(self.cfg, row)}
        code, _out, err = run_ev(call, "pi", "reply", "--chat", message["id"], "--text", "Half way.")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.chat_state(message["id"]), "answered")
        self.assertTrue(wait_for(lambda: out))
        self.assertEqual([m["text"] for m in items.chat("p1") if m["from"] == "pi"], ["Half way."])

    def test_owner_chat_to_an_idle_pi_starts_a_turn_and_its_text_answers(self) -> None:
        self.running()
        message = items.add_chat("p1", "owner", "Status?")
        self.tick(self.driver)
        self.assertTrue(wait_for(lambda: self.chat_state(message["id"]) == "answered"))
        purposes = [t["purpose"] for t in driver_module.turns().values()]
        self.assertIn(f"chat:{message['id']}", purposes)
        self.assertEqual([m["text"] for m in items.chat("p1") if m["from"] == "pi"],
                         ["reply to: The owner or a collaborator wrote to you"])

    def test_a_0_4_0_project_resumes_its_session_in_a_live_process(self) -> None:
        self.accept_item()
        fake = FakeDriver(self.cfg, [self.status_turn("working")])
        runner.tick(self.cfg, fake, [], runner_inline())
        row = self.project()
        self.assertEqual(fake.calls[0]["kind"], "start")
        self.tick(self.driver)
        self.assertTrue(wait_for(lambda: self.logged("argv")))
        argv = self.logged("argv")[0]
        self.assertEqual(argv[7:9], ["--resume", row["session_id"]])

    def test_a_steer_the_front_desk_forwarded_is_a_line_on_the_pis_stdin(self) -> None:
        self.running()
        items.add_desk("p1", items.MANUAL, "1800.1", "U0001", "Sam", True, "Read the north gauge first.")
        self.assertEqual(items.desk_forward("p1", "1800.1")[0], 200)
        self.tick(self.driver)
        self.assertTrue(wait_for(lambda: any("Read the north gauge first." in entry["message"]["content"]
                                             for entry in self.logged("line"))))

    def test_a_stopped_project_closes_its_live_process(self) -> None:
        self.running()
        self.assertTrue(self.driver.alive("p1"))
        items.set_project("p1", state="stopped")
        self.tick(self.driver)
        self.assertTrue(wait_for(lambda: not self.driver.alive("p1")))


def runner_inline():
    from tests.test_runner import InlinePool
    return InlinePool()


class Rules(RunnerCase):
    def grant(self, usd: float, kind: str = "grant") -> None:
        rows.append(paths.spend(), {"project": "p1", "type": kind, "usd": usd, "source": "x", "by": "owner",
                                    "at": rows.now()})

    def test_after_a_live_turn_a_spent_budget_says_close(self) -> None:
        self.grant(1)
        self.assertFalse(runner.after_live_turn("p1", Turn(ok=True)))
        self.grant(1, "spend")
        self.assertTrue(runner.after_live_turn("p1", Turn(ok=True)))

    def test_status_done_after_a_turn_raises_one_close_ask_and_closes_nothing(self) -> None:
        self.started([self.status_turn("working")])
        since = time.time() - 5
        self.write_status("p1", state="done", step_boundary=False, next="all spans read")
        self.assertTrue(runner.ask_close_if_done("p1", since))
        self.assertTrue(runner.ask_close_if_done("p1", since))
        found = [a for a in self.runner_asks(kind="close", live_only=True) if a["by"] == "runner"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["why_now"], "all spans read")
        self.assertEqual(self.project()["state"], "run")

    def test_an_old_status_done_raises_no_close_ask_after_a_turn(self) -> None:
        self.started([self.status_turn("working")])
        self.write_status("p1", state="done", step_boundary=False, next="x")
        old = time.time() - 100
        os.utime(paths.status("p1"), (old, old))
        self.assertFalse(runner.ask_close_if_done("p1", time.time() - 5))
        self.assertEqual(self.runner_asks(kind="close"), [])

    def test_a_spent_budget_stops_continue_with_one_ask_until_the_owner_says_continue(self) -> None:
        # Each turn writes its status: one from the turn before is stale once the clock's second has moved on.
        fake = self.started([self.status_turn("working"), self.status_turn("working")])
        self.grant(5, "spend")
        self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start"])
        ask, = self.runner_asks(live_only=True)
        self.assertTrue(ask["why_now"].startswith(runner.BUDGET_SPENT))
        status, end = items.end_ask(ask["id"], "answer", "continue", "I accept the extra spend.", by="owner", via="page")
        self.assertEqual(status, 200, end)
        self.tick(fake)
        self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start", f"answer:{ask['id']}", "continue"])

    def test_background_waits_while_the_process_lives_and_continues_after_it_died(self) -> None:
        fake = self.started([lambda call: (self.write_status(state="background", step_boundary=False, next="x"),
                                           Turn(ok=True, text="ok"))[1]])
        fake.alive = lambda project: True
        self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start"])
        fake.alive = lambda project: False
        self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start", "continue"])
        self.assertIn("background subagents ran", fake.calls[-1]["prompt"])

    def test_recover_kills_a_live_process_a_dead_runner_left(self) -> None:
        paths.ensure()
        rows.write_json(paths.live_record("p1"), {"pid": 4242, "session_id": "s"})
        with mock.patch.object(driver_module, "is_turn_process", return_value=True), \
                mock.patch.object(driver_module, "kill_group") as kill:
            runner.recover()
        kill.assert_called_once_with(4242)
        self.assertFalse(paths.live_record("p1").exists())


class PiReply(RunnerCase):
    def setUp(self) -> None:
        super().setUp()
        self.started([self.status_turn("working")])
        self.row = self.project()

    def reply(self, *argv: str) -> tuple[int, str, str]:
        call = {"opts": mock.Mock(env={"EV_PROJECT": "p1", "EV_TOKEN": self.row["token"]})}
        return run_ev(call, "pi", "reply", *argv)

    def test_a_reply_answers_the_message_once(self) -> None:
        message = items.add_chat("p1", "owner", "How far?")
        self.assertEqual(self.reply("--chat", message["id"], "--text", "Half.")[0], 0)
        code, _out, err = self.reply("--chat", message["id"], "--text", "Again.")
        self.assertEqual(code, 1)
        self.assertIn("already answered", err)

    def test_an_unknown_id_or_the_agents_own_row_is_refused(self) -> None:
        own = items.add_chat("p1", "pi", "Note: x")
        for chat_id in ("nope", own["id"]):
            code, _out, err = self.reply("--chat", chat_id, "--text", "x")
            self.assertEqual(code, 1)
            self.assertIn("is not a message of the owner", err)

    def test_no_token_no_reply(self) -> None:
        message = items.add_chat("p1", "owner", "How far?")
        call = {"opts": mock.Mock(env={"EV_PROJECT": "p1", "EV_TOKEN": "wrong"})}
        self.assertEqual(run_ev(call, "pi", "reply", "--chat", message["id"], "--text", "x")[0], 1)
        self.assertEqual(next(m for m in items.chat("p1") if m["id"] == message["id"])["state"], "queued")

    def test_an_empty_text_is_refused(self) -> None:
        message = items.add_chat("p1", "owner", "How far?")
        self.assertEqual(self.reply("--chat", message["id"], "--text", "  ")[0], 1)


class StopCommand(RunnerCase):
    def test_stop_kills_a_live_process_left_behind(self) -> None:
        paths.ensure()
        rows.write_json(paths.live_record("p2"), {"pid": 4343, "session_id": "s"})
        with mock.patch.object(driver_module, "is_turn_process", return_value=True), \
                mock.patch.object(driver_module, "kill_group") as kill:
            self.assertEqual(cli.main(["stop"]), 0)
        kill.assert_called_once_with(4343)
        self.assertFalse(paths.live_record("p2").exists())

    def test_stop_gives_the_runner_time_to_close_its_sessions(self) -> None:
        paths.ensure()
        paths.pid_file("run").write_text("4545\n")
        alive = iter([True, True, False, False])
        with mock.patch.object(daemons, "is_ours", side_effect=lambda pid: next(alive, False)), \
                mock.patch("os.kill") as kill, mock.patch.object(driver_module, "kill_group") as group:
            self.assertEqual(cli.main(["stop"]), 0)
        kill.assert_called_once()
        self.assertEqual(kill.call_args.args[0], 4545)
        group.assert_not_called()
