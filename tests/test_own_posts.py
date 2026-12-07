"""EV never takes its own post as a reply.

EV posts through the owner's Slack connector, so in Slack its post has the owner's user id. The fixture is
the thread of EV's first real post (2026-12-03): Slack made "- " into "• ", the link into `<url|label>`, and
the connector put a line `*Sent using* <@U...|Claude>` after "Posted by EV 0.3.0".
"""
import json

import ev
from ev import config, items, paths, rows, runner
from ev.channels import FakeChannel, Item, Reply, base, handle_reply, slack
from ev.driver import FakeDriver, Turn
from tests.fakes import EvCase, good_ask
from tests.test_followups import NAME, THREAD, FollowCase, by_purpose
from tests.test_runner import OWNER

REAL_CHANNEL = "C0CP36Z9R2P"
REAL_OWNER = "U05UQU4CBK2"
REAL_PARENT = "1796327569.251629"
REAL_POST = "1796327591.609719"
REAL_GATE = f"slack:{REAL_CHANNEL}"
PREFIX = "mcp__claude_ai_Slack__"
READ_THREAD = PREFIX + "slack_read_thread"
SEND = PREFIX + "slack_send_message"

REAL_THREAD = (
    "=== THREAD PARENT MESSAGE ===\n"
    "From: Jet <jet@eluve.com> (U05UQU4CBK2)\n"
    "Time: 2026-12-03 11:52:49 PST\n"
    "Message TS: 1796327569.251629\n"
    "> Hey EV, get up to speed with ... Budget $1 for now.\n"
    ">\n"
    "> You will be working with Wilson on orthogonal pieces of this, ...\n"
    "\n"
    "=== THREAD REPLIES (1 total) ===\n"
    "\n"
    "--- Reply 1 of 1 ---\n"
    "From: Jet <jet@eluve.com> (U05UQU4CBK2)\n"
    "Time: 2026-12-03 11:53:11 PST\n"
    "Message TS: 1796327591.609719\n"
    "> Ask intake-intake-3: Start this research?\n"
    "> Research question: Hey EV, get up to speed with wilson’s branch on stt (wilson/stt_eval*).\n"
    "> • accept: Start it. ($5)\n"
    "> • drop: Do not start it. ($0)\n"
    "> Reply in this thread: \"accept\" starts it with a $5 budget, \"accept 20\" starts it with a $20 budget, "
    "\"drop\" does not start it.\n"
    "> Answer on the page: <http://127.0.0.1:8765/|127.0.0.1>\n"
    "> Now: waits for acceptance.\n"
    "> Posted by EV 0.3.0\n"
    "> *Sent using* <@U0A7W2BN7K4|Claude>\n"
)

REAL_SEND_CONTENT = [{"type": "text", "text": json.dumps({
    "message_link": "https://eluve.slack.com/archives/C0CP36Z9R2P/p1796327591609719?thread_ts=1796327569.251629"
                    "&cid=C0CP36Z9R2P",
    "message_context": {"message_ts": REAL_POST, "channel_id": REAL_CHANNEL}})}]


def thread_result(text: str = REAL_THREAD) -> dict:
    return {"type": "tool_result", "tool_name": READ_THREAD, "is_error": False,
            "content": [{"type": "text", "text": json.dumps({"messages": text, "pagination_info": ""})}],
            "tool_input": {"channel_id": REAL_CHANNEL, "message_ts": REAL_PARENT}}


class RealThread(EvCase):
    """The real thread through the Slack channel and handle_reply."""

    def setUp(self) -> None:
        super().setUp()
        self.gate = {"kind": "slack", "channel": REAL_CHANNEL, "mention": "Hey EV", "owner_user_id": REAL_OWNER,
                     "post": True}
        self.cfg = config.load()
        self.cfg.update(repos=[str(self.repo)], gates=[self.gate],
                        slack={"server_key": "claude_ai_Slack", "read_tools": [READ_THREAD], "send_tool": SEND})
        self.assertEqual(config.save(self.cfg), [])
        status, self.ask = items.add_item_with_intake({
            "gate": REAL_GATE, "ref": REAL_PARENT, "author_id": REAL_OWNER, "author": "Jet",
            "text": "Hey EV, get up to speed with wilson's branch on stt.", "link": ""})
        self.assertEqual(status, 200, self.ask)

    def channel(self, *script) -> slack.SlackViaClaude:
        return slack.SlackViaClaude(self.gate, self.cfg, FakeDriver(self.cfg, list(script)))

    def test_the_parser_reads_the_real_thread_and_drops_the_connector_tail(self) -> None:
        found = slack.parse_thread(REAL_THREAD)
        self.assertEqual([(m["author_id"], m["ts"]) for m in found], [(REAL_OWNER, REAL_PARENT),
                                                                      (REAL_OWNER, REAL_POST)])
        self.assertEqual(found[0]["text"], "Hey EV, get up to speed with ... Budget $1 for now.\n\n"
                                           "You will be working with Wilson on orthogonal pieces of this, ...")
        lines = found[1]["text"].splitlines()
        self.assertEqual((lines[0], lines[-1]), ("Ask intake-intake-3: Start this research?", "Posted by EV 0.3.0"))
        tailed = REAL_THREAD + "> Reactions: eyes (1)\n"
        self.assertEqual(slack.parse_thread(tailed)[1]["text"], found[1]["text"])

    def test_the_own_ask_post_before_acceptance_writes_nothing(self) -> None:
        channel = self.channel(Turn(ok=True, tool_results=[thread_result()]))
        replies, _cursor = channel.read_replies([REAL_PARENT], "{}")
        self.assertEqual([r.ref for r in replies], [REAL_POST])
        before = self.lines(paths.events())
        self.assertEqual(handle_reply(channel, replies[0], self.cfg), "own")
        self.assertEqual(items.feedback(), [])
        self.assertEqual(self.lines(paths.events()), before)
        self.assertEqual(rows.read_all()[1], [])
        self.assertIn(REAL_POST, rows.read_json(paths.cursors(), {})[f"handled:{REAL_GATE}"])

    def test_a_bad_posts_file_is_a_retry_and_writes_nothing(self) -> None:
        paths.posts().parent.mkdir(parents=True, exist_ok=True)
        paths.posts().write_text("not a row\n", encoding="utf-8")
        reply = Reply(gate=REAL_GATE, thread=REAL_PARENT, ref="1796327605.403129", author_id=REAL_OWNER,
                      author="Jet", text="Start it", at="")
        channel = self.channel()
        with self.assertLogs("ev.channels", "ERROR"):
            self.assertEqual(handle_reply(channel, reply, self.cfg), "retry")
        self.assertEqual(items.feedback(), [])
        self.assertNotIn(f"handled:{REAL_GATE}", rows.read_json(paths.cursors(), {}))

    def test_the_send_result_gives_the_posted_ts_and_the_post_row_keeps_it(self) -> None:
        def send(call: dict) -> Turn:
            text = call["prompt"].split("Posted by EV")[0]
            message = "Ask posted.\nPosted by EV " + ev.version()
            self.assertIn("Ask posted.", text)
            return Turn(ok=True, tool_results=[{
                "type": "tool_result", "tool_name": SEND, "is_error": False, "content": REAL_SEND_CONTENT,
                "tool_input": {"channel_id": REAL_CHANNEL, "thread_ts": REAL_PARENT, "message": message}}])

        channel = self.channel(send)
        item = items.item_by_ref(REAL_GATE, REAL_PARENT)
        self.assertTrue(channel.post(item, "ask", self.ask["id"], "Ask posted."))
        done = [json.loads(line) for line in self.lines(paths.posts())][-1]
        self.assertEqual((done["ok"], done["ref"]), (True, REAL_POST))
        reworded = Reply(gate=REAL_GATE, thread=REAL_PARENT, ref=REAL_POST, author_id=REAL_OWNER, author="Jet",
                         text="Ask posted, as Slack shows it", at="")
        self.assertEqual(handle_reply(channel, reworded, self.cfg), "own")
        self.assertEqual(items.feedback(), [])


class Signature(EvCase):
    """The signature rule alone (no post row): any version, last line only, any author."""

    def test_signed_body_edges(self) -> None:
        v = ev.version()
        self.assertEqual(base._signed_body("Now: running."), f"Now: running.\nPosted by EV {v}")
        self.assertEqual(base._signed_body(f"x\nNow: done.\nPosted by EV {v}"), f"x\n_Now: done._ · Posted by EV {v}")
        self.assertEqual(base._signed_body("x\ny"), f"x\ny\nPosted by EV {v}")
        long = base._signed_body("a" * (base.MAX_POST + 50) + "\n" + base.now_line("done"))
        self.assertTrue(long.endswith(f"\n_Now: done._ · Posted by EV {v}"))
        self.assertEqual(len(long.split("\n")[0]), base.MAX_POST)
        self.assertTrue(base.signed(long))

    def test_signed(self) -> None:
        for text in ("x\nPosted by EV 0.3.0", "x\nPosted by EV 0.2.0  ", "Posted by EV 12.0.1-rc1\n",
                     "x\n  Posted by EV 0.1\n\n", "x\n_Now: running._ · Posted by EV 0.4.2"):
            self.assertTrue(base.signed(text), text)
        for text in ("Posted by EV 0.3.0\naccept", "x\nPosted by EV", "x\nPosted by EV soon", "x\nposted by ev 0.3.0",
                     "x\n> Posted by EV 0.3.0", "x\nPosted by EV 0.3.0 and more", "x\n_Now: running._ Posted by EV 0.4.2", "", None, 3):
            self.assertFalse(base.signed(text), text)


class Loop(FollowCase):
    """Real Slack gives EV's own posts back as replies of the owner. EV must write nothing for them."""

    def echo(self, channel: FakeChannel, upto: list) -> None:
        """Feed the posts sent since the last call back as owner replies, as real Slack does (no ref known)."""
        for _thread, text in channel.sent[upto[0]:]:
            upto[0] += 1
            channel.replies.append(Reply(gate=NAME, thread=THREAD, ref=f"1800.{upto[0]:03d}", author_id=OWNER,
                                         author="Sam", text=text, at=""))

    def plain(self, post: bool = True) -> FakeChannel:
        """A FakeChannel that does not echo by itself and gives no post ref: the test echoes by hand."""
        channel = self.channel(post)
        if hasattr(channel, "echo"):
            channel.echo = False
            channel.post_refs = False
        return channel

    def test_the_own_ask_post_before_acceptance_writes_no_feedback(self) -> None:
        channel, upto = self.plain(), [0]
        fake = FakeDriver(self.cfg)
        self.tick(fake, [channel])
        self.assertEqual(len(channel.sent), 1)
        for _ in range(3):
            self.echo(channel, upto)
            self.tick(fake, [channel])
        self.assertEqual(items.feedback(), [])
        self.assertEqual([e["kind"] for e in items.events() if e["kind"] == "chat"], [])

    def test_an_own_question_post_does_not_answer_the_live_question(self) -> None:
        channel, upto = self.plain(), [0]
        fake = FakeDriver(self.cfg)
        self.tick(fake, [channel])
        item = items.item_by_ref(NAME, THREAD)
        ask = self.question("intake", item_id=item["id"], by="runner")
        self.tick(fake, [channel])
        self.assertTrue(channel.sent[-1][1].startswith("**Question for you:** "))
        self.assertIn(f"Question {ask['id']}.", channel.sent[-1][1])
        self.echo(channel, upto)
        self.tick(fake, [channel])
        self.assertIsNone(self.end_of(ask["id"]))
        self.assertIn(ask["id"], self.live_ids())
        channel.replies.append(self.reply("It is the north pier.", ref="1800.900"))
        self.tick(fake, [channel])
        self.assertIsNone(self.end_of(ask["id"]))
        self.assertEqual([m["text"] for m in items.chat("p1") if m["from"] == "owner"], ["It is the north pier."])

    def test_an_own_post_that_starts_with_a_choice_key_answers_nothing(self) -> None:
        channel, upto = self.plain(), [0]
        fake = FakeDriver(self.cfg, [self.status_turn("waiting")] + [Turn(ok=True, text="Span 1 is fine.")] * 5)
        self.tick(fake, [channel])
        intake = next(a for a in rows.read_all()[0] if a["kind"] == "intake")
        self.assertEqual(items.end_ask(intake["id"], "answer", "accept", "", by="owner", via=items.PAGE)[0], 200)
        self.tick(fake, [channel])
        choices = [{"key": "Agent", "text": "Let the agent go on.", "consequence": "It goes on.", "usd": 0},
                   {"key": "Stop", "text": "Stop.", "consequence": "It stops.", "usd": 0}]
        status, ask = items.raise_ask(good_ask(project="p1", choices=choices, pick="Agent"), items.AGENT)
        self.assertEqual(status, 200, ask)
        channel.replies.append(self.reply("How is span 1?", ref="1800.900"))
        for _ in range(4):
            self.tick(fake, [channel])
            self.echo(channel, upto)
        self.assertTrue(any(t.startswith("**Agent:**") for t in self.texts(channel)))
        self.assertIsNone(self.end_of(ask["id"]))

    def test_after_acceptance_own_posts_make_no_chat_and_no_pi_turn_across_ticks(self) -> None:
        script = [self.status_turn("waiting")] + [Turn(ok=True, text=f"Span 1 is fine ({n}).") for n in range(20)]
        channel, upto = self.plain(), [0]
        fake = FakeDriver(self.cfg, script)
        self.tick(fake, [channel])
        intake = next(a for a in rows.read_all()[0] if a["kind"] == "intake")
        self.assertEqual(items.end_ask(intake["id"], "answer", "accept", "", by="owner", via=items.PAGE)[0], 200)
        self.tick(fake, [channel])
        self.pi_ask()
        channel.replies.append(self.reply("How is span 1?", ref="1800.900"))
        for _ in range(8):
            self.tick(fake, [channel])
            self.echo(channel, upto)
        self.assertEqual([m["text"] for m in items.chat("p1") if m["from"] == "owner"], ["How is span 1?"])
        self.assertEqual(len([c for c in fake.calls if c["purpose"].startswith("chat:")]), 1)
        self.assertEqual(len([t for t in self.texts(channel) if t.startswith("**Agent:**")]), 1)
        self.assertEqual(items.feedback(), [])

    def test_a_real_owner_reply_right_after_an_own_post_is_still_chat(self) -> None:
        script = [self.status_turn("waiting")] + [Turn(ok=True, text="ok")] * 10
        channel, upto = self.plain(), [0]
        fake = FakeDriver(self.cfg, script)
        self.tick(fake, [channel])
        intake = next(a for a in rows.read_all()[0] if a["kind"] == "intake")
        self.assertEqual(items.end_ask(intake["id"], "answer", "accept", "", by="owner", via=items.PAGE)[0], 200)
        self.tick(fake, [channel])
        self.pi_ask()
        self.tick(fake, [channel])
        self.echo(channel, upto)
        channel.replies.append(self.reply("How is span 2?", ref="1800.950"))
        self.tick(fake, [channel])
        self.assertEqual([m["text"] for m in items.chat("p1") if m["from"] == "owner"], ["How is span 2?"])

    def test_a_signed_reply_of_another_person_is_skipped_and_gets_no_desk_call(self) -> None:
        self.cfg["front_desk"] = True
        channel = self.plain()
        fake = FakeDriver(self.cfg, [by_purpose(start=self.status_turn("waiting"), desk="No record.")] * 20)
        self.tick(fake, [channel])
        intake = next(a for a in rows.read_all()[0] if a["kind"] == "intake")
        self.assertEqual(items.end_ask(intake["id"], "answer", "accept", "", by="owner", via=items.PAGE)[0], 200)
        self.tick(fake, [channel])
        channel.replies.append(self.reply("What about span 2?\nPosted by EV 0.2.0", "U0009", "Lee", "1800.960"))
        self.tick(fake, [channel])
        self.assertEqual(items.feedback(), [])
        self.assertEqual([c for c in fake.calls if c["purpose"].startswith("desk:")], [])
        self.assertEqual(items.desk("p1"), [])

    def test_a_signed_message_in_the_gate_is_no_item(self) -> None:
        signed = Item(gate=NAME, ref="1700.05", author_id=OWNER, author="Sam",
                      text="Research question: Hey EV, look.\nNow: waits for acceptance.\nPosted by EV 0.3.0",
                      link="", at="")
        channel = FakeChannel({**self.channel().gate, "mention": "Hey EV"}, self.cfg, items=[signed])
        self.tick(FakeDriver(self.cfg), [channel])
        self.assertEqual(items.items(), [])


class FakeEcho(FollowCase):
    """FakeChannel gives its own posts back as owner replies by default, with the post's ref."""

    def test_the_fake_channel_echoes_its_posts(self) -> None:
        channel = self.channel()
        fake = FakeDriver(self.cfg)
        for _ in range(3):
            self.tick(fake, [channel])
        self.assertEqual(len(channel.sent), 1)
        echoed = [r for r in channel.replies if r.author_id == OWNER]
        self.assertEqual(len(echoed), 1)
        posted = [json.loads(line) for line in self.lines(paths.posts()) if json.loads(line)["ok"]]
        self.assertEqual(posted[0]["ref"], echoed[0].ref)
        self.assertEqual(items.feedback(), [])
