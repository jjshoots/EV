"""Who may steer from a thread.

Owner rulings 2026-12-03 (verbatim): "Anyone can ask about research, but only owner can steer it" and "Main
agent handles all of it." Only the owner's replies reach the main agent; nobody's reply answers an ask by
itself; `channel_answerers` is gone.
"""
from ev import config, items, runner
from ev.channels import FakeChannel, handle_reply
from ev.driver import FakeDriver
from tests.test_followups import NAME, THREAD, FollowCase, by_purpose


class Steer(FollowCase):
    def started(self) -> tuple[FakeChannel, FakeDriver]:
        channel = self.channel(post=True)
        fake = FakeDriver(self.cfg, [by_purpose(start=self.status_turn("waiting"), records="No record.")] * 40)
        self.tick(fake, [channel])
        return channel, fake

    def test_channel_answerers_is_no_field_any_more(self) -> None:
        self.assertNotIn("channel_answerers", config.DEFAULTS)
        self.assertIn("channel_answerers: not a known config field.",
                      config.validate({**config.load(), "channel_answerers": "everyone"}))

    def test_another_persons_accept_starts_nothing_and_reaches_no_agent(self) -> None:
        channel, fake = self.started()
        channel.replies.append(self.reply("accept 20", "U0009", "Lee", "1700.40"))
        channel.replies.append(self.reply("drop", "U0009", "Lee", "1700.41"))
        for _ in range(3):
            self.tick(fake, [channel])
        item = items.item_by_ref(NAME, THREAD)
        self.assertIsNone(self.end_of(item["ask_id"]))
        self.assertEqual(items.projects(), {})
        self.assertEqual([f["text"] for f in items.feedback()], ["accept 20", "drop"])
        self.assertEqual(fake.calls, [])

    def test_another_persons_reply_does_not_answer_a_live_question(self) -> None:
        channel, fake = self.channel_project()
        ask = self.question()
        self.assertEqual(handle_reply(channel, self.reply("North, I think.", "U0009", "Lee", "1700.50"), self.cfg),
                         "feedback")
        self.assertIsNone(self.end_of(ask["id"]))

    def test_a_question_of_another_person_while_a_question_is_live_gets_the_records_helper(self) -> None:
        start = self.status_turn("waiting")
        channel, fake = self.channel_project(script=[by_purpose(start=start, records="No record.")] * 40)
        ask = self.question()
        channel.replies.append(self.reply("What did you find so far?", "U0009", "Lee", "1700.52"))
        self.tick(fake, [channel])
        self.assertIsNone(self.end_of(ask["id"]))
        self.assertEqual(len([c for c in fake.calls if c["purpose"].startswith(runner.RECORDS_PURPOSE)]), 1)
