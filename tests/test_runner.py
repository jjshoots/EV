"""Tests of ev/runner.py: the tick, recover and the loop (FakeDriver and FakeChannel only)."""
import fcntl
import io
import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from unittest import mock

import ev
from ev import asks, care, config, driver as driver_module, items, paths, rows, runner, spend
from ev.channels import FakeChannel, Item, Reply
from ev.driver import FakeDriver, Turn
from tests.fakes import EvCase, good_ask

OWNER = "U0001"
GATE = {"kind": "slack", "channel": "tides", "owner_user_id": OWNER, "mention": "", "post": False}
HANDOFF = "Goal: tide tables.\nState: two gauges read.\nNext action: read the south pier.\n"


class InlinePool:
    """A pool that runs each job at once, in the caller's thread."""

    def submit(self, fn, *args):
        fn(*args)


def an_item(n: int = 1) -> dict:
    return {"gate": "manual", "ref": "", "author_id": OWNER, "author": "Sam",
            "text": f"Is the north pier tide late, case {n}? More words follow.", "link": ""}


def channel_item(n: int = 1) -> Item:
    return Item(gate="slack:tides", ref=f"1700.0{n}", author_id="U0002", author="Kim",
                text=f"Are the bridge loads within the limit, span {n}? Please look.",
                link="https://example.org/thread/1", at="")


class RunnerCase(EvCase):
    def setUp(self) -> None:
        super().setUp()
        cfg = config.load()
        cfg["repos"] = [str(self.repo)]
        cfg["tick_seconds"] = 0.01
        cfg["compact_at_tokens"] = 1000
        cfg["slack_replies_seconds"] = 0
        # These tests cover the owner's thread replies on the PI path; tests/test_desk.py turns the front desk on.
        cfg["front_desk"] = False
        self.assertEqual(config.save(cfg), [])
        self.cfg = config.load()
        self.pool = InlinePool()

    def tick(self, fake: FakeDriver, channels=(), pool=None) -> None:
        runner.tick(self.cfg, fake, list(channels), pool or self.pool)

    def accept_item(self, n: int = 1) -> str:
        """An item, its intake ask answered accept on the page. Returns the intake ask id."""
        status, ask = items.add_item_with_intake(an_item(n))
        self.assertEqual(status, 200, ask)
        status, end = rows.end_ask(ask["id"], "answer", "accept", "", by="owner", via="page")
        self.assertEqual(status, 200, end)
        return ask["id"]

    def project(self, n: int = 1) -> dict:
        return items.projects()[f"p{n}"]

    def write_status(self, project: str = "p1", **data) -> None:
        path = paths.status(project)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def status_turn(self, state: str, project: str = "p1", **extra):
        """A FakeDriver script entry: the PI writes status.json during the turn."""
        def turn(call: dict) -> Turn:
            self.write_status(project, state=state, step_boundary=False, next="read the gauge")
            return Turn(ok=True, text=extra.get("text", "ok"), tokens=extra.get("tokens", 10))
        return turn

    def started(self, script=(), n: int = 1) -> FakeDriver:
        """Project p<n> accepted and started (one tick). The start turn runs the first script entry."""
        self.accept_item(n)
        fake = FakeDriver(self.cfg, list(script))
        self.tick(fake)
        self.assertEqual([c["kind"] for c in fake.calls], ["start"])
        self.assertEqual(self.project(n)["state"], "run")
        return fake

    def purposes(self, fake: FakeDriver) -> list[str]:
        return [c["purpose"] for c in fake.calls]

    def runner_asks(self, project: str = "p1", kind: str = "stopped", live_only: bool = False) -> list[dict]:
        found, decisions, _ = rows.read_all()
        pool = rows.live_asks(found, decisions) if live_only else found
        return [a for a in pool if a["project"] == project and a["kind"] == kind]

    def pi_ask(self, project: str = "p1") -> dict:
        status, row = items.raise_ask(good_ask(project=project), items.AGENT)
        self.assertEqual(status, 200, row)
        return row


class Intake(RunnerCase):
    def test_nothing_starts_until_accept(self) -> None:
        status, ask = items.add_item_with_intake(an_item())
        self.assertEqual(status, 200, ask)
        fake = FakeDriver(self.cfg)
        for _ in range(3):
            self.tick(fake)
        self.assertEqual(fake.calls, [])
        self.assertEqual(items.projects(), {})
        rows.end_ask(ask["id"], "answer", "accept", "", by="owner", via="page")
        self.tick(fake)
        self.assertEqual([c["kind"] for c in fake.calls], ["start"])
        self.assertEqual(fake.calls[0]["session_id"], self.project()["session_id"])
        self.assertEqual(self.project()["state"], "run")

    def test_first_prompt_holds_question_request_and_budget(self) -> None:
        fake = self.started()
        prompt = fake.calls[0]["prompt"]
        self.assertIn("```json", prompt)
        self.assertIn("north pier tide late, case 1", prompt)
        self.assertIn("Budget: $5", prompt)
        self.assertIn("contract", prompt)

    def test_start_once_across_a_restart(self) -> None:
        self.accept_item()
        first = FakeDriver(self.cfg, [self.status_turn("working")])
        self.tick(first)
        items.set_project("p1", state="start")
        second = FakeDriver(self.cfg)
        self.tick(second)
        self.tick(second)
        kinds = [c["kind"] for c in first.calls + second.calls]
        self.assertEqual(kinds.count("start"), 1)
        self.assertNotIn("start", self.purposes(second))
        self.assertEqual(self.project()["state"], "run")


class Answers(RunnerCase):
    def test_answer_delivered_once(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        ask = self.pi_ask()
        rows.end_ask(ask["id"], "answer", "Continue", "one more week", by="owner", via="page")
        for _ in range(3):
            self.tick(fake)
        sent = [c for c in fake.calls if c["purpose"] == f"answer:{ask['id']}"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["kind"], "send")
        self.assertIn("Continue", sent[0]["prompt"])
        self.assertIn("one more week", sent[0]["prompt"])

    def test_resent_after_a_failed_turn(self) -> None:
        fake = self.started([self.status_turn("waiting"), Turn(ok=False, error="boom")])
        ask = self.pi_ask()
        rows.end_ask(ask["id"], "answer", "Close", "", by="owner", via="page")
        self.tick(fake)
        self.tick(fake)
        self.assertEqual(self.purposes(fake).count(f"answer:{ask['id']}"), 2)

    def test_two_failures_raise_one_stopped_ask_and_no_third_send(self) -> None:
        fake = self.started([self.status_turn("waiting"), Turn(ok=False, error="a"), Turn(ok=False, error="b")])
        ask = self.pi_ask()
        rows.end_ask(ask["id"], "answer", "Close", "", by="owner", via="page")
        for _ in range(5):
            self.tick(fake)
        self.assertEqual(self.purposes(fake).count(f"answer:{ask['id']}"), 2)
        self.assertEqual(len(self.runner_asks()), 1)

    def test_withdrawn_ask_is_told(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        ask = self.pi_ask()
        rows.end_ask(ask["id"], "withdrawn", reason="The owner chose another route.", by="owner", via="page")
        self.tick(fake)
        call = fake.calls[-1]
        self.assertEqual(call["purpose"], f"answer:{ask['id']}")
        self.assertIn("withdrawn", call["prompt"])
        self.assertIn("another route", call["prompt"])

    def test_stop_answer_stops_the_project(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        self.tick(fake)
        stopped = self.runner_asks()
        self.assertEqual(len(stopped), 1)
        rows.end_ask(stopped[0]["id"], "answer", "stop", "not worth it now", by="owner", via="page")
        self.tick(fake)
        self.tick(fake)
        self.assertEqual(self.project()["state"], "stopped")
        self.assertEqual(len(fake.calls), 1)


class Chat(RunnerCase):
    def test_queued_delivered_answered(self) -> None:
        fake = self.started([self.status_turn("waiting"), Turn(ok=True, text="The gauge is fine.")])
        self.pi_ask()
        msg = items.add_chat("p1", "owner", "How is the north gauge?")
        self.tick(fake)
        call = fake.calls[-1]
        self.assertEqual(call["purpose"], f"chat:{msg['id']}")
        self.assertIn("How is the north gauge?", call["prompt"])
        chat = items.chat("p1")
        self.assertEqual(chat[0]["state"], "answered")
        self.assertEqual(chat[1]["from"], "pi")
        self.assertEqual(chat[1]["reply_to"], msg["id"])
        self.assertEqual(chat[1]["text"], "The gauge is fine.")
        self.tick(fake)
        self.assertEqual(sum(p.startswith("chat:") for p in self.purposes(fake)), 1)

    def test_message_added_mid_turn_waits_for_the_next(self) -> None:
        def mid(call: dict) -> Turn:
            items.add_chat("p1", "owner", "Also the south pier.")
            return Turn(ok=True, text="Noted.")
        fake = self.started([self.status_turn("waiting"), mid, Turn(ok=True, text="South pier next.")])
        self.pi_ask()
        first = items.add_chat("p1", "owner", "How is the north gauge?")
        self.tick(fake)
        late = [m for m in items.chat("p1") if m["text"] == "Also the south pier."][0]
        self.assertEqual(late["state"], "queued")
        self.assertEqual(items.chat("p1")[0]["state"], "answered")
        self.tick(fake)
        self.assertEqual(fake.calls[-1]["purpose"], f"chat:{late['id']}")
        self.assertNotIn(first["id"], fake.calls[-1]["purpose"])
        self.assertEqual([m["state"] for m in items.chat("p1") if m["from"] == "owner"], ["answered", "answered"])


class Concurrency(RunnerCase):
    def blocking(self, gate: threading.Event, started: list):
        def turn(call: dict) -> Turn:
            started.append(call["project"])
            gate.wait(5)
            return Turn(ok=True, text="ok")
        return turn

    def test_tick_does_not_block_on_a_running_turn(self) -> None:
        self.accept_item()
        gate, started = threading.Event(), []
        fake = FakeDriver(self.cfg, [self.blocking(gate, started)])
        pool = ThreadPoolExecutor(4)
        self.addCleanup(pool.shutdown, True)
        self.addCleanup(gate.set)
        begin = time.monotonic()
        self.tick(fake, pool=pool)
        self.assertLess(time.monotonic() - begin, 1.0)
        for _ in range(50):
            if started:
                break
            time.sleep(0.02)
        with mock.patch.object(fake, "send", wraps=fake.send) as send, \
                mock.patch.object(fake, "start", wraps=fake.start) as start:
            self.tick(fake, pool=pool)
            pool.submit(lambda: None).result(5)
        send.assert_not_called()
        start.assert_not_called()
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(self.project()["state"], "start")
        gate.set()

    def test_max_agents_cap(self) -> None:
        for n in (1, 2, 3):
            self.accept_item(n)
        self.cfg["max_agents"] = 2
        gate, started = threading.Event(), []
        fake = FakeDriver(self.cfg, [self.blocking(gate, started) for _ in range(3)])
        pool = ThreadPoolExecutor(4)
        self.addCleanup(pool.shutdown, True)
        self.addCleanup(gate.set)
        self.tick(fake, pool=pool)
        for _ in range(100):
            if len(started) >= 2:
                break
            time.sleep(0.02)
        time.sleep(0.1)
        self.tick(fake, pool=pool)
        time.sleep(0.1)
        self.assertEqual(sorted(started), ["p1", "p2"])
        self.assertEqual(len(driver_module.live_turns()), 2)
        gate.set()

    def test_state_lock_is_free_while_a_turn_runs(self) -> None:
        self.accept_item()
        result = {}

        def turn(call: dict) -> Turn:
            other = threading.Thread(target=rows.append, args=(self.home / "probe.jsonl", {"x": 1}))
            other.start()
            self.addCleanup(other.join, 10)
            other.join(3)
            result["blocked"] = other.is_alive()
            return Turn(ok=True)

        fake = FakeDriver(self.cfg, [turn])
        self.tick(fake)
        self.assertEqual(result, {"blocked": False})
        self.assertEqual(len(self.lines(self.home / "probe.jsonl")), 1)

    def test_exception_in_one_project_job_serves_the_next(self) -> None:
        class Boom(FakeDriver):
            def start(self, project, *args, **kwargs):
                if project == "p1":
                    raise RuntimeError("boom")
                return super().start(project, *args, **kwargs)

        self.accept_item(1)
        self.accept_item(2)
        fake = Boom(self.cfg)
        with self.assertLogs("ev.runner", "ERROR") as logs:
            self.tick(fake)
        self.assertEqual([c["project"] for c in fake.calls], ["p2"])
        self.assertTrue(any("boom" in line for line in logs.output))


class Status(RunnerCase):
    def test_missing_status_one_more_turn_then_one_stopped_ask(self) -> None:
        fake = self.started()
        for _ in range(5):
            self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start", "remind"])
        self.assertEqual(len(self.runner_asks()), 1)

    def test_stale_status_one_more_turn_then_one_stopped_ask(self) -> None:
        fake = self.started([self.status_turn("working")])
        old = time.time() - 100
        os.utime(paths.status("p1"), (old, old))
        for _ in range(5):
            self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start", "remind"])
        self.assertEqual(len(self.runner_asks()), 1)

    def test_waiting_with_no_live_ask_one_stopped_ask(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        for _ in range(4):
            self.tick(fake)
        self.assertEqual(len(self.runner_asks()), 1)
        self.assertEqual(self.purposes(fake), ["start"])

    def test_waiting_with_a_live_ask_does_nothing(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        self.pi_ask()
        for _ in range(3):
            self.tick(fake)
        self.assertEqual(self.runner_asks(), [])
        self.assertEqual(self.purposes(fake), ["start"])

    def test_working_sends_continue(self) -> None:
        fake = self.started([self.status_turn("working"), self.status_turn("working")])
        self.tick(fake)
        self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start", "continue", "continue"])

    def test_done_raises_one_close_ask_and_no_more_turns(self) -> None:
        fake = self.started([self.status_turn("done")])
        for _ in range(3):
            self.tick(fake)
        self.assertEqual(self.project()["state"], "run")
        self.assertEqual(len(self.runner_asks(kind="close", live_only=True)), 1)
        self.assertEqual(self.purposes(fake), ["start"])

    def test_live_stopped_ask_pauses_continue(self) -> None:
        fake = self.started([self.status_turn("working")])
        asks.add_once(asks.runner_ask("p1", "stopped", "Look at it?", "A test reason."))
        for _ in range(3):
            self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start"])

    def test_stopped_with_an_error_raises_one_ask(self) -> None:
        status, ask = items.add_item_with_intake(an_item())
        rows.end_ask(ask["id"], "answer", "accept", "", by="owner", via="page",
                     extra={"repo": str(self.tmp / "elsewhere")})
        fake = FakeDriver(self.cfg)
        for _ in range(3):
            self.tick(fake)
        self.assertEqual(self.project()["state"], "stopped")
        found = self.runner_asks()
        self.assertEqual(len(found), 1)
        self.assertIn("not in config repos", found[0]["why_now"])
        rows.end_ask(found[0]["id"], "answer", "stop", "no repo for it", by="owner", via="page")
        self.tick(fake)
        self.assertEqual(len(self.runner_asks()), 1)
        self.assertEqual(fake.calls, [])


class CloseAsk(RunnerCase):
    """Design 3.1: the agent asks; only the owner's answer closes (C1-C5)."""

    def close_ask(self) -> dict:
        found = [a for a in self.runner_asks(kind="close", live_only=True) if a["by"] == "runner"]
        self.assertEqual(len(found), 1)
        return found[0]

    def done_project(self, script=()) -> FakeDriver:
        """p1 started; its first turn wrote status done; one runner close ask is live."""
        fake = self.started([self.status_turn("done"), *script])
        self.tick(fake)
        return fake

    def test_status_done_raises_one_close_ask_and_closes_nothing(self) -> None:
        self.done_project()
        ask = self.close_ask()
        self.assertEqual(ask["level"], "planned")
        self.assertEqual([c["key"] for c in ask["choices"]], [runner.CLOSE_KEY, "continue"])
        self.assertEqual(ask["ask"], "Project p1: the agent says the work is finished. Close it?")
        self.assertEqual(ask["why_now"], "read the gauge")
        self.assertEqual(self.project()["state"], "run")
        self.assertEqual([e["kind"] for e in items.events(project="p1") if e["kind"] in runner.CLOSE_KINDS], [])

    def test_a_second_tick_raises_no_second_ask(self) -> None:
        fake = self.done_project()
        for _ in range(3):
            self.tick(fake)
        self.assertEqual(len(self.runner_asks(kind="close")), 1)
        self.assertEqual(self.purposes(fake), ["start"])

    def test_a_pi_close_ask_does_not_stand_in_for_the_runner_close_ask(self) -> None:
        fake = self.started([self.status_turn("done")])
        self.pi_ask()
        self.tick(fake)
        self.assertEqual(len(self.close_ask()["choices"]), 2)

    def test_the_owners_close_project_answer_closes(self) -> None:
        fake = self.done_project()
        ask = self.close_ask()
        status, end = items.end_ask(ask["id"], "answer", runner.CLOSE_KEY, by="owner", via="page")
        self.assertEqual(status, 200, end)
        self.tick(fake)
        self.assertEqual(self.project()["state"], "done")
        done = [e for e in items.events(project="p1") if e["kind"] == "done"]
        self.assertEqual([e["ref"] for e in done], [f"close:{ask['id']}"])
        self.assertEqual(self.purposes(fake), ["start"])

    def test_the_close_ask_and_the_done_event_give_the_answer_so_far_and_the_last_file(self) -> None:
        # p16: "the agent says the work is finished. Close it?" told no result.
        fake = self.started([self.status_turn("done")])
        items.add_finding("p1", "Span 2 is over the limit.\nSpan 1 is not.", "moderate", "notes.md", "pi")
        items.add_finding("p1", "All three spans are within the limit at the new load. Span 2 has 4% left.",
                          "strong", "notes.md", "pi")
        items.add_event("", "p1", "file", f"{items.FILE_SENT}old.csv.", items.AGENT, "file:a")
        items.add_event("", "p1", "file", f"{items.FILE_SENT}spans_report.md.", items.AGENT, "file:b")
        self.tick(fake)
        ask = self.close_ask()
        self.assertEqual(ask["ask"], "Project p1: the agent says the work is finished. Answer so far: All three spans "
                                     "are within the limit at the new load. Last file sent: spans_report.md. Close it?")
        self.assertEqual((ask["answer_so_far"], ask["sure"], ask["question"]),
                         ("All three spans are within the limit at the new load.", "strong", runner.CLOSE_QUESTION))
        self.assertEqual(items.end_ask(ask["id"], "answer", runner.CLOSE_KEY, by="owner", via="page")[0], 200)
        self.tick(fake)
        done, = [e for e in items.events(project="p1") if e["kind"] == "done"]
        self.assertEqual(done["text"], "The project is done. Answer so far: All three spans are within the limit at "
                                       "the new load. Last file sent: spans_report.md.")

    def test_a_close_ask_with_an_unknown_sure_says_weak(self) -> None:
        fake = self.started([self.status_turn("done")])
        with mock.patch.object(items, "latest_claim", return_value=("Span 2 is over the limit.", "certain")):
            self.tick(fake)
        ask = self.close_ask()
        self.assertEqual((ask["answer_so_far"], ask["sure"]), ("Span 2 is over the limit.", "weak"))

    def test_a_finding_that_is_only_a_table_posts_a_default_claim(self) -> None:
        table = "| a | b |\n|---|---|\n| 1 | 2 |"
        self.assertEqual(runner._finding_post({"text": table, "sure": "weak"}),
                         ("- A table:", f"{table}\n\n_(sure: weak)_"))

    def test_an_indented_table_and_short_dashes_stay_out_of_the_claim(self) -> None:
        self.started([])
        for table in ("  | span | sag |\n  |---|---|\n  | 2 | 41 |", "| span | sag |\n|--|:-:|\n| 2 | 41 |"):
            with self.subTest(table=table):
                items.add_finding("p1", f"Span 2 is over the limit\n\n{table}", "weak", "notes.md", "pi")
                self.assertEqual(items.latest_claim("p1"), ("Span 2 is over the limit", "weak"))

    def test_a_bar_at_a_line_start_is_not_a_table(self) -> None:
        self.started([])
        text = "|r| between load and sag is 0.8 on all spans."
        items.add_finding("p1", text, "weak", "notes.md", "pi")
        self.assertEqual(items.latest_claim("p1"), (text, "weak"))
        self.assertEqual(runner._finding_post(items.findings()[-1]), (f"- {text} _(sure: weak)_", ""))
        table = "|r| is 0.8.\n\n| a | b |\n|---|---|\n| 1 | 2 |"
        self.assertEqual(items.split_table(table), ("|r| is 0.8.\n\n", "| a | b |\n|---|---|\n| 1 | 2 |"))

    def test_the_answer_so_far_is_cut_at_a_word_and_keeps_the_file(self) -> None:
        self.started([])
        self.assertEqual(items.so_far("p1", 200), "")
        items.add_finding("p1", "word " * 100, "weak", "notes.md", "pi")
        items.add_event("", "p1", "file", f"{items.FILE_SENT}a.md.", items.AGENT, "file:a")
        found = items.so_far("p1", 100)
        self.assertLessEqual(len(found), 100)
        self.assertTrue(found.startswith(" Answer so far: word word"), found)
        self.assertTrue(found.endswith("word… Last file sent: a.md."), found)
        self.assertEqual(items.so_far("p1", 30), " Last file sent: a.md.")
        items.add_finding("p1", "| a | b |\n|---|---|\n| 1 | 2 |", "weak", "notes.md", "pi")
        self.assertEqual(items.so_far("p1", 200), " Last file sent: a.md.")

    def test_an_agent_recorded_close_project_does_not_close(self) -> None:
        fake = self.done_project()
        ask = self.close_ask()
        status, end = rows.end_ask(ask["id"], "answer", runner.CLOSE_KEY, by="agent", via="slack:tides",
                                   reply_ref="1700.5")
        self.assertEqual(status, 200, end)
        for _ in range(2):
            self.tick(fake)
        self.assertEqual(self.project()["state"], "run")
        self.assertNotIn(f"answer:{ask['id']}", self.purposes(fake))

    def test_a_stop_answer_by_another_person_does_not_close(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        self.tick(fake)
        stopped, = self.runner_asks()
        status, end = rows.end_ask(stopped["id"], "answer", "stop", "Kim says stop.", by="person", via="slack:tides",
                                   author_id="U0009", author="Kim")
        self.assertEqual(status, 200, end)
        self.tick(fake)
        self.assertEqual(self.project()["state"], "run")
        self.assertNotIn(f"answer:{stopped['id']}", self.purposes(fake))

    def test_continue_is_delivered_to_the_pi(self) -> None:
        fake = self.done_project([self.status_turn("working")])
        ask = self.close_ask()
        items.end_ask(ask["id"], "answer", "continue", "Also read the south pier.", by="owner", via="page")
        self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start", f"answer:{ask['id']}"])
        self.assertIn("south pier", fake.calls[-1]["prompt"])
        self.assertEqual(self.project()["state"], "run")
        self.tick(fake)
        self.assertEqual(self.purposes(fake)[-1], "continue")

    def test_no_continue_or_remind_while_the_close_ask_is_live_but_chat_is_delivered(self) -> None:
        fake = self.done_project([Turn(ok=True, text="Noted.")])
        old = time.time() - 30
        os.utime(paths.status("p1"), (old, old))  # the done status is older than every later turn: not fresh
        for _ in range(2):
            self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start"])
        message = items.add_chat("p1", "owner", "What did you find?")
        self.tick(fake)
        self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start", f"chat:{message['id']}"])

    def test_the_owners_words_withdraw_the_close_ask_and_the_work_goes_on(self) -> None:
        fake = self.done_project([self.status_turn("working", text="On it."), self.status_turn("working"),
                                  self.status_turn("done")])
        ask = self.close_ask()
        message = items.add_chat("p1", "owner", "Also read the south pier next.")
        self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start", f"chat:{message['id']}"])
        self.tick(fake)
        end = next(d for d in rows.read_all()[1] if d["ask_id"] == ask["id"])
        self.assertEqual((end["end"], end["by"], end["reason"]), ("withdrawn", "runner", runner.WENT_ON))
        self.assertEqual(self.purposes(fake)[-1], "continue")
        self.assertEqual(self.project()["state"], "run")
        self.tick(fake)
        self.assertEqual(self.purposes(fake)[-1], "continue")
        second = self.close_ask()
        self.assertNotEqual(second["id"], ask["id"])
        self.assertEqual(self.project()["state"], "run")

    def test_a_pi_asks_stop_answer_from_before_0_4_4_reaches_the_pi(self) -> None:
        for key in ("stop", runner.CLOSE_KEY):
            with self.subTest(key=key):
                self.setUp()
                fake = self.started([self.status_turn("waiting"), self.status_turn("working")])
                choices = [{"key": "keep", "text": "Keep going.", "consequence": "It goes on.", "usd": 0},
                           {"key": key, "text": "Stop here.", "consequence": "The work stops.", "usd": 0}]
                with mock.patch.object(asks, "EV_KEYS", ()):
                    status, ask = items.raise_ask(good_ask(project="p1", kind="direction", choices=choices,
                                                           pick="keep"), items.AGENT)
                self.assertEqual(status, 200, ask)
                items.end_ask(ask["id"], "answer", key, by="owner", via="page")
                self.tick(fake)
                self.assertEqual(self.project()["state"], "run")
                self.assertEqual(self.purposes(fake), ["start", f"answer:{ask['id']}"])

    def test_a_pi_round_close_ask_closes_nothing(self) -> None:
        for key in ("end_round", "close"):
            with self.subTest(key=key):
                self.setUp()
                fake = self.started([self.status_turn("waiting"), self.status_turn("working")])
                choices = [{"key": key, "text": "End the round.", "consequence": "The round ends.", "usd": 0},
                           {"key": "more", "text": "One more round.", "consequence": "More readings.", "usd": 0}]
                status, ask = items.raise_ask(good_ask(project="p1", choices=choices, pick=key), items.AGENT)
                self.assertEqual(status, 200, ask)
                items.end_ask(ask["id"], "answer", key, by="owner", via="page")
                self.tick(fake)
                self.assertEqual(self.project()["state"], "run")
                self.assertEqual(self.purposes(fake), ["start", f"answer:{ask['id']}"])

    def test_done_threads_are_read(self) -> None:
        channel = FakeChannel({**GATE, "post": False}, self.cfg, items=[channel_item(1)])
        fake = FakeDriver(self.cfg)
        self.tick(fake, [channel])
        intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"][0]
        rows.end_ask(intake["id"], "answer", "accept", "", by="owner", via="page")
        self.tick(fake, [channel])
        items.close_project("p1", "done", "close:test")
        self.assertEqual(runner._open_threads("slack:tides"), ["1700.01"])

    def close_ask_post(self, owner_words: bool) -> tuple[dict, str]:
        """The post of the runner's close ask in a thread of a gate with or without owner words."""
        channel = FakeChannel({**GATE, "post": True}, self.cfg, items=[channel_item(1)])
        channel.owner_words = owner_words
        fake = FakeDriver(self.cfg, [self.status_turn("done")])
        self.tick(fake, [channel])
        intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"][0]
        rows.end_ask(intake["id"], "answer", "accept", "", by="owner", via="page")
        self.tick(fake, [channel])
        self.tick(fake, [channel])
        ask = self.close_ask()
        return ask, next(text for _thread, text in channel.sent if f"Ask {ask['id']}." in text)

    def test_the_close_ask_post_names_the_page_where_ev_reads_no_words(self) -> None:
        ask, post = self.close_ask_post(owner_words=False)
        self.assertIn(f"Ask {ask['id']}.\nAnswer on the page: http://127.0.0.1:{self.cfg.get('port', 8765)}/\n", post)
        self.assertNotIn(runner.CLOSE_REPLY, post)

    def test_the_close_ask_post_ends_with_the_close_word(self) -> None:
        channel = FakeChannel({**GATE, "post": True}, self.cfg, items=[channel_item(1)])
        channel.owner_words = True
        fake = FakeDriver(self.cfg, [self.status_turn("done")])
        self.tick(fake, [channel])
        intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"][0]
        rows.end_ask(intake["id"], "answer", "accept", "", by="owner", via="page")
        self.tick(fake, [channel])
        self.tick(fake, [channel])
        ask = self.close_ask()
        post = next(text for _thread, text in channel.sent if f"Ask {ask['id']}." in text)
        self.assertIn(f"Ask {ask['id']}.\n{runner.CLOSE_REPLY}\n", post)
        self.assertIn(f"- **{runner.CLOSE_KEY}**: Close the project. $0", post)

    def test_close_post_keeps_a_table_under_the_list(self) -> None:
        self.started([self.status_turn("waiting")])
        table = "Loads per span.\n| span | load |\n|---|---|\n| 1 | 40 t |\n| 2 | 38 t |"
        self.assertEqual(items.add_finding("p1", table, "strong", "results/a.csv", "pi")[0], 200)
        self.assertEqual(items.add_finding("p1", "Span 3 was not read.", "weak", "notes.md", "pi")[0], 200)
        event = items.add_event("", "p1", "done", "The project is done.", items.RUNNER, "close:t")
        post = runner.close_post(event, 8765, 3000)
        self.assertEqual(post, "\n".join([
            "**The project is done. What was found:**", "- Loads per span.",
            "- Span 3 was not read. _(sure: weak)_", "", "| span | load |", "|---|---|", "| 1 | 40 t |",
            "| 2 | 38 t |", "", "_(sure: strong)_"]))
        short = runner.close_post(event, 8765, 80)
        self.assertEqual(short, "**The project is done. What was found:**\n2 more on the page: http://127.0.0.1:8765/")

    def test_a_done_post_with_findings_keeps_a_short_header_and_puts_the_file_after_the_list(self) -> None:
        # Batch 2 made the header "The project is done. Answer so far: ... Last file sent: .... What was found:"
        # and the answer showed twice.
        self.started([self.status_turn("waiting")])
        items.add_finding("p1", "All three spans are within the limit.", "strong", "notes.md", "pi")
        items.add_event("", "p1", "file", f"{items.FILE_SENT}spans_report.md.", items.AGENT, "file:b")
        text = "The project is done." + items.so_far("p1", 200)
        self.assertIn("Answer so far", text)
        event = items.add_event("", "p1", "done", text, items.RUNNER, "close:t")
        self.assertEqual(runner.close_post(event, 8765, 3000), "\n".join([
            "**The project is done. What was found:**", "- All three spans are within the limit. _(sure: strong)_",
            "Last file sent: spans_report.md."]))
        self.assertEqual(runner._close_parts("The project is done. Answer so far: All three."),
                         ("The project is done.", ""))
        self.assertEqual(runner._close_parts("A step closed."), ("A step closed.", ""))

    def test_close_post_room_counts_the_last_file(self) -> None:
        self.started([self.status_turn("waiting")])
        items.add_finding("p1", "All three spans are within the limit.", "strong", "notes.md", "pi")
        items.add_finding("p1", "Span 3 was read twice, by two people.", "weak", "notes.md", "pi")
        items.add_event("", "p1", "file", f"{items.FILE_SENT}spans_report.md.", items.AGENT, "file:b")
        text = "The project is done." + items.so_far("p1", 180)
        event = items.add_event("", "p1", "done", text, items.RUNNER, "close:t")
        whole = len(runner.close_post(event, 8765, 3000))
        for room in (whole, whole - 1, 180):
            post = runner.close_post(event, 8765, room)
            self.assertLessEqual(len(post), room)
            self.assertIn("Last file sent: spans_report.md.", post)

    def test_a_stopped_event_gives_no_answer_so_far(self) -> None:
        self.started([self.status_turn("waiting")])
        items.add_finding("p1", "All three spans are within the limit.", "strong", "notes.md", "pi")
        items.add_event("", "p1", "file", f"{items.FILE_SENT}spans_report.md.", items.AGENT, "file:b")
        items.close_project("p1", "stopped", "close:t")
        self.assertEqual([e["text"] for e in items.events(project="p1") if e["kind"] == "stopped"],
                         ["The project stopped."])

    def test_the_latest_claim_is_a_whole_sentence_with_no_table_row(self) -> None:
        self.started([self.status_turn("waiting")])
        self.assertEqual(items.latest_claim("p1"), ("", ""))
        claim = "N=1 check. The load, e.g. the peak, is 40 t on span 1."
        items.add_finding("p1", claim + "\n| span | load |\n|---|---|\n| 1 | 40 |", "moderate", "a", "pi")
        self.assertEqual(items.latest_claim("p1"), (claim, "moderate"))
        items.add_finding("p1", "| span | load |\n|---|---|\n| 1 | 40 |", "strong", "a", "pi")
        self.assertEqual(items.latest_claim("p1"), ("", ""))

    def test_close_post_room_counts_the_table(self) -> None:
        self.started([self.status_turn("waiting")])
        items.add_finding("p1", "Span 3 was not read.", "weak", "notes.md", "pi")
        items.add_finding("p1", "Loads.\n| span | load |\n|---|---|\n" + "| 1 | 40 t |\n" * 20, "strong", "a", "pi")
        event = items.add_event("", "p1", "done", "The project is done.", items.RUNNER, "close:t")
        post = runner.close_post(event, 8765, 200)
        self.assertTrue(post.endswith("- Span 3 was not read. _(sure: weak)_\n1 more on the page: http://127.0.0.1:8765/"))
        self.assertLessEqual(len(post), 200)

    def test_a_table_finding_may_be_longer(self) -> None:
        self.started([self.status_turn("waiting")])
        table = "Loads.\n| span | load |\n|---|---|\n" + "| 1 | 40 t |\n" * 200
        items.add_finding("p1", table, "strong", "a", "pi")
        items.add_finding("p1", "x" * 1000, "weak", "a", "pi")
        lengths = [len(f["text"]) for f in items.findings()]
        self.assertTrue(items.MAX_FINDING_TABLE - 2 <= lengths[0] <= items.MAX_FINDING_TABLE, lengths)
        self.assertEqual(lengths[1], items.MAX_FINDING)
        self.assertIn("\n|---|---|\n", items.findings()[0]["text"])

    def test_first_prompt_orders_the_scope_pass_only_with_no_talk(self) -> None:
        self.started()
        row = self.project()
        prompt = runner.first_prompt(row)
        self.assertIn("ev pi question --scope", prompt)
        self.assertIn("the scout's brief at the end of your contract", prompt)
        self.assertNotIn((runner.PROMPTS / "scope.md").read_text(encoding="utf-8").strip(), prompt)
        self.assertEqual(prompt.count("```"), 2)
        self.assertNotIn(str(runner.PROMPTS), prompt)
        self.assertIn("write status `waiting`", prompt)
        talked = runner.first_prompt({**row, "talk_session_id": row["session_id"]})
        self.assertNotIn("--scope", talked)


class PostCuts(RunnerCase):
    """Design 3.3, T4-T5: a post body is cut at a line end; a table row is followed by a blank line."""

    def test_a_long_body_is_cut_at_a_line_end(self) -> None:
        body = "\n".join(f"line {n} " + "x" * 50 for n in range(200))
        out = runner._with_now(body, "running")
        cut, now = out.rsplit("\n", 1)
        self.assertEqual(now, base_module().now_line("running"))
        self.assertTrue(body.startswith(cut + "\n"))
        self.assertLessEqual(len(cut), base_module().MAX_POST - runner.NOW_ROOM)

    def test_a_table_row_gets_a_blank_line_before_the_now_line(self) -> None:
        out = runner._with_now("Loads:\n| span | load |\n|---|---|\n| 1 | 40 t |", "done")
        self.assertTrue(out.endswith("| 1 | 40 t |\n\n" + base_module().now_line("done")))
        self.assertTrue(runner._with_now("Plain.", "done").endswith("Plain.\n" + base_module().now_line("done")))

    def test_the_signed_post_keeps_one_blank_line_after_a_table(self) -> None:
        sent = base_module()._signed_body(runner._with_now("| a |\n|---|\n| 1 |", "done"))
        self.assertIn("| 1 |\n\n_Now: done._ · Posted by EV", sent)
        self.assertNotIn("| 1 |\n\n\n", sent)

    def test_a_fanned_out_long_agent_table_is_cut_at_a_row(self) -> None:
        channel = FakeChannel({**GATE, "post": True}, self.cfg, items=[channel_item(1)])
        fake = FakeDriver(self.cfg, [self.status_turn("waiting")])
        self.tick(fake, [channel])
        intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"][0]
        rows.end_ask(intake["id"], "answer", "accept", "", by="owner", via="page")
        self.tick(fake, [channel])
        self.pi_ask()
        rows_text = "".join(f"| {n} | {n} t |\n" for n in range(600))
        items.answer_chat("p1", [], "Loads.\n| span | load |\n|---|---|\n" + rows_text, via="slack:tides")
        self.tick(fake, [channel])
        post = next(t for _thread, t in channel.sent if t.startswith("**Agent:**"))
        body, footer = post.rsplit("\n\n", 1)
        self.assertTrue(footer.startswith("_Now: "), footer)
        self.assertRegex(body.rsplit("\n", 1)[-1], r"^\| \d+ \| \d+ t \|$")


def base_module():
    return runner.channels_module.base


class Care(RunnerCase):
    """Owner ruling 2026-12-03: EV suggests a compact on the next prompt; the agent pings when it is ready."""

    def big(self, call: dict) -> Turn:
        self.write_status("p1", state="working", step_boundary=False, next="read the south pier")
        return Turn(ok=True, text="ok", tokens=5000)

    def test_above_the_limit_the_next_prompt_carries_the_suggestion_and_no_stash_order_is_sent(self) -> None:
        fake = self.started([self.big] * 4)
        self.tick(fake)
        self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start", "continue", "continue"])
        self.assertIn("suggestion, not an order", fake.calls[1]["prompt"])
        self.assertIn("ev pi compact", fake.calls[1]["prompt"])
        self.assertNotIn("suggestion", fake.calls[2]["prompt"])
        self.assertFalse(any(c["purpose"].startswith("care:") for c in fake.calls))

    def test_the_ping_makes_the_runner_compact_then_regain_in_the_same_session(self) -> None:
        def ping(call: dict) -> Turn:
            self.write_status("p1", state="working", step_boundary=True, next="read the south pier")
            paths.handoff("p1").write_text(HANDOFF, encoding="utf-8")
            self.assertEqual(care.request_compact("p1"), [])
            return Turn(ok=True, text="ok", tokens=5000)

        fake = self.started([self.big, ping, Turn(ok=True, compacted=True), Turn(ok=True, text="back")])
        for _ in range(3):
            self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start", "continue", "care:compact", "care:regain"])
        self.assertTrue(fake.calls[2]["prompt"].startswith("/compact Keep the path "))
        self.assertEqual({c["session_id"] for c in fake.calls}, {self.project()["session_id"]})
        self.assertEqual([c["kind"] for c in fake.calls[1:]], ["send"] * 3)
        self.assertEqual(self.project()["care"], "")

    def test_no_ping_no_compact_however_many_turns_pass(self) -> None:
        def boundary(call: dict) -> Turn:
            self.write_status("p1", state="working", step_boundary=True, next="read the south pier")
            return Turn(ok=True, text="ok", tokens=900000)

        fake = self.started([boundary] * 20)
        for _ in range(12):
            self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start"] + ["continue"] * 12)
        hinted = [n for n, c in enumerate(fake.calls) if "suggestion, not an order" in c["prompt"]]
        self.assertEqual(hinted, [1, 1 + care.HINT_EVERY_TURNS, 1 + 2 * care.HINT_EVERY_TURNS])


class Loop(RunnerCase):
    def test_heartbeat_tick_grows(self) -> None:
        fake = FakeDriver(self.cfg)
        self.tick(fake)
        first = rows.read_json(paths.heartbeat(), {})
        self.tick(fake)
        second = rows.read_json(paths.heartbeat(), {})
        self.assertEqual((first["tick"], second["tick"]), (1, 2))
        self.assertEqual(second["pid"], os.getpid())
        self.assertEqual(second["version"], ev.version())  # the self-update's self-test reads it (design 27)

    def test_second_runner_exits(self) -> None:
        paths.ensure()
        holder = open(paths.runner_lock(), "a")
        self.addCleanup(holder.close)
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fake = FakeDriver(self.cfg)
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.run(self.cfg, driver=fake, channels=[], ticks=1)
        self.assertEqual(code, 1)
        self.assertIn("A runner is already on.", out.getvalue())
        self.assertFalse(paths.heartbeat().exists())

    def test_run_ticks_and_releases_the_lock(self) -> None:
        fake = FakeDriver(self.cfg)
        self.assertEqual(runner.run(self.cfg, driver=fake, channels=[], ticks=2), 0)
        self.assertEqual(rows.read_json(paths.heartbeat(), {})["tick"], 2)
        self.assertEqual(runner.run(self.cfg, driver=fake, channels=[], ticks=1), 0)

    def record_turn(self, pid: int) -> None:
        rows.append(paths.turns(), {"turn_id": "t1", "project": "p1", "session_id": "s1", "purpose": "start",
                                    "pid": 0, "started": rows.now()})
        rows.append(paths.turns(), {"turn_id": "t1", "pid": pid})

    def test_recover_leaves_a_process_that_is_not_a_turn(self) -> None:
        child = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.record_turn(child.pid)
        runner.recover()
        time.sleep(0.2)
        self.assertIsNone(child.poll())
        self.assertEqual(driver_module.turns()["t1"]["error"], "runner restarted")
        self.assertEqual(driver_module.live_turns(), [])

    def test_recover_kills_the_group_and_ends_the_turn(self) -> None:
        stub = self.tmp / "bin" / "claude"
        stub.parent.mkdir()
        stub.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        stub.chmod(0o755)
        child = subprocess.Popen([str(stub)], start_new_session=True)
        self.addCleanup(lambda: child.poll() is None and os.killpg(child.pid, 9))
        for _ in range(50):
            if "claude" in subprocess.run(["ps", "-p", str(child.pid), "-o", "command="], capture_output=True,
                                          text=True).stdout:
                break
            time.sleep(0.02)
        self.record_turn(child.pid)
        runner.recover()
        self.assertIsNotNone(child.wait(timeout=10))
        merged = driver_module.turns()["t1"]
        self.assertIs(merged["ok"], False)
        self.assertEqual(merged["error"], "runner restarted")
        self.assertEqual(driver_module.live_turns(), [])


    def test_invalid_config_exits_before_any_step(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.run({**self.cfg, "max_agents": 99}, driver=FakeDriver(self.cfg), channels=[], ticks=1)
        self.assertEqual(code, 1)
        self.assertIn("max_agents", out.getvalue())
        self.assertFalse(paths.runner_lock().exists())
        self.assertFalse(paths.heartbeat().exists())


class Fixes(RunnerCase):
    def test_retry_reply_keeps_the_replies_cursor(self) -> None:
        reply = Reply(gate="slack:tides", thread="1700.01", ref="1700.09", author_id=OWNER, author="Sam",
                      text="accept", at="")
        channel = FakeChannel(GATE, self.cfg, items=[channel_item(1)], replies=[reply])
        fake = FakeDriver(self.cfg)
        with mock.patch.object(runner.channels_module, "handle_reply", return_value="retry"):
            with self.assertLogs("ev.runner", "ERROR") as logs:
                self.tick(fake, [channel])
        self.assertTrue(any("1700.09" in line and "slack:tides" in line for line in logs.output))
        self.assertNotIn("replies:slack:tides", rows.read_json(paths.cursors(), {}))
        self.tick(fake, [channel])
        self.assertIn("p1", items.projects())

    def test_missing_grant_is_repaired_once(self) -> None:
        self.accept_item()
        fake = FakeDriver(self.cfg)
        self.tick(fake)
        kept = [line for line in self.lines(paths.spend()) if '"grant"' not in line]
        paths.spend().write_text("".join(line + "\n" for line in kept), encoding="utf-8")
        self.tick(fake)
        self.tick(fake)
        grants = [line for line in self.lines(paths.spend()) if '"grant"' in line]
        self.assertEqual(len(grants), 1)

    def test_repo_gone_from_config_raises_one_ask_and_no_turn(self) -> None:
        fake = self.started([self.status_turn("working")])
        self.cfg["repos"] = []
        with mock.patch.object(fake, "send", wraps=fake.send) as send:
            for _ in range(3):
                self.tick(fake)
        send.assert_not_called()
        self.assertEqual(self.purposes(fake), ["start"])
        found = self.runner_asks()
        self.assertEqual(len(found), 1)
        self.assertIn("not inside a configured repo", found[0]["why_now"])

    def test_refused_turn_raises_one_ask_and_stops_turns(self) -> None:
        refused = []

        class Refuser(FakeDriver):
            def send(self, project, *args, **kwargs):
                refused.append(project)
                return Turn(ok=False, refused=True, error="session_id: not a safe name")

        self.started([self.status_turn("working")])
        fake = Refuser(self.cfg)
        with self.assertLogs("ev.runner", "ERROR"):
            for _ in range(4):
                self.tick(fake)
        self.assertEqual(refused, ["p1"])
        found = self.runner_asks()
        self.assertEqual(len(found), 1)
        self.assertIn("not a safe name", found[0]["why_now"])

    def test_failed_first_turn_is_sent_again(self) -> None:
        self.accept_item()
        fake = FakeDriver(self.cfg, [Turn(ok=False, error="boom"), self.status_turn("working")])
        self.tick(fake)
        self.assertEqual(self.project()["state"], "start")
        self.tick(fake)
        self.assertEqual([(c["kind"], c["purpose"]) for c in fake.calls], [("start", "start"), ("send", "start")])
        self.assertIn("contract", fake.calls[1]["prompt"])
        self.assertEqual(self.project()["state"], "run")

    def test_two_failed_first_turns_raise_one_stopped_ask(self) -> None:
        self.accept_item()
        fake = FakeDriver(self.cfg, [Turn(ok=False, error="a"), Turn(ok=False, error="b")])
        for _ in range(5):
            self.tick(fake)
        self.assertEqual(self.purposes(fake), ["start", "start"])
        self.assertEqual(len(self.runner_asks()), 1)

    def test_runner_care_ask_answered_stop_stops_the_project(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        status, ask = asks.add_once(asks.runner_ask("p1", "care", "Context care stopped. Continue?", "A test."))
        self.assertEqual(status, 200, ask)
        rows.end_ask(ask["id"], "answer", "stop", "not worth it now", by="owner", via="page")
        self.tick(fake)
        self.tick(fake)
        self.assertEqual(self.project()["state"], "stopped")
        self.assertEqual(self.purposes(fake), ["start"])

    def test_every_project_gets_a_turn_under_the_cap(self) -> None:
        for n in range(1, 7):
            self.accept_item(n)
        self.cfg["max_agents"] = 2
        fake = FakeDriver(self.cfg, [self.status_turn("working", project=f"p{n}") for n in range(1, 7)])
        for _ in range(3):
            self.tick(fake)
        self.assertEqual(sorted(c["project"] for c in fake.calls), [f"p{n}" for n in range(1, 7)])


class Channels(RunnerCase):
    def channel(self, post: bool = False, item_list=(), replies=()) -> FakeChannel:
        return FakeChannel({**GATE, "post": post}, self.cfg, items=item_list, replies=replies)

    def test_ingest_one_intake_ask_per_item(self) -> None:
        channel = self.channel(item_list=[channel_item(1), channel_item(2)])
        fake = FakeDriver(self.cfg)
        self.tick(fake, [channel])
        self.tick(fake, [channel])
        intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"]
        self.assertEqual(len(intake), 2)
        self.assertEqual(intake[0]["question"], "Are the bridge loads within the limit, span 1?")
        self.assertEqual(fake.calls, [])

    def test_ingest_seen_item_is_skipped_after_a_cursor_loss(self) -> None:
        channel = self.channel(item_list=[channel_item(1)])
        fake = FakeDriver(self.cfg)
        self.tick(fake, [channel])
        paths.cursors().unlink()
        self.tick(fake, [channel])
        self.assertEqual(len([a for a in rows.read_all()[0] if a["kind"] == "intake"]), 1)

    def test_intake_question_from_one_call_when_a_skill_is_set(self) -> None:
        self.cfg["decision_skill"] = str(self.tmp / "skill")
        channel = self.channel(item_list=[channel_item(1)])
        fake = FakeDriver(self.cfg, [Turn(ok=True, text="\nAre span 1 loads under the limit?\nmore")])
        self.tick(fake, [channel])
        intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"][0]
        self.assertEqual(intake["question"], "Are span 1 loads under the limit?")
        self.assertEqual(fake.calls[0]["purpose"], "intake_question")
        self.assertIn("```text", fake.calls[0]["prompt"])

    def test_intake_question_falls_back_on_a_failed_call(self) -> None:
        self.cfg["decision_skill"] = str(self.tmp / "skill")
        channel = self.channel(item_list=[channel_item(1)])
        fake = FakeDriver(self.cfg, [Turn(ok=False, error="down")])
        with self.assertLogs("ev.runner", "WARNING"):
            self.tick(fake, [channel])
        intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"][0]
        self.assertEqual(intake["question"], "Are the bridge loads within the limit, span 1?")

    def test_an_owner_reply_accept_alone_starts_nothing_it_goes_to_the_agent(self) -> None:
        reply = Reply(gate="slack:tides", thread="1700.01", ref="1700.09", author_id=OWNER, author="Sam",
                      text="accept 7", at="")
        channel = self.channel(item_list=[channel_item(1)], replies=[reply])
        fake = FakeDriver(self.cfg)
        self.tick(fake, [channel])
        self.tick(fake, [channel])
        self.assertEqual(rows.read_all()[1], [])
        self.assertEqual(self.project()["state"], "talk")
        self.assertEqual(self.purposes(fake), ["talk:start"])
        self.assertIn("accept 7", fake.calls[0]["prompt"])
        self.assertEqual(spend.totals(rows.read_rows(paths.spend(), spend.SPEND_NEED)[0], [])["total"]["budget"], 0)

    def test_posting_off_sends_nothing(self) -> None:
        channel = self.channel(post=False, item_list=[channel_item(1)])
        fake = FakeDriver(self.cfg, [self.status_turn("waiting")])
        self.tick(fake, [channel])
        intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"][0]
        rows.end_ask(intake["id"], "answer", "accept", "", by="owner", via="page")
        self.tick(fake, [channel])
        self.pi_ask()
        self.tick(fake, [channel])
        self.assertEqual(channel.sent, [])

    def test_posting_on_posts_accepted_and_ask_once(self) -> None:
        channel = self.channel(post=True, item_list=[channel_item(1)])
        fake = FakeDriver(self.cfg, [self.status_turn("waiting")])
        self.tick(fake, [channel])
        self.assertEqual(len(channel.sent), 1)
        intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"][0]
        self.assertTrue(channel.sent[0][1].startswith(runner.FIRST_SEEN_OTHER))
        rows.end_ask(intake["id"], "answer", "accept", "", by="owner", via="page")
        self.tick(fake, [channel])
        ask = self.pi_ask()
        self.tick(fake, [channel])
        self.tick(fake, [channel])
        texts = [text for _thread, text in channel.sent][1:]
        self.assertEqual(len(texts), 2)
        self.assertTrue(texts[0].startswith("Started in repo with a $5 budget. Project p1."))
        self.assertIn(f"Ask {ask['id']}.", texts[1])
        self.assertIn("- **Continue** (agent's pick): Read one more week. $2.5", texts[1])
        self.assertIn(f"http://127.0.0.1:{self.cfg['port']}/", texts[1])
        for line in ("High tide at the north pier", "The gauge was read twice a day"):
            self.assertNotIn(line, texts[1])
        self.assertEqual({thread for thread, _ in channel.sent}, {"1700.01"})

    def test_page_answer_is_posted_once(self) -> None:
        channel = self.channel(post=True, item_list=[channel_item(1)])
        fake = FakeDriver(self.cfg, [self.status_turn("waiting")])
        self.tick(fake, [channel])
        intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"][0]
        rows.end_ask(intake["id"], "answer", "accept", "", by="owner", via="page")
        self.tick(fake, [channel])
        ask = self.pi_ask()
        items.end_ask(ask["id"], "answer", "Close", "", by="owner", via="page")
        self.tick(fake, [channel])
        self.tick(fake, [channel])
        answered = [t for _thread, t in channel.sent if "Answered on the page" in t]
        self.assertEqual(len(answered), 1)

    def accepted_channel(self, script=()) -> tuple[FakeChannel, FakeDriver]:
        """A posting channel whose item 1700.01 is accepted on the page; p1 waits on a live ask."""
        channel = self.channel(post=True, item_list=[channel_item(1)])
        fake = FakeDriver(self.cfg, [self.status_turn("waiting"), *script])
        self.tick(fake, [channel])
        intake = [a for a in rows.read_all()[0] if a["kind"] == "intake"][0]
        rows.end_ask(intake["id"], "answer", "accept", "", by="owner", via="page")
        self.tick(fake, [channel])
        self.pi_ask()
        return channel, fake

    def test_agent_chat_answer_is_posted_once_in_the_thread(self) -> None:
        def answer(call: dict) -> Turn:
            return Turn(ok=True, text="Span 1 is within the limit." if call["purpose"].startswith("chat:") else "ok")

        channel, fake = self.accepted_channel([answer, answer])
        channel.replies += [Reply(gate="slack:tides", thread="1700.01", ref="1700.20", author_id=OWNER,
                                  author="Sam", text="How is span 1?", at=""),
                            Reply(gate="slack:tides", thread="1700.01", ref="1700.21", author_id="U0002",
                                  author="Kim", text="How is span 2?", at="")]
        self.tick(fake, [channel])
        self.tick(fake, [channel])
        chat = [(thread, t) for thread, t in channel.sent if "**Agent:**" in t]
        self.assertEqual(len(chat), 1)
        self.assertEqual(chat[0][0], "1700.01")
        self.assertIn("Span 1 is within the limit.", chat[0][1])
        self.assertTrue(chat[0][1].endswith(f" · Posted by EV {ev.version()}"))
        prompts = [c["prompt"] for c in fake.calls if c["purpose"].startswith("chat:")]
        self.assertEqual(len(prompts), 1)
        self.assertIn("quote no source lines", prompts[0])
        self.assertNotIn("span 2", prompts[0])
        self.assertEqual([f["text"] for f in items.feedback()], ["How is span 2?"])


if __name__ == "__main__":
    import unittest
    unittest.main()
