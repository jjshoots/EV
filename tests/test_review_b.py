"""Review fixes B: an owner reply after `ev pi begin` is chat, one bad thread does not stop a replies read, and a
reply handled twice (a kill before its handled mark) writes one chat row."""
import json

from ev import items, paths, rows
from ev.channels import handle_reply, slack
from ev.driver import FakeDriver, Turn
from tests.test_channels import PARENT_TS, READ_THREAD, THREAD_TEXT, ChannelCase, result
from tests.test_followups import NAME
from tests.test_talk import TalkCase

OTHER_TS = "1767640000.000100"


class OwnerReplyAfterBegin(TalkCase):
    def test_an_owner_reply_between_begin_and_the_start_reaches_the_agent(self) -> None:
        channel, _fake = self.talking()
        intake = self.project()["ask_id"]
        status, _row = items.end_ask(intake, "answer", "accept", "The agent read the owner's reply 1700.30 as the go.",
                                     by="agent", via=NAME, extra={"budget_usd": 1, "repo": str(self.repo),
                                                                  "title": "Bridge loads"}, reply_ref="1700.30")
        self.assertEqual(status, 200)
        self.assertEqual(self.project()["state"], items.TALK)
        reply = self.owner_reply("Also check the south pier.", "1700.31")
        self.assertEqual(handle_reply(channel, reply, self.cfg), "chat")
        self.assertEqual([(m["text"], m["ref"]) for m in items.chat("p1") if m["from"] == "owner"], [("Also check the south pier.", "1700.31")])
        self.assertEqual(items.feedback(), [])

    def test_after_a_drop_an_owner_reply_is_still_feedback(self) -> None:
        channel, _fake = self.talking()
        self.assertEqual(items.end_ask(self.project()["ask_id"], "answer", "drop", "", by="owner",
                                       via=items.PAGE)[0], 200)
        self.assertEqual(handle_reply(channel, self.owner_reply("Hello?", "1700.31"), self.cfg), "feedback")
        self.assertEqual([m for m in items.chat("p1") if m["from"] == "owner"], [])


class OneChatRowPerReply(TalkCase):
    def test_a_reply_handled_again_after_a_kill_writes_one_chat_row(self) -> None:
        channel, _fake = self.talking()
        before = rows.read_json(paths.cursors(), {})
        reply = self.owner_reply("Look at span 2 too.", "1700.30")
        self.assertEqual(handle_reply(channel, reply, self.cfg), "chat")
        rows.write_json(paths.cursors(), before)  # killed before the handled mark was written
        self.assertEqual(handle_reply(channel, reply, self.cfg), "chat")
        self.assertEqual([m["ref"] for m in items.chat("p1") if m["from"] == "owner"], ["1700.30"])

    def test_add_chat_with_the_same_via_and_ref_returns_the_first_row(self) -> None:
        self.talking()
        first = items.add_chat("p1", "owner", "Hello.", via=NAME, ref="1700.40")
        again = items.add_chat("p1", "owner", "Hello.", via=NAME, ref="1700.40")
        self.assertEqual(again["id"], first["id"])
        other = items.add_chat("p1", "owner", "Hello.", via=items.PAGE, ref="1700.40")
        self.assertNotEqual(other["id"], first["id"])
        self.assertEqual(len([m for m in items.chat("p1") if m["from"] == "owner"]), 2)


class OneBadThread(ChannelCase):
    def test_a_bad_thread_keeps_its_mark_and_a_good_thread_is_read(self) -> None:
        good = THREAD_TEXT.replace(PARENT_TS, OTHER_TS)
        turn = Turn(ok=True, tool_results=[result(READ_THREAD, "RAW:{}", message_ts=PARENT_TS),
                                           result(READ_THREAD, good, message_ts=OTHER_TS)])
        channel = slack.SlackViaClaude(self.gate, self.cfg, FakeDriver(self.cfg, [turn]))
        start = json.dumps({PARENT_TS: "1767633011.000200"})
        with self.assertLogs("ev.slack", "ERROR") as logs:
            found, cursor = channel.read_replies([PARENT_TS, OTHER_TS], start)
        self.assertTrue(any(PARENT_TS in line for line in logs.output))
        self.assertEqual([(r.thread, r.ref) for r in found],
                         [(OTHER_TS, "1767634200.000300"), (OTHER_TS, "1767636000.000400")])
        self.assertEqual(json.loads(cursor), {PARENT_TS: "1767633011.000200", OTHER_TS: "1767636000.000400",
                                              "_next": 0})
