"""The Slack reads run on their own interval (owner ruling 2026-12-03: "We can set that threads are checked
every 5 mins"); the rest of the tick runs every tick."""
import contextlib
import io
import math
import time
from unittest import mock

from ev import cli, config, paths, rows, runner
from ev.channels import FakeChannel
from ev.driver import FakeDriver
from tests.fakes import EvCase
from tests.test_runner import GATE, RunnerCase, channel_item


class Counting(FakeChannel):
    """A FakeChannel that counts its reads."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.reads = {"ingest": 0, "replies": 0}

    def _ingest(self, cursor):
        self.reads["ingest"] += 1
        return super()._ingest(cursor)

    def _read_replies(self, threads, cursor):
        self.reads["replies"] += 1
        return super()._read_replies(threads, cursor)


class Fields(EvCase):
    def test_a_config_without_the_fields_gets_the_defaults(self) -> None:
        paths.ensure()
        rows.write_json(paths.config(), {"repos": [], "gates": [], "tick_seconds": 20})
        cfg = config.load()
        self.assertEqual((cfg["slack_ingest_seconds"], cfg["slack_replies_seconds"],
                          cfg["slack_replies_waiting_seconds"]), (0, 300, 60))
        self.assertEqual(config.validate(cfg), [])

    def test_a_bad_value_is_refused_with_the_field_name(self) -> None:
        for key in config.READ_FIELDS:
            for bad in (-1, "300", True, None, math.nan, math.inf, 86401):
                cfg = config.load()
                cfg[key] = bad
                problems = config.save(cfg)
                self.assertTrue(any(p.startswith(f"{key}:") for p in problems), (key, bad, problems))
            cfg = config.load()
            cfg[key] = 0
            self.assertEqual(config.save(cfg), [])
        self.assertFalse(paths.config().exists() and config.load()["slack_replies_seconds"] == -1)

    def test_status_shows_the_reads(self) -> None:
        cfg = config.load()
        cfg["gates"] = [dict(GATE)]
        self.assertEqual(config.save(cfg), [])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.cmd_status(None)
        self.assertIn("slack reads: new messages every tick; thread replies every 300s (every 60s for 15 minutes "
                      "after an ask is posted)", out.getvalue())


class Interval(RunnerCase):
    def setUp(self) -> None:
        super().setUp()
        self.cfg["slack_replies_seconds"] = 300
        self.assertEqual(config.save(self.cfg), [])
        self.cfg = config.load()
        self.now = [time.time()]
        patch = mock.patch.object(runner, "_clock", lambda: self.now[0])
        patch.start()
        self.addCleanup(patch.stop)

    def channel(self, post: bool = False) -> Counting:
        return Counting({**GATE, "post": post}, self.cfg, items=[channel_item(1)])

    def run_until(self, channel: Counting, fake: FakeDriver, seconds: float, step: float = 10) -> None:
        end = self.now[0] + seconds
        while self.now[0] < end:
            self.tick(fake, [channel])
            self.now[0] += step

    def test_replies_are_read_once_per_interval_and_ingest_every_tick(self) -> None:
        channel, fake = self.channel(), FakeDriver(self.cfg)
        self.tick(fake, [channel])
        self.assertEqual(channel.reads, {"ingest": 1, "replies": 1})
        self.now[0] += 10
        self.run_until(channel, fake, 280)
        self.assertEqual(channel.reads, {"ingest": 29, "replies": 1})
        self.now[0] += 10
        self.tick(fake, [channel])
        self.assertEqual(channel.reads, {"ingest": 30, "replies": 2})

    def test_the_last_read_time_survives_a_restart(self) -> None:
        fake = FakeDriver(self.cfg)
        self.tick(fake, [self.channel()])
        again = self.channel()
        self.now[0] += 60
        self.tick(fake, [again])
        self.assertEqual(again.reads["replies"], 0)
        self.assertIn(f"read:replies:{again.name}", rows.read_json(paths.cursors(), {}))

    def test_a_clock_that_went_back_reads_at_once(self) -> None:
        channel, fake = self.channel(), FakeDriver(self.cfg)
        self.tick(fake, [channel])
        self.now[0] -= 3600
        self.tick(fake, [channel])
        self.assertEqual(channel.reads["replies"], 2)

    def test_the_ingest_interval_when_set(self) -> None:
        self.cfg["slack_ingest_seconds"] = 120
        channel, fake = self.channel(), FakeDriver(self.cfg)
        self.run_until(channel, fake, 300)
        self.assertEqual(channel.reads["ingest"], 3)

    def test_after_an_ask_is_posted_replies_are_read_at_the_waiting_interval_for_15_minutes(self) -> None:
        channel, fake = self.channel(post=True), FakeDriver(self.cfg)
        self.tick(fake, [channel])
        self.assertEqual(len(channel.sent), 1)
        self.now[0] += 10
        self.run_until(channel, fake, 600)
        self.assertGreaterEqual(channel.reads["replies"], 10)
        self.assertLessEqual(channel.reads["replies"], 12)
        self.now[0] += config.ASKED_LATELY_SECONDS
        before = channel.reads["replies"]
        self.run_until(channel, fake, 590)
        self.assertLessEqual(channel.reads["replies"] - before, 2)

    def test_an_answered_ask_is_no_reason_to_read_sooner(self) -> None:
        channel, fake = self.channel(post=True), FakeDriver(self.cfg, [self.status_turn("working")] * 60)
        self.tick(fake, [channel])
        intake = next(a for a in rows.read_all()[0] if a["kind"] == "intake")
        self.assertEqual(rows.end_ask(intake["id"], "answer", "accept", "", by="owner", via="page")[0], 200)
        self.now[0] += 10
        self.run_until(channel, fake, 280)
        self.assertEqual(channel.reads["replies"], 1)
