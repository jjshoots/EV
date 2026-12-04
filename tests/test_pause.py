"""The Claude limit pause (design section 22, owner ruling 2026-12-03, "Fix 1").

Seen 2026-12-03 16:25: every turn failed with "You've hit your individual spend limit ... your 5-hour limit resets
8:50pm (America/Los_Angeles)"; EV made 16 failed turns and raised 3 confusing asks. FakeDriver and FakeChannel only.
"""
import io
import time
from contextlib import redirect_stdout
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

from ev import care, cli, driver as driver_module, items, pause, paths, rows, runner, server
from ev.channels import FakeChannel
from ev.driver import FakeDriver, Turn
from tests.test_live import LiveCase
from tests.test_runner import GATE, RunnerCase, channel_item

LIMIT = ("result is_error: You've hit your individual spend limit · run /usage-credits to ask your admin for a "
         "higher limit · your 5-hour limit resets 8:50pm (America/Los_Angeles)")
BILLING = "result is_error: API Error: 403 You can't use your Claude subscription for this request."


def limited(call: dict) -> Turn:
    return Turn(ok=False, error=LIMIT)


class Classify(RunnerCase):
    def test_the_two_classes_and_others(self) -> None:
        self.assertEqual(pause.limited(LIMIT), "limit")
        self.assertEqual(pause.limited("You have hit your weekly usage limit."), "limit")
        self.assertEqual(pause.limited(BILLING), "billing")
        self.assertEqual(pause.limited("result is_error: tool failed"), "")
        self.assertEqual(pause.limited(""), "")

    def test_the_reset_time_is_read_in_its_zone(self) -> None:
        zone = ZoneInfo("America/Los_Angeles")
        now = datetime(2026, 12, 3, 16, 25, tzinfo=zone).timestamp()
        self.assertEqual(pause.reset_at(LIMIT, now), datetime(2026, 12, 3, 20, 50, tzinfo=zone).timestamp())
        later = datetime(2026, 12, 3, 21, 0, tzinfo=zone).timestamp()
        self.assertEqual(pause.reset_at(LIMIT, later), datetime(2026, 12, 4, 20, 50, tzinfo=zone).timestamp())
        self.assertIsNone(pause.reset_at(BILLING, now))
        self.assertIsNone(pause.reset_at("resets 25:99pm", now))

    def test_note_writes_the_pause_once_and_keeps_its_since(self) -> None:
        self.assertIsNone(pause.note("tool failed"))
        self.assertFalse(paths.pause().exists())
        first = pause.note(LIMIT)
        self.assertEqual(first["kind"], "limit")
        self.assertIsNotNone(first["until"])
        pause.update(since="2026-12-03T16:25:00-08:00")
        second = pause.note(BILLING)
        self.assertEqual(second["since"], "2026-12-03T16:25:00-08:00")
        self.assertIsNone(second["until"])
        self.assertEqual(pause.due(second, time.time()), "")
        self.assertEqual(pause.due(second, time.time() + pause.PROBE_SECONDS + 1), "probe")

    def test_the_line(self) -> None:
        row = pause.note(LIMIT)
        self.assertTrue(pause.line(row).startswith("The Claude limit is reached. EV continues at "))
        self.assertIn("checks every 10 minutes", pause.line({"since": "x", "until": None}))


class Flow(RunnerCase):
    def channel(self) -> FakeChannel:
        return FakeChannel({**GATE, "post": True}, self.cfg, items=[channel_item(1)])

    def running(self, script) -> tuple[FakeChannel, FakeDriver]:
        channel = self.channel()
        fake = FakeDriver(self.cfg, list(script))
        self.tick(fake, [channel])
        intake = next(a for a in rows.read_all()[0] if a["kind"] == "intake")
        items.end_ask(intake["id"], "answer", "accept", "", by="owner", via=items.PAGE)
        self.tick(fake, [channel])
        self.assertEqual(self.project()["state"], "run")
        return channel, fake

    def test_a_limit_failure_pauses_ev_with_one_line_and_no_ask_and_resumes_by_itself(self) -> None:
        channel, fake = self.running([self.status_turn("working"), limited] + [self.status_turn("working")] * 9)
        self.tick(fake, [channel])  # the continue turn fails on the limit
        self.assertIsNotNone(pause.current())
        calls = len(fake.calls)
        for _ in range(4):
            self.tick(fake, [channel])
        self.assertEqual(len(fake.calls), calls)  # no turn while paused
        self.assertEqual(self.runner_asks(), [])
        lines = [t for _thread, t in channel.sent if t.startswith(pause.PAUSED)]
        self.assertEqual(len(lines), 1)
        # Chat given during the pause is kept.
        message = items.add_chat("p1", "owner", "Read the south gauge too.", via=items.PAGE)
        pause.update(until=time.time() - 1)
        self.tick(fake, [channel])
        self.assertIsNone(pause.current())
        self.assertEqual(len([t for _thread, t in channel.sent if t.startswith(pause.RESUMED)]), 1)
        self.assertIn(f"chat:{message['id']}", [c["purpose"] for c in fake.calls[calls:]])
        self.assertEqual(self.runner_asks(), [])

    def test_limit_failures_are_not_counted_against_the_project(self) -> None:
        channel, fake = self.running([self.status_turn("working")] + [limited] * 3 + [self.status_turn("working")] * 3)
        for _ in range(3):
            self.tick(fake, [channel])
            pause.clear()
        self.assertEqual(self.runner_asks(), [])
        self.assertEqual(runner._Snapshot().failures("p1", "continue"), 0)

    def test_the_drivers_refuse_every_turn_but_the_probe_while_paused(self) -> None:
        pause.note(LIMIT)
        fake = FakeDriver(self.cfg)
        turn = fake.one_shot("hi", "intake_question", driver_module.proxy_opts(self.cfg))
        self.assertEqual((turn.refused, turn.error), (True, pause.REFUSED))
        turn = fake.one_shot("hi", pause.PROBE, driver_module.proxy_opts(self.cfg))
        self.assertTrue(turn.ok)

    def test_with_no_reset_time_a_probe_runs_every_ten_minutes_and_an_ok_probe_resumes(self) -> None:
        channel, fake = self.running([self.status_turn("working")] * 9)
        pause.note(BILLING)
        self.tick(fake, [channel])
        self.assertNotIn(pause.PROBE, [c["purpose"] for c in fake.calls])
        pause.update(next_probe=time.time() - 1)
        fake.script.insert(0, Turn(ok=False, error=BILLING))
        self.tick(fake, [channel])
        self.assertEqual([c["purpose"] for c in fake.calls].count(pause.PROBE), 1)
        self.assertIsNotNone(pause.current())
        self.assertGreater(pause.current()["next_probe"], time.time() + pause.PROBE_SECONDS - 60)
        pause.update(next_probe=time.time() - 1)
        self.tick(fake, [channel])
        self.assertIsNone(pause.current())

    def test_the_tick_plans_no_turn_while_paused(self) -> None:
        pause.note(LIMIT)
        with mock.patch.object(runner, "_projects") as projects, mock.patch.object(runner, "_desk") as desks, \
                mock.patch.object(runner, "_decide") as decide:
            self.tick(FakeDriver(self.cfg), [self.channel()])
        self.assertEqual((projects.call_count, desks.call_count, decide.call_count), (0, 0, 0))

    def test_a_restart_keeps_the_pause(self) -> None:
        pause.note(LIMIT)
        self.assertEqual(rows.read_json(paths.pause(), {})["kind"], "limit")
        fake = FakeDriver(self.cfg)
        self.tick(fake)
        self.assertIsNotNone(pause.current())

    def test_care_does_not_stop_on_a_limit_failure(self) -> None:
        channel, fake = self.running([self.status_turn("working")] * 3)
        items.set_project("p1", care="compact", care_since=time.time() - 1)
        fake.script[:0] = [limited]
        care.step(self.project(), fake, self.cfg)
        self.assertEqual(self.project()["care"], "compact")
        self.assertEqual(self.runner_asks(kind="care"), [])

    def test_the_status_and_the_page_show_the_pause(self) -> None:
        pause.note(LIMIT)
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(["status"])
        self.assertIn("paused: The Claude limit is reached. EV continues at", out.getvalue())
        self.assertTrue(server.runner_state(self.cfg)["pause"].startswith(pause.PAUSED))
        pause.clear()
        self.assertEqual(server.runner_state(self.cfg)["pause"], "")

    def test_a_desk_turn_on_the_limit_keeps_the_message_queued(self) -> None:
        self.cfg["front_desk"] = True
        channel, fake = self.running([self.status_turn("waiting")] + [limited] * 3)
        with mock.patch.object(pause, "current", return_value=None):
            message = items.add_desk("p1", channel.name, "1800.9", "U0002", "Kim", False, "What did you find?")
            runner._desk(self.cfg, fake, channel, self.pool)
        self.assertEqual(next(m for m in items.desk("p1") if m["id"] == message["id"])["state"], "queued")


class Live(LiveCase):
    def test_the_live_driver_starts_no_turn_and_writes_no_steer_while_paused(self) -> None:
        self.assertTrue(self.send("hello", "start", start=True).ok)
        pause.note(LIMIT)
        turn = self.send("again")
        self.assertEqual((turn.refused, turn.error), (True, pause.REFUSED))
        self.assertFalse(self.driver.steer("p1", ("chat:x",), "hi", "chat:x"))
        pause.clear()
        self.assertTrue(self.send("again").ok)
