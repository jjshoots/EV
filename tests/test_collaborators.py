"""Collaborators, the front desk before the start, messages for another person, and the close (design section 21).

Owner rulings 2026-12-03 (verbatim): "Option 1" (a collaborator per project, named by the owner in the thread),
"Collaborators can add more collaborators". Earlier rulings still in force: "Anyone can ask about research, but only
owner can steer it" (for people who are not collaborators), "Main agent handles all of it". FakeDriver and
FakeChannel only. Each test uses a temp EV_HOME.
"""
import io
import json
import time
from contextlib import redirect_stdout
from unittest import mock

from ev import asks, cli, desk, guard, items, paths, rows, runner, server, spend
from ev.driver import FakeDriver, Turn
from tests.test_desk import OTHER, DeskCase, run_desk
from tests.test_followups import NAME, THREAD, by_purpose
from tests.test_runner import OWNER, RunnerCase
from tests.test_talk import TalkCase, run_ev

WILSON = "U08PE0KQJKX"
MALA = "U0MALA1"


def direction_ask(project: str = "p1") -> dict:
    """A valid `direction` ask of the PI."""
    ask = asks.runner_ask(project, "stopped", "Which gauge first?", "Two gauges are open.")
    ask.update({"kind": "direction", "by": "pi", "level": "planned",
                "choices": [{"key": "north", "text": "North.", "consequence": "North first.", "usd": 0},
                            {"key": "south", "text": "South.", "consequence": "South first.", "usd": 0}]})
    return ask


class CollabTalk(TalkCase):
    """Before the start: the owner names a collaborator; the talk agent records it."""

    def grant(self, text: str = f"<@{WILSON}> can steer this", user: str = WILSON, ref: str = "1700.40"):
        channel, fake = self.talking([self.agent("pi", "collaborator", "add", user, "--reply", ref,
                                                 text="Wilson can steer this now.")] + [Turn(ok=True, text="ok")] * 5)
        channel.replies.append(self.owner_reply(text, ref))
        self.tick(fake, [channel])
        return channel, fake

    def test_the_owner_names_a_collaborator_and_the_agents_reply_tells_the_thread(self) -> None:
        # Owner ruling 2026-12-09: no code-built notice beside the agent's reply that says the same. The event
        # is still written (the page shows it); the thread gets the agent's reply only.
        channel, fake = self.grant()
        self.assertEqual(self.ran[0][0], 0, self.ran)
        self.assertEqual(items.collaborators(self.project()), [WILSON])
        line, = [e["text"] for e in items.events() if e["kind"] == "collaborator"]
        self.assertTrue(line.startswith(f"Slack user {WILSON} can now steer project p1. The owner keeps"))
        self.tick(fake, [channel])
        self.assertEqual([t for t in self.texts(channel) if "can now steer project p1" in t], [])
        self.assertEqual(len([t for t in self.texts(channel) if "Wilson can steer this now." in t]), 1)

    def test_a_grant_whose_message_does_not_mention_the_person_is_refused(self) -> None:
        self.grant(text="Wilson can steer this")
        code, _out, err = self.ran[0]
        self.assertEqual(code, 1)
        self.assertIn("does not mention", err)
        self.assertEqual(items.collaborators(self.project()), [])

    def test_a_user_id_that_is_not_a_slack_id_is_refused(self) -> None:
        self.grant(user="wilson")
        self.assertEqual(self.ran[0][0], 1)
        self.assertIn("is not a Slack user id", self.ran[0][2])

    def test_a_collaborators_reply_reaches_the_talk_agent_marked_with_their_name(self) -> None:
        channel, fake = self.grant()
        channel.replies.append(self.owner_reply("Which gauges do you read?", "1700.41", author=WILSON))
        self.tick(fake, [channel])
        call = fake.calls[-1]
        self.assertIn("Which gauges do you read?", call["prompt"])
        self.assertIn(f'"from": "collaborator Lee ({WILSON})"', call["prompt"])
        message, = [m for m in items.chat("p1") if m["from"] == "collaborator"]
        self.assertEqual((message["author_id"], message["ref"]), (WILSON, "1700.41"))

    def test_a_collaborator_cannot_start_the_request(self) -> None:
        self.grant()
        ref = f"{time.time() + 1:.6f}"
        items.add_chat("p1", "collaborator", "Go, start it.", via=NAME, ref=ref, author_id=WILSON, author="Lee")
        code, _out, err = self.as_agent("pi", "begin", "--repo", "repo", "--budget", "1", "--title", "T",
                                        "--reply", ref)
        self.assertEqual(code, 1)
        self.assertIn("only the owner can answer", err)
        self.assertEqual(self.project()["state"], "talk")

    def test_a_collaborator_cannot_drop_the_request(self) -> None:
        self.grant()
        ref = f"{time.time() + 1:.6f}"
        items.add_chat("p1", "collaborator", "Drop it.", via=NAME, ref=ref, author_id=WILSON, author="Lee")
        code, _out, err = self.as_agent("pi", "answer", "--ask", self.project()["ask_id"], "--key", "drop",
                                        "--reply", ref)
        self.assertEqual(code, 1)
        self.assertIn("only the owner", err)


class Grants(TalkCase):
    """items.change_collaborator: who may add, who may remove, and on which project."""

    def setUp(self) -> None:
        super().setUp()
        self.talking([Turn(ok=True, text="ok")] * 5)

    def owner_says(self, text: str) -> str:
        return self.said(text)

    def collaborator_says(self, text: str, who: str = WILSON) -> str:
        ref = f"{time.time() + 1:.6f}"
        items.add_chat("p1", "collaborator", text, via=NAME, ref=ref, author_id=who, author="Lee")
        return ref

    def test_a_collaborator_may_add_another_collaborator(self) -> None:
        items.change_collaborator("p1", "add", WILSON, self.owner_says(f"<@{WILSON}> steers this"))
        status, body = items.change_collaborator("p1", "add", MALA, self.collaborator_says(f"<@{MALA}> joins us"))
        self.assertEqual(status, 200, body)
        self.assertEqual(items.collaborators(self.project()), [WILSON, MALA])

    def test_only_the_owner_may_remove_a_collaborator(self) -> None:
        items.change_collaborator("p1", "add", WILSON, self.owner_says(f"<@{WILSON}> steers this"))
        items.change_collaborator("p1", "add", MALA, self.owner_says(f"<@{MALA}> too"))
        status, body = items.change_collaborator("p1", "remove", MALA, self.collaborator_says(f"<@{MALA}> is out"))
        self.assertEqual(status, 403, body)
        self.assertIn("only the owner can remove", body["error"])
        status, body = items.change_collaborator("p1", "remove", MALA, self.owner_says(f"<@{MALA}> is out"))
        self.assertEqual((status, body["changed"]), (200, True))
        self.assertEqual(items.collaborators(self.project()), [WILSON])
        self.assertIn("can no longer steer project p1", [e["text"] for e in items.events()][-1])

    def test_a_person_who_is_no_collaborator_cannot_add(self) -> None:
        status, body = items.change_collaborator("p1", "add", MALA, self.collaborator_says(f"<@{MALA}> joins",
                                                                                            who="U0STRANGER"))
        self.assertEqual(status, 403, body)
        self.assertEqual(items.collaborators(self.project()), [])

    def test_an_unknown_ref_is_refused(self) -> None:
        status, body = items.change_collaborator("p1", "add", WILSON, "1999.9")
        self.assertEqual(status, 400, body)
        self.assertIn("is not a message in this project's thread", body["error"])

    def test_a_closed_project_takes_no_change(self) -> None:
        ref = self.owner_says(f"<@{WILSON}> steers this")
        items.set_project("p1", state="done")
        status, body = items.change_collaborator("p1", "add", WILSON, ref)
        self.assertEqual(status, 409, body)

    def test_a_second_add_changes_nothing_and_writes_no_event(self) -> None:
        ref = self.owner_says(f"<@{WILSON}> steers this")
        items.change_collaborator("p1", "add", WILSON, ref)
        count = len(items.events())
        status, body = items.change_collaborator("p1", "add", WILSON, self.owner_says(f"<@{WILSON}> again"))
        self.assertEqual((status, body["changed"]), (200, False))
        self.assertEqual(len(items.events()), count)

    def test_a_row_written_before_0_4_2_has_no_collaborators_and_loads(self) -> None:
        row = {k: v for k, v in self.project().items() if k != "collaborators"}
        rows.append(paths.projects(), row)
        self.assertEqual(items.collaborators(items.projects()["p1"]), [])
        self.assertEqual(items.collaborators(None), [])
        self.assertEqual(items.collaborators({"collaborators": "U1"}), [])

    def test_the_name_in_the_line_is_the_name_ev_saw(self) -> None:
        items.add_feedback(WILSON, "Wilson Wongso", "hello", NAME, project="p1", ref="1700.77")
        status, body = items.change_collaborator("p1", "add", WILSON, self.owner_says(f"<@{WILSON}> steers"))
        self.assertEqual(status, 200, body)
        self.assertTrue(body["line"].startswith("Wilson Wongso can now steer project p1."))


class CollabAnswers(TalkCase):
    """After the start: a collaborator answers a direction ask; the owner's asks stay the owner's."""

    def setUp(self) -> None:
        super().setUp()
        self.talking([Turn(ok=True, text="ok")] * 5)
        items.change_collaborator("p1", "add", WILSON, self.said(f"<@{WILSON}> steers this"))

    def collab_ref(self, text: str = "North first.") -> str:
        ref = f"{time.time() + 1:.6f}"
        items.add_chat("p1", "collaborator", text, via=NAME, ref=ref, author_id=WILSON, author="Lee")
        return ref

    def raised(self, ask: dict) -> dict:
        items.set_project("p1", state="run")
        status, row = asks.add(ask)
        self.assertEqual(status, 200, row)
        return row

    def test_a_collaborator_answers_a_direction_ask(self) -> None:
        ask = self.raised(direction_ask())
        ref = self.collab_ref()
        code, _out, err = self.as_agent("pi", "answer", "--ask", ask["id"], "--key", "north", "--reply", ref)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.end_of(ask["id"])["key"], "north")

    def test_a_collaborator_cannot_answer_a_budget_or_stopped_ask(self) -> None:
        for kind in ("budget", "stopped"):
            ask = asks.runner_ask("p1", "stopped", f"Spend more, {kind}?", "The budget is spent.")
            ask["kind"] = kind
            row = self.raised(ask)
            code, _out, err = self.as_agent("pi", "answer", "--ask", row["id"], "--key", "continue", "--reply",
                                            self.collab_ref("Continue."))
            self.assertEqual(code, 1, kind)
            self.assertIn("only the owner can answer", err)
            self.assertIsNone(self.end_of(row["id"]))

    def test_a_collaborator_cannot_grant_500_with_no_cap(self) -> None:
        ask = asks.runner_ask("p1", "stopped", "Spend more?", "The budget is spent.")
        ask["kind"] = "budget"
        row = self.raised(ask)
        code, _out, err = self.as_agent("pi", "answer", "--ask", row["id"], "--key", "continue", "--reply",
                                        self.collab_ref("Take 500."), "--budget", "500")
        self.assertEqual(code, 1, err)
        self.assertIn("only the owner can answer", err)
        self.assertIsNone(self.end_of(row["id"]))
        self.assertEqual([r for r in rows.read_rows(paths.spend(), spend.SPEND_NEED)[0]
                          if r["type"] == "grant" and r["usd"] == 500], [])

    def test_a_removed_collaborators_reply_answers_nothing(self) -> None:
        ask = self.raised(direction_ask())
        ref = self.collab_ref()
        items.change_collaborator("p1", "remove", WILSON, self.said(f"<@{WILSON}> is out"))
        code, _out, err = self.as_agent("pi", "answer", "--ask", ask["id"], "--key", "north", "--reply", ref)
        self.assertEqual(code, 1)
        self.assertIn("no longer a collaborator", err)

    def test_the_pi_may_reply_to_a_collaborators_message(self) -> None:
        items.set_project("p1", state="run")
        ref = self.collab_ref("What is next?")
        message = next(m for m in items.chat("p1") if m.get("ref") == ref)
        code, _out, err = self.as_agent("pi", "reply", "--chat", message["id"], "--text", "The south gauge.")
        self.assertEqual(code, 0, err)


class CollabDesk(DeskCase):
    """A running project: a collaborator's steer goes through the desk to the PI; others' never."""

    def setUp(self) -> None:
        super().setUp()
        self.channel_project(script=[by_purpose(start=self.status_turn("waiting"))] * 10)
        self.row = runner._desk_session("p1")
        items.add_desk("p1", NAME, "1800.1", OWNER, "Sam", True, f"<@{WILSON}> can steer this")
        items.add_desk("p1", NAME, "1800.2", WILSON, "Wilson", False, "Read the south gauge first.")

    def as_desk(self, *argv: str):
        env = {"EV_PROJECT": "p1", "EV_DESK_TOKEN": self.row["desk_token"]}
        return run_desk({"opts": mock.Mock(env=env)}, *argv)

    def test_the_desk_records_the_grant_and_then_forwards_the_collaborators_steer(self) -> None:
        self.assertEqual(self.as_desk("desk", "forward", "--reply", "1800.2")[0], 1)
        code, _out, err = self.as_desk("desk", "collaborator", "add", WILSON, "--reply", "1800.1")
        self.assertEqual(code, 0, err)
        code, _out, err = self.as_desk("desk", "forward", "--reply", "1800.2")
        self.assertEqual(code, 0, err)
        message, = [m for m in items.chat("p1") if m["from"] == "collaborator"]
        self.assertEqual((message["text"], message["author_id"], message["state"]),
                         ("Read the south gauge first.", WILSON, "queued"))
        self.assertIn(f'"from": "collaborator Wilson ({WILSON})"', runner.chat_prompt("p1", [message]))

    def test_a_collaborator_cannot_remove_through_the_desk(self) -> None:
        self.as_desk("desk", "collaborator", "add", WILSON, "--reply", "1800.1")
        items.add_desk("p1", NAME, "1800.3", WILSON, "Wilson", False, f"<@{WILSON}> leaves")
        code, _out, err = self.as_desk("desk", "collaborator", "remove", WILSON, "--reply", "1800.3")
        self.assertEqual(code, 1)
        self.assertIn("only the owner can remove", err)
        self.assertEqual(items.collaborators(items.projects()["p1"]), [WILSON])

    def test_the_desk_skip_posts_nothing(self) -> None:
        channel, fake = self.channel(), None
        self.assertEqual(self.as_desk("desk", "skip", "--reply", "1800.2")[0], 0)
        self.assertEqual(next(m for m in items.desk("p1") if m["ref"] == "1800.2")["state"], "skipped")
        code, _out, err = self.as_desk("desk", "skip", "--reply", "1800.2")
        self.assertEqual(code, 1)
        self.assertIn("already skipped", err)
        del channel, fake

    def test_the_status_and_the_page_show_the_collaborators(self) -> None:
        self.as_desk("desk", "collaborator", "add", WILSON, "--reply", "1800.1")
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(["status"])
        self.assertIn(f"collaborators of p1: Wilson ({WILSON})", out.getvalue())
        entry = next(p for p in server.current_state()["projects"] if p["id"] == "p1")
        self.assertEqual(entry["collaborators"], [{"id": WILSON, "name": "Wilson"}])


class DeskFlow(DeskCase):
    """The desk's skip outcome in a tick, and the desk before the start."""

    def skipper(self, ref: str):
        def turn(call: dict) -> Turn:
            self.ran.append(run_desk(call, "desk", "skip", "--reply", ref))
            return Turn(ok=True, text="Not for me.")
        return turn

    def test_a_message_for_another_person_gets_no_post(self) -> None:
        channel, fake = self.running(desk=self.skipper("1700.60"))
        before = len(channel.sent)
        self.say(channel, f"<@{OTHER}> can you check the gauge log?", "1700.60")
        self.tick(fake, [channel])
        self.assertEqual(self.ran[0][0], 0, self.ran)
        self.assertEqual(channel.sent[before:], [])

    def test_before_the_start_another_persons_question_gets_the_desk(self) -> None:
        from ev.channels import FakeChannel, Item
        from tests.test_runner import GATE
        from tests.test_talk import REQUEST
        channel = FakeChannel({**GATE, "post": True}, self.cfg,
                              items=[Item(gate=NAME, ref=THREAD, author_id=OWNER, author="Sam", text=REQUEST,
                                          link="", at="")])
        fake = FakeDriver(self.cfg, [by_purpose(desk="It waits for the owner's go.")] * 5)
        self.tick(fake, [channel])
        self.say(channel, "What should I do?", "1700.61", OTHER)
        self.tick(fake, [channel])
        calls = self.desk_calls(fake)
        self.assertEqual(len(calls), 1)
        self.assertIn("has not started", calls[0]["prompt"])
        self.assertTrue(any(t.startswith(f"{desk.LABEL}\nIt waits") for t in self.texts(channel)))
        talk = [c for c in fake.calls if not c["purpose"].startswith(desk.PURPOSE)]
        self.assertFalse(any("What should I do?" in c["prompt"] for c in talk))

    def test_the_desk_records_hold_the_thread_and_related_projects(self) -> None:
        channel, fake = self.running(desk="ok")
        self.say(channel, "What did you find?", "1700.62", OTHER)
        self.tick(fake, [channel])
        items.add_finding("p1", "The tide is late.", "moderate", "notes/t.md:1", "pi")
        record = desk.records("p1")
        texts = [entry["text"] for entry in record["thread"]]
        self.assertIn("What did you find?", texts)
        self.assertTrue(any(t.startswith(desk.LABEL) for t in texts))
        self.assertFalse(any("Posted by EV" in t for t in texts))
        self.assertEqual(record["related_projects"], [])
        # A later project whose request names p1 sees p1's findings.
        status, ask = items.add_item_with_intake({"gate": "manual", "ref": "", "author_id": OWNER, "author": "Sam",
                                                  "text": "Reopen P1 and say what is next.", "link": ""})
        self.assertEqual(status, 200, ask)
        rows.end_ask(ask["id"], "answer", "accept", "", by="owner", via="page")
        self.tick(fake, [channel])
        related, = desk.records("p2")["related_projects"]
        self.assertEqual((related["project"], related["findings"][0]["claim"]), ("p1", "The tide is late."))

    def test_the_snapshot_copies_the_pis_other_notes(self) -> None:
        self.running(desk="ok")
        paths.handoff_dir("p1").mkdir(parents=True, exist_ok=True)
        (paths.handoff_dir("p1") / "for_wilson.md").write_text("Decisions for Wilson.")
        desk.snapshot("p1")
        self.assertEqual((paths.desk_dir("p1") / "records" / "notes" / "for_wilson.md").read_text(),
                         "Decisions for Wilson.")


class Skip(TalkCase):
    def test_the_talk_agent_skips_a_message_for_another_person_and_nothing_is_posted(self) -> None:
        channel, fake = self.talking([self.agent("pi", "skip", "--reply", "1700.70", text="(for Wilson)")])
        before = len(channel.sent)
        channel.replies.append(self.owner_reply(f"<@{WILSON}>", "1700.70"))
        self.tick(fake, [channel])
        self.assertEqual(self.ran[0][0], 0, self.ran)
        self.assertEqual(channel.sent[before:], [])
        self.assertEqual([m["state"] for m in items.chat("p1") if m["from"] == "owner"], ["answered"])

    def test_skip_of_an_unknown_ref_is_refused(self) -> None:
        self.talking()
        code, _out, err = self.as_agent("pi", "skip", "--reply", "1999.1")
        self.assertEqual(code, 1)
        self.assertIn("is not a thread message", err)


class Guards(RunnerCase):
    def test_talk_and_desk_allow_the_collaborator_and_skip_commands_only_in_their_own_shape(self) -> None:
        self.assertEqual(guard.talk_refusal(f"ev pi collaborator add {WILSON} --reply 1700.1"), "")
        self.assertEqual(guard.talk_refusal("ev pi skip --reply 1700.1"), "")
        self.assertNotEqual(guard.talk_refusal(f"ev pi collaborator add <@{WILSON}> --reply 1"), "")
        self.assertNotEqual(guard.talk_refusal("ev pi finding --text x"), "")
        allowed = {"tool_name": "Bash", "tool_input": {"command": f"ev desk collaborator add {WILSON} --reply 1"}}
        self.assertEqual(guard.desk_refusal(allowed, [], []), "")
        skip = {"tool_name": "Bash", "tool_input": {"command": "ev desk skip --reply 1"}}
        self.assertEqual(guard.desk_refusal(skip, [], []), "")
        other = {"tool_name": "Bash", "tool_input": {"command": "ev pi collaborator add U1 --reply 1"}}
        self.assertNotEqual(guard.desk_refusal(other, [], []), "")


class Close(RunnerCase):
    """Bug 5a/5d, on the 0.4.4 close contract: a PI that says done raises the close ask, even with a live stopped
    ask; the owner's close_project answer closes the project and ends its asks."""

    def test_done_raises_the_close_ask_over_a_live_stopped_ask_and_the_owners_close_ends_both(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        self.tick(fake)
        stopped = self.runner_asks(live_only=True)
        self.assertEqual(len(stopped), 1)
        self.write_status("p1", state="done", step_boundary=False, next="closed by the owner")
        self.tick(fake)
        self.assertEqual(self.project()["state"], "run")
        close, = self.runner_asks(kind="close", live_only=True)
        self.assertEqual(len(self.runner_asks(live_only=True)), 1)
        self.assertEqual(items.end_ask(close["id"], "answer", runner.CLOSE_KEY, by="owner", via=items.PAGE)[0], 200)
        self.tick(fake)
        self.assertEqual(self.project()["state"], "done")
        self.assertEqual(self.runner_asks(live_only=True), [])
        self.assertEqual(self.runner_asks(kind="close", live_only=True), [])
        self.assertEqual(items.now_state(project="p1"), "done")

    def test_a_chat_turn_that_writes_done_raises_the_close_ask_before_its_reply_is_posted(self) -> None:
        from ev.channels import FakeChannel
        from tests.test_runner import GATE, channel_item
        channel = FakeChannel({**GATE, "post": True}, self.cfg, items=[channel_item(1)])
        fake = FakeDriver(self.cfg, [self.status_turn("working"), self.status_turn("done", text="I closed it.")])
        self.tick(fake, [channel])
        intake = next(a for a in rows.read_all()[0] if a["kind"] == "intake")
        items.end_ask(intake["id"], "answer", "accept", "", by="owner", via=items.PAGE)
        self.tick(fake, [channel])
        items.add_chat("p1", "owner", "Close this project.", via=items.PAGE)
        for _ in range(3):
            self.tick(fake, [channel])
        self.assertEqual(self.project()["state"], "run")
        close, = self.runner_asks(kind="close", live_only=True)
        found = items.events(project="p1")
        asked = next(e["id"] for e in found if e["kind"] == "ask" and e["ref"] == close["id"])
        reply = max(e["id"] for e in found if e["kind"] == "chat")
        self.assertLess(asked, reply)

    def test_a_stop_answer_ends_the_projects_other_asks(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        self.tick(fake)
        pi = self.pi_ask()
        stopped, = self.runner_asks(live_only=True)
        items.end_ask(stopped["id"], "answer", "stop", "no more is needed", by="owner", via=items.PAGE)
        self.tick(fake)
        self.assertEqual(self.project()["state"], "stopped")
        self.assertEqual(self.end_of_ask(pi["id"])["end"], "withdrawn")

    def end_of_ask(self, ask_id: str) -> dict:
        return next(d for d in rows.read_all()[1] if d["ask_id"] == ask_id)


class Steps(RunnerCase):
    """Bug 5b: no "A loop step closed." with nothing to show."""

    def boundary(self, finding: bool):
        def turn(call: dict) -> Turn:
            self.write_status("p1", state="working", step_boundary=True, next="next")
            if finding:
                items.add_finding("p1", "The tide is late.", "moderate", "notes/t.md:1", "pi")
            return Turn(ok=True, text="ok")
        return turn

    def test_a_step_with_no_finding_writes_no_step_event(self) -> None:
        fake = self.started([self.boundary(False)] * 3)
        for _ in range(2):
            self.tick(fake)
        self.assertNotIn("step", [e["kind"] for e in items.events()])

    def test_a_step_with_a_finding_writes_one(self) -> None:
        fake = self.started([self.boundary(True)] + [self.status_turn("waiting")] * 3)
        self.tick(fake)
        self.assertEqual([e["kind"] for e in items.events()].count("step"), 1)


class Waiting(RunnerCase):
    """Bug 5c: no "waits but has no open ask" while a steering message waits for the PI."""

    def test_a_queued_desk_message_of_the_owner_holds_the_ask_back(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        items.set_project("p1", gate=NAME)
        items.add_desk("p1", NAME, "1800.5", OWNER, "Sam", True, "Stop, I meant something else.")
        self.tick(fake)
        self.assertEqual(self.runner_asks(), [])
        items.set_desk("p1", items.desk("p1")[0]["id"], "answered")
        self.tick(fake)
        self.assertEqual(len(self.runner_asks()), 1)

    def test_a_delivered_unanswered_chat_holds_the_ask_back(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        message = items.add_chat("p1", "owner", "Explain it to Wilson.", via=items.PAGE)
        items.set_chat("p1", message["id"], "delivered")
        self.tick(fake)
        self.assertEqual(self.runner_asks(), [])

    def test_an_old_delivered_chat_does_not_hold_it_back_for_ever(self) -> None:
        fake = self.started([self.status_turn("waiting")])
        message = items.add_chat("p1", "owner", "Explain it to Wilson.", via=items.PAGE)
        items.set_chat("p1", message["id"], "delivered")
        with mock.patch.object(runner, "PENDING_SECONDS", -1):
            self.tick(fake)
        self.assertEqual(len(self.runner_asks()), 1)


class Prompts(RunnerCase):
    def test_the_prompts_say_the_rules_the_code_holds(self) -> None:
        talk = (runner.PROMPTS / "talk.md").read_text()
        self.assertIn("A message about another person is not a go", talk)
        self.assertIn("ev pi collaborator add|remove", talk)
        self.assertIn("ev pi skip --reply", talk)
        desk_md = (runner.PROMPTS / "desk.md").read_text()
        self.assertIn("Never say that EV has no findings", desk_md)
        self.assertIn("ev desk skip --reply", desk_md)
        self.assertIn("related_projects", desk_md)
        pi = (runner.PROMPTS / "pi.md").read_text()
        self.assertIn("write status `done`", pi)
        self.assertIn("collaborator|skip", pi)
        self.assertEqual(json.loads(json.dumps(runner.COLLABORATOR_RULE)), runner.COLLABORATOR_RULE)
