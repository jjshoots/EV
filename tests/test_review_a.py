"""Fixes of the 0.4 design review (agent A): a dead talk after two failures, events lost on a kill between two
writes, and a fan-out cursor that moved past events while posts.jsonl had a bad line. FakeDriver only."""
from datetime import datetime, timedelta
from unittest import mock

from ev import items, paths, rows, runner
from ev.driver import FakeDriver, Turn
from tests.test_runner import RunnerCase
from tests.test_talk import TalkCase


class Kill(Exception):
    """The runner died right after a write."""


def kill_after_first(kind: str, state: str):
    """A patch: the first write of an event of `kind`, or of the project state `state`, is done and then the
    runner dies (Kill), so the second write of the pair is never made."""
    real_set, real_event = items.set_project, items.add_event
    killed = []

    def die() -> None:
        if not killed:
            killed.append(True)
            raise Kill

    def set_project(project, **fields):
        out = real_set(project, **fields)
        if fields.get("state") == state:
            die()
        return out

    def add_event(item_id, project, event_kind, *args, **kwargs):
        out = real_event(item_id, project, event_kind, *args, **kwargs)
        if event_kind == kind:
            die()
        return out

    return mock.patch.multiple(items, set_project=set_project, add_event=add_event)


class TalkRetry(TalkCase):
    def test_two_failed_talk_turns_raise_one_retry_ask_and_its_answer_tries_again(self) -> None:
        channel = self.owner_channel()
        fake = FakeDriver(self.cfg, [Turn(ok=False, error="a"), Turn(ok=False, error="b"), Turn(ok=True, text="Hi.")])
        for _ in range(4):
            self.tick(fake, [channel])
        self.assertEqual([c["purpose"] for c in fake.calls], [runner.TALK_START] * 2)
        live = self.runner_asks(live_only=True)
        self.assertEqual(len(live), 1)
        self.assertEqual([c["key"] for c in live[0]["choices"]], ["continue"])
        self.assertIn("could not reply. Try again?", live[0]["ask"])
        later = (datetime.now() + timedelta(seconds=5)).astimezone().isoformat(timespec="seconds")
        with mock.patch.object(rows, "now", return_value=later):
            status, end = items.end_ask(live[0]["id"], "answer", "continue", "the agent can try again now", by="owner",
                                       via=items.PAGE)
        self.assertEqual(status, 200, end)
        self.tick(fake, [channel])
        self.assertEqual([c["purpose"] for c in fake.calls], [runner.TALK_START] * 3)
        self.assertEqual(len(self.runner_asks()), 1)


class KillBetweenWrites(RunnerCase):
    def kinds(self, kind: str) -> list[dict]:
        return [e for e in items.events(project="p1") if e["kind"] == kind]

    def test_a_kill_after_the_first_write_of_a_stop_still_writes_its_event(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        self.tick(fake)
        ask = self.runner_asks()[0]
        rows.end_ask(ask["id"], "answer", "stop", "not worth it now", by="owner", via="page")
        with kill_after_first("stopped", "stopped"):
            self.tick(fake)
        self.tick(fake)
        self.tick(fake)
        self.assertEqual(self.project()["state"], "stopped")
        self.assertEqual(len(self.kinds("stopped")), 1)

    def test_a_kill_after_the_first_write_of_done_still_writes_one_event(self) -> None:
        fake = self.started([self.status_turn("done")])
        self.tick(fake)
        close = next(a for a in rows.live_asks(*rows.read_all()[:2]) if a["kind"] == "close" and a["by"] == "runner")
        rows.end_ask(close["id"], "answer", runner.CLOSE_KEY, by="owner", via="page")
        with kill_after_first("done", "done"):
            self.tick(fake)
        self.tick(fake)
        self.tick(fake)
        self.assertEqual(self.project()["state"], "done")
        self.assertEqual(len(self.kinds("done")), 1)

    def accepted_without_event(self) -> None:
        """The accept step wrote the project and the grant, then the runner died before the event."""
        ask_id = self.accept_item()
        ask = next(a for a in rows.read_all()[0] if a["id"] == ask_id)
        end = next(d for d in rows.read_all()[1] if d["ask_id"] == ask_id)
        status, body = items.accept(ask, end, self.cfg)
        self.assertEqual((status, body["state"]), (200, "start"), body)
        self.assertEqual(self.kinds("accepted"), [])

    def test_a_kill_after_the_accept_writes_its_event_at_the_next_tick(self) -> None:
        self.accepted_without_event()
        fake = FakeDriver(self.cfg, [self.status_turn("waiting")])
        self.tick(fake)
        self.tick(fake)
        found = self.kinds("accepted")
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["text"].startswith("Started in"), found[0])

    def test_a_project_that_ran_its_start_turn_is_not_told_of_its_start_again(self) -> None:
        self.accepted_without_event()
        rows.append(paths.turns(), {"turn_id": "t-old", "project": "p1", "purpose": "start", "started": rows.now()})
        rows.append(paths.turns(), {"turn_id": "t-old", "ended": rows.now(), "ok": False, "error": "old"})
        self.tick(FakeDriver(self.cfg, [self.status_turn("waiting")]))
        self.assertEqual(self.kinds("accepted"), [])


class FanOutBadPosts(TalkCase):
    def test_a_bad_posts_line_keeps_the_cursor_and_the_event_is_posted_after_repair(self) -> None:
        channel, _fake = self.channel_project()
        cursor = f"events:{channel.name}"
        runner._fan_out(self.cfg, channel)
        before = runner._cursor(cursor)
        sent = len(channel.sent)
        good = paths.posts().read_text(encoding="utf-8")
        paths.posts().write_text(good + "{not json\n", encoding="utf-8")
        items.add_event("", "p1", "step", "A step of the work is done.", items.AGENT, "step:9")
        runner._fan_out(self.cfg, channel)
        self.assertEqual(runner._cursor(cursor), before)
        self.assertEqual(len(channel.sent), sent)
        paths.posts().write_text(good, encoding="utf-8")
        runner._fan_out(self.cfg, channel)
        self.assertNotEqual(runner._cursor(cursor), before)
        self.assertTrue(any(text.startswith("A step of the work is done.") for _thread, text in channel.sent[sent:]),
                        channel.sent[sent:])
