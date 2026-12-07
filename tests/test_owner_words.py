"""The owner's words in a thread (design 3.1 C4, 3.2 R2; owner rulings R2, R6): the exact `close` or `stop`
closes a running project, the exact `restart` restarts a closed one. Only the gate owner's, and only on a channel
that proves who wrote a reply (`owner_words`). Anything else is routed as before."""
import logging
from unittest import mock

from ev import items
from ev.channels import base
from ev.channels.base import FakeChannel, handle_reply
from ev.channels.slack import SlackViaClaude
from ev.channels.slack_api import SlackViaApi
from tests.test_channels import GATE, ChannelCase

OTHER = "U0000000002"


class OwnerWord(ChannelCase):
    def test_the_word_is_the_whole_first_line(self) -> None:
        self.assertEqual(base.owner_word("close"), ("close", ""))
        self.assertEqual(base.owner_word("  Close.  "), ("close", ""))
        self.assertEqual(base.owner_word("STOP!"), ("stop", ""))
        self.assertEqual(base.owner_word("restart\n  look at the south pier too \n"),
                         ("restart", "look at the south pier too"))
        for text in ("close it please", "restart? what would it cost", "close..", "stopped", "", "please close"):
            self.assertEqual(base.owner_word(text), ("", text))

    def test_one_pair_of_marks_around_the_word_is_allowed(self) -> None:
        for text in ("`close`", "*close*", "_close_", "`Close`.", " *STOP* "):
            self.assertIn(base.owner_word(text)[0], ("close", "stop"), text)
        self.assertEqual(base.owner_word("`restart`\nspan 3"), ("restart", "span 3"))
        for text in ("**close**", "`close", "close`", "`close*", "``", "`close it`", "*close* now"):
            self.assertEqual(base.owner_word(text), ("", text))

    def test_only_the_api_channel_has_owner_words(self) -> None:
        self.assertEqual((base.Channel.owner_words, FakeChannel.owner_words, SlackViaClaude.owner_words,
                          SlackViaApi.owner_words), (False, False, False, True))


class Words(ChannelCase):
    def setUp(self) -> None:
        super().setUp()
        self.channel.owner_words = True
        _, _, project = self.accepted()
        self.project = project["id"]
        self.assertEqual(self.state(), "start")

    def state(self) -> str:
        return items.projects()[self.project]["state"]

    def word_events(self) -> list[dict]:
        return [e for e in items.events(project=self.project) if str(e.get("ref", "")).startswith("word:")]

    def test_close_closes_as_done(self) -> None:
        self.assertEqual(handle_reply(self.channel, self.reply("close"), self.cfg), "word")
        self.assertEqual(self.state(), "done")
        self.assertEqual([e["ref"] for e in self.word_events()], ["word:1767634200.000300"])
        self.assertEqual(items.chat(self.project), [])

    def test_the_lines_after_close_are_kept_as_the_reason(self) -> None:
        text = "close\nThe gauge results are enough.\nThanks."
        self.assertEqual(handle_reply(self.channel, self.reply(text), self.cfg), "word")
        self.assertEqual(self.state(), "done")
        reason, = items.chat(self.project)
        self.assertEqual((reason["from"], reason["text"], reason["state"], reason["via"], reason["ref"]),
                         ("owner", "The gauge results are enough.\nThanks.", "answered", GATE, "1767634200.000300"))

    def test_stop_closes_as_stopped(self) -> None:
        self.assertEqual(handle_reply(self.channel, self.reply("stop"), self.cfg), "word")
        self.assertEqual(self.state(), "stopped")

    def test_case_and_one_trailing_mark_are_allowed(self) -> None:
        self.assertEqual(handle_reply(self.channel, self.reply("Close."), self.cfg), "word")
        self.assertEqual(self.state(), "done")

    def test_a_word_in_a_running_project_also_closes(self) -> None:
        items.set_project(self.project, state="run")
        self.assertEqual(handle_reply(self.channel, self.reply("STOP!"), self.cfg), "word")
        self.assertEqual(self.state(), "stopped")

    def test_free_words_do_not_close(self) -> None:
        self.assertEqual(handle_reply(self.channel, self.reply("close it please"), self.cfg), "chat")
        self.assertEqual(self.state(), "start")
        self.assertEqual(self.word_events(), [])
        self.assertEqual([c["text"] for c in items.chat(self.project)], ["close it please"])

    def test_a_collaborators_close_does_not_close(self) -> None:
        items.set_project(self.project, collaborators=[OTHER])
        self.assertEqual(handle_reply(self.channel, self.reply("close", OTHER, "Ben"), self.cfg), "chat")
        self.assertEqual(self.state(), "start")
        self.assertEqual(self.word_events(), [])

    def test_another_persons_close_does_not_close(self) -> None:
        self.assertEqual(handle_reply(self.channel, self.reply("close", OTHER, "Ben"), self.cfg), "feedback")
        self.assertEqual(self.state(), "start")

    def test_a_gate_without_owner_words_does_not_close(self) -> None:
        self.channel.owner_words = False
        self.assertEqual(handle_reply(self.channel, self.reply("close"), self.cfg), "chat")
        self.assertEqual(self.state(), "start")
        self.assertEqual(self.word_events(), [])

    def test_close_on_a_closed_project_is_routed_as_before(self) -> None:
        items.close_project(self.project, "done", "close:test")
        self.assertEqual(handle_reply(self.channel, self.reply("close"), self.cfg), "chat")
        self.assertEqual(self.word_events(), [])

    def test_restart_on_a_done_project_restarts_it(self) -> None:
        items.close_project(self.project, "done", "close:test")
        self.assertEqual(handle_reply(self.channel, self.reply("restart"), self.cfg), "word")
        self.assertEqual(self.state(), "start")
        self.assertEqual([(c["from"], c["text"], c["ref"], c["via"]) for c in items.chat(self.project)],
                         [("owner", items.RESTARTED, "1767634200.000300", GATE)])

    def test_restart_on_a_stopped_project_restarts_it_with_the_rest_as_chat(self) -> None:
        items.close_project(self.project, "stopped", "close:test")
        text = "Restart.\nThe gauge is fixed.\nRun the south pier too."
        self.assertEqual(handle_reply(self.channel, self.reply(text), self.cfg), "word")
        self.assertEqual(self.state(), "start")
        self.assertEqual([c["text"] for c in items.chat(self.project)],
                         ["The gauge is fixed.\nRun the south pier too."])

    def test_a_question_about_restart_does_not_restart(self) -> None:
        items.close_project(self.project, "done", "close:test")
        self.assertEqual(handle_reply(self.channel, self.reply("restart? what would it cost"), self.cfg), "chat")
        self.assertEqual(self.state(), "done")

    def test_another_persons_restart_does_not_restart(self) -> None:
        items.close_project(self.project, "done", "close:test")
        self.assertEqual(handle_reply(self.channel, self.reply("restart", OTHER, "Ben"), self.cfg), "feedback")
        self.assertEqual(self.state(), "done")

    def test_restart_on_a_running_project_is_routed_as_before(self) -> None:
        self.assertEqual(handle_reply(self.channel, self.reply("restart"), self.cfg), "chat")
        self.assertEqual(self.state(), "start")
        self.assertEqual([c["text"] for c in items.chat(self.project)], ["restart"])

    def test_a_refused_restart_is_logged_and_still_a_word(self) -> None:
        items.close_project(self.project, "done", "close:test")
        with mock.patch.object(items, "restart", return_value=(409, {"error": "no repo"})):
            with self.assertLogs("ev.channels", logging.ERROR) as logs:
                self.assertEqual(handle_reply(self.channel, self.reply("restart"), self.cfg), "word")
        self.assertIn("no repo", "\n".join(logs.output))
        self.assertEqual(self.state(), "done")
        self.assertEqual(items.chat(self.project), [])
