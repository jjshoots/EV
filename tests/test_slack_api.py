"""Slack through the Web API with a bot token (design section 18, owner ruling 2026-12-03).

A fake HTTP layer only: no network. Each test uses a temp EV_HOME and its own token file.
"""
import http.server
import json
import logging
import os
import threading
import urllib.parse
import urllib.request
from unittest import mock

from ev import channels, cli, config, items, paths, rows, runner
from ev.channels import FakeChannel, handle_reply, slack_api
from ev.channels.slack_api import SlackApi, SlackError, SlackViaApi
from ev.driver import FakeDriver
from tests.fakes import EvCase
from tests.test_runner import GATE, OWNER, RunnerCase

TOKEN = "xoxb-1111-2222-SECRETSECRET"
BOT_USER = "UBOT0001"
BOT_ID = "BBOT0001"
CHANNEL = "tides"


def write_token(path, text: str = TOKEN, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
    os.chmod(path, mode)


class FakeHttp:
    """The HTTP layer: answers per method from a list (one answer per call; the last repeats), records each
    request as {method, http, params, headers}."""

    def __init__(self, answers: dict) -> None:
        self.answers = {k: list(v) if isinstance(v, list) else [v] for k, v in answers.items()}
        self.requests: list[dict] = []

    def __call__(self, request, timeout):
        url = request.full_url
        method = url.split("/api/", 1)[1].split("?", 1)[0]
        if request.data:
            params = json.loads(request.data)
        else:
            params = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        self.requests.append({"method": method, "http": request.get_method(), "params": params, "url": url,
                              "headers": dict(request.header_items())})
        queue = self.answers.get(method) or [{"ok": False, "error": "unknown_method"}]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, tuple):
            status, headers, body = answer
            return status, headers, json.dumps(body).encode()
        return 200, {}, json.dumps(answer).encode()

    def methods(self) -> list[str]:
        return [r["method"] for r in self.requests]


AUTH = {"ok": True, "user_id": BOT_USER, "bot_id": BOT_ID, "team": "Tides"}
USERS = {"ok": True, "user": {"name": "sam", "profile": {"display_name": "Sam", "real_name": "Sam Lee"}}}


def msg(ts: str, text: str, user: str = OWNER, **extra) -> dict:
    return {"type": "message", "ts": ts, "user": user, "text": text, **extra}


class ApiCase(EvCase):
    def setUp(self) -> None:
        super().setUp()
        paths.ensure()
        self.cfg = {**config.DEFAULTS, "repos": [str(self.repo)]}
        write_token(paths.slack_bot_token())
        self.gate = {**GATE, "channel": CHANNEL, "mention": "Hey EV"}

    def channel(self, answers: dict, clock=None) -> tuple[SlackViaApi, FakeHttp]:
        http = FakeHttp({"auth.test": AUTH, "users.info": USERS, **answers})
        api = SlackApi(paths.slack_bot_token(), opener=http, **({"clock": clock} if clock else {}))
        return SlackViaApi(self.gate, self.cfg, None, api=api), http


class Token(ApiCase):
    def test_a_good_token_file_is_read(self) -> None:
        self.assertEqual(slack_api.read_token(paths.slack_bot_token()), (TOKEN, ""))

    def test_a_file_others_can_read_is_refused(self) -> None:
        os.chmod(paths.slack_bot_token(), 0o644)
        token, why = slack_api.read_token(paths.slack_bot_token())
        self.assertIsNone(token)
        self.assertIn("mode 644, not 600", why)
        self.assertNotIn(TOKEN, why)

    def test_a_file_of_another_user_is_refused(self) -> None:
        with mock.patch("os.getuid", return_value=os.getuid() + 1):
            token, why = slack_api.read_token(paths.slack_bot_token())
        self.assertIsNone(token)
        self.assertIn("not by this user", why)

    def test_a_missing_file_a_folder_and_a_user_token_are_refused(self) -> None:
        self.assertIn("does not exist", slack_api.read_token(self.tmp / "none")[1])
        self.assertIn("not a regular file", slack_api.read_token(self.tmp)[1])
        write_token(paths.slack_bot_token(), "xoxp-user-token")
        token, why = slack_api.read_token(paths.slack_bot_token())
        self.assertIsNone(token)
        self.assertNotIn("xoxp-user-token", why)

    def test_a_refused_token_makes_every_call_fail_closed(self) -> None:
        os.chmod(paths.slack_bot_token(), 0o640)
        channel, http = self.channel({})
        with self.assertLogs("ev.slack_api", logging.ERROR):
            self.assertEqual(channel.ingest(""), ([], ""))
        self.assertEqual(http.requests, [])

    def test_the_config_names_another_file(self) -> None:
        other = self.tmp / "elsewhere" / "token"
        write_token(other)
        self.cfg["slack_bot_token_file"] = str(other)
        self.assertEqual(slack_api.token_path(self.cfg), other)
        self.assertEqual(slack_api.token_path({**self.cfg, "slack_bot_token_file": ""}), paths.slack_bot_token())

    def test_the_token_is_only_in_the_header_never_in_a_url_a_log_or_a_child(self) -> None:
        channel, http = self.channel({"conversations.history": {"ok": False, "error": "not_in_channel"}})
        with self.assertLogs("ev.slack_api", logging.DEBUG) as logs:
            channel.ingest("")
            channel._post("1700.000001", "Hi")
        self.assertEqual(http.requests[0]["headers"].get("Authorization"), f"Bearer {TOKEN}")
        self.assertTrue(all(TOKEN not in r["url"] and TOKEN not in json.dumps(r["params"]) for r in http.requests))
        self.assertTrue(all(TOKEN not in line for line in logs.output))
        fake = FakeDriver(self.cfg)
        runner.tick(self.cfg, fake, [channel], mock.Mock(submit=lambda fn: fn()))
        self.assertTrue(all(TOKEN not in json.dumps(c["opts"].env) for c in fake.calls))
        self.assertNotIn(TOKEN, os.environ.get("EV_SLACK_TOKEN", ""))


class Calls(ApiCase):
    def test_paging_follows_next_cursor(self) -> None:
        http = FakeHttp({"conversations.history": [
            {"ok": True, "messages": [msg("1700.000003", "c")], "response_metadata": {"next_cursor": "abc"}},
            {"ok": True, "messages": [msg("1700.000002", "b")], "response_metadata": {"next_cursor": ""}}]})
        api = SlackApi(paths.slack_bot_token(), opener=http)
        found, more = api.pages("conversations.history", {"channel": CHANNEL}, "messages")
        self.assertEqual([m["ts"] for m in found], ["1700.000003", "1700.000002"])
        self.assertFalse(more)
        self.assertEqual([r["params"].get("cursor") for r in http.requests], [None, "abc"])

    def test_ok_false_raises_and_names_only_the_method_and_the_code(self) -> None:
        api = SlackApi(paths.slack_bot_token(), opener=FakeHttp({"auth.test": {"ok": False, "error": "invalid_auth"}}))
        with self.assertRaises(SlackError) as caught:
            api.call("auth.test", {})
        self.assertEqual(str(caught.exception), "auth.test: invalid_auth")

    def test_429_waits_the_retry_after_with_no_call(self) -> None:
        now = [1000.0]
        http = FakeHttp({"auth.test": [(429, {"Retry-After": "7"}, {"ok": False}), AUTH]})
        api = SlackApi(paths.slack_bot_token(), opener=http, clock=lambda: now[0])
        with self.assertRaises(SlackError) as caught:
            api.call("auth.test", {})
        self.assertIn("HTTP 429", str(caught.exception))
        now[0] += 6
        with self.assertRaises(SlackError):
            api.call("auth.test", {})
        self.assertEqual(len(http.requests), 1)
        now[0] += 2
        self.assertEqual(api.call("auth.test", {})["user_id"], BOT_USER)

    def test_ratelimited_in_the_body_also_waits(self) -> None:
        now = [1000.0]
        http = FakeHttp({"auth.test": [{"ok": False, "error": "ratelimited"}, AUTH]})
        api = SlackApi(paths.slack_bot_token(), opener=http, clock=lambda: now[0])
        with self.assertRaises(SlackError):
            api.call("auth.test", {})
        with self.assertRaises(SlackError):
            api.call("auth.test", {})
        self.assertEqual(len(http.requests), 1)

    def test_an_http_error_or_a_body_that_is_not_json_fails_closed(self) -> None:
        def opener(request, timeout):
            return 200, {}, b"<html>"
        api = SlackApi(paths.slack_bot_token(), opener=opener)
        with self.assertRaises(SlackError):
            api.call("auth.test", {})
        api = SlackApi(paths.slack_bot_token(), opener=FakeHttp({"auth.test": (500, {}, {"ok": True})}))
        with self.assertRaises(SlackError):
            api.call("auth.test", {})


class Ingest(ApiCase):
    def history(self, *messages, cursor: str = "") -> dict:
        return {"ok": True, "messages": list(messages), "response_metadata": {"next_cursor": cursor}}

    def test_new_messages_become_items_and_own_posts_joins_and_replies_do_not(self) -> None:
        channel, http = self.channel({"conversations.history": [
            self.history(msg("1700.000005", "Hey EV, own post", user=BOT_USER),
                         msg("1700.000004", "Hey EV, bot post", user="UOTHERBOT", bot_id=BOT_ID),
                         msg("1700.000003", "Hey EV, check &lt;tides&gt; &amp; gauges"), cursor="next"),
            self.history(msg("1700.000002", "Hey EV joined", subtype="channel_join"),
                         msg("1700.000001", "Hey EV, a reply", thread_ts="1699.000001"))]})
        found, cursor = channel.ingest("1699.000009")
        self.assertEqual([(i.ref, i.text, i.author) for i in found],
                         [("1700.000003", "Hey EV, check <tides> & gauges", "Sam")])
        self.assertEqual(cursor, "1700.000005")
        history = [r for r in http.requests if r["method"] == "conversations.history"]
        self.assertEqual(history[0]["params"]["oldest"], "1699.000009")
        self.assertEqual(history[0]["http"], "GET")

    def test_a_real_mention_of_the_bot_counts_like_the_mention_text(self) -> None:
        channel, _http = self.channel({"conversations.history": self.history(
            msg("1700.000002", f"<@{BOT_USER}> are the tides late?"),
            msg("1700.000001", "<@UOTHER> are the tides late?"))})
        found, _cursor = channel.ingest("")
        self.assertEqual([i.ref for i in found], ["1700.000002"])

    def test_a_failed_read_keeps_the_cursor(self) -> None:
        channel, _http = self.channel({"conversations.history": {"ok": False, "error": "not_in_channel"}})
        with self.assertLogs("ev.slack_api", logging.ERROR) as logs:
            self.assertEqual(channel.ingest("1700.000001"), ([], "1700.000001"))
        self.assertEqual(len(logs.output), 1)
        self.assertIn("not_in_channel", logs.output[0])

    def test_no_auth_no_read(self) -> None:
        channel, http = self.channel({"auth.test": {"ok": False, "error": "invalid_auth"}})
        with self.assertLogs("ev.slack_api", logging.ERROR):
            self.assertEqual(channel.ingest(""), ([], ""))
        self.assertEqual(http.methods(), ["auth.test"])


class Replies(ApiCase):
    THREADS = ["1700.000001", "1700.000002"]

    def scan(self, latest_1: str, latest_2: str) -> dict:
        return {"ok": True, "messages": [msg("1700.000002", "Hey EV two", latest_reply=latest_2, reply_count=1),
                                         msg("1700.000001", "Hey EV one", latest_reply=latest_1, reply_count=2)]}

    def test_only_a_changed_thread_is_read_and_own_replies_are_skipped(self) -> None:
        marks = json.dumps({"1700.000001": "1700.000010", "1700.000002": "1700.000020"})
        replies = {"ok": True, "messages": [msg("1700.000001", "parent"), msg("1700.000010", "old"),
                                            msg("1700.000030", "Agent reply", user=BOT_USER),
                                            msg("1700.000031", "Start it.")]}
        channel, http = self.channel({"conversations.history": self.scan("1700.000031", "1700.000020"),
                                      "conversations.replies": replies})
        found, cursor = channel.read_replies(self.THREADS, marks)
        self.assertEqual([(r.thread, r.ref, r.text, r.author_id) for r in found],
                         [("1700.000001", "1700.000031", "Start it.", OWNER)])
        read = [r["params"] for r in http.requests if r["method"] == "conversations.replies"]
        self.assertEqual([(p["ts"], p["oldest"]) for p in read], [("1700.000001", "1700.000010")])
        self.assertEqual(json.loads(cursor)["1700.000001"], "1700.000031")
        self.assertEqual(json.loads(cursor)["1700.000002"], "1700.000020")

    def test_no_change_no_replies_call(self) -> None:
        marks = json.dumps({"1700.000001": "1700.000010", "1700.000002": "1700.000020"})
        channel, http = self.channel({"conversations.history": self.scan("1700.000010", "1700.000020")})
        self.assertEqual(channel.read_replies(self.THREADS, marks), ([], marks))
        self.assertNotIn("conversations.replies", http.methods())

    def test_a_thread_whose_parent_was_not_found_is_read(self) -> None:
        channel, http = self.channel({"conversations.history": {"ok": True, "messages": []},
                                      "conversations.replies": {"ok": True, "messages": [msg("1700.000001", "p")]}})
        channel.read_replies(["1700.000001"], "")
        self.assertIn("conversations.replies", http.methods())

    def test_one_failed_thread_keeps_its_mark_and_the_others_are_read(self) -> None:
        channel, _http = self.channel({
            "conversations.history": self.scan("1700.000031", "1700.000032"),
            "conversations.replies": [{"ok": False, "error": "thread_not_found"},
                                      {"ok": True, "messages": [msg("1700.000032", "Go.")]}]})
        with self.assertLogs("ev.slack_api", logging.ERROR):
            found, cursor = channel.read_replies(self.THREADS, "")
        self.assertEqual([r.ref for r in found], ["1700.000032"])
        self.assertNotIn("1700.000001", json.loads(cursor))


class Post(ApiCase):
    def test_a_post_goes_to_the_thread_escaped_and_gives_its_ts(self) -> None:
        channel, http = self.channel({"chat.postMessage": {"ok": True, "ts": "1700.000099"}})
        self.assertEqual(channel._post("1700.000001", "a <b> & c"), "1700.000099")
        sent = next(r for r in http.requests if r["method"] == "chat.postMessage")
        self.assertEqual(sent["http"], "POST")
        self.assertEqual((sent["params"]["channel"], sent["params"]["thread_ts"], sent["params"]["text"]),
                         (CHANNEL, "1700.000001", "a &lt;b&gt; &amp; c"))

    def test_a_post_is_sent_as_mrkdwn_then_escaped(self) -> None:
        channel, http = self.channel({"chat.postMessage": {"ok": True, "ts": "1700.000099"}})
        channel._post("1700.000001", "**Decision needed:** a <b>")
        sent = next(r for r in http.requests if r["method"] == "chat.postMessage")
        self.assertEqual(sent["params"]["text"], "*Decision needed:* a &lt;b&gt;")

    def test_a_post_has_a_markdown_block_escaped_but_not_converted(self) -> None:
        channel, http = self.channel({"chat.postMessage": {"ok": True, "ts": "1700.000099"}})
        channel._post("1700.000001", "**Tides** <@U1>\n| pier | cm |\n|---|---:|\n| a & b | 12 |")
        sent = next(r for r in http.requests if r["method"] == "chat.postMessage")
        self.assertEqual(sent["params"]["blocks"], [{"type": "markdown", "text": (
            "**Tides** &lt;@U1&gt;\n| pier | cm |\n|---|---:|\n| a &amp; b | 12 |")}])
        self.assertTrue(sent["params"]["text"].startswith("*Tides* &lt;@U1&gt;"))

    def test_a_refused_block_is_sent_once_more_as_text_alone(self) -> None:
        for error in ("invalid_blocks", "msg_blocks_too_long"):
            channel, http = self.channel({"chat.postMessage": [{"ok": False, "error": error},
                                                               {"ok": True, "ts": "1700.000099"}]})
            with self.assertLogs("ev.slack_api", logging.ERROR):
                self.assertEqual(channel._post("1700.000001", "| a |"), "1700.000099")
            sent = [r["params"] for r in http.requests if r["method"] == "chat.postMessage"]
            self.assertEqual(len(sent), 2)
            self.assertIn("blocks", sent[0])
            self.assertNotIn("blocks", sent[1])
            self.assertEqual(sent[1]["text"], sent[0]["text"])

    def test_another_error_is_not_sent_again(self) -> None:
        channel, http = self.channel({"chat.postMessage": [{"ok": False, "error": "channel_not_found"},
                                                           {"ok": True, "ts": "1700.000099"}]})
        with self.assertLogs("ev.slack_api", logging.ERROR):
            self.assertFalse(channel._post("1700.000001", "Hi"))
        self.assertEqual(http.methods().count("chat.postMessage"), 1)

    def test_a_refused_text_resend_is_not_sent(self) -> None:
        channel, http = self.channel({"chat.postMessage": [{"ok": False, "error": "invalid_blocks"},
                                                           {"ok": False, "error": "channel_not_found"}]})
        with self.assertLogs("ev.slack_api", logging.ERROR):
            self.assertFalse(channel._post("1700.000001", "Hi"))
        self.assertEqual(http.methods().count("chat.postMessage"), 2)

    def test_a_refused_post_is_not_sent(self) -> None:
        channel, _http = self.channel({"chat.postMessage": {"ok": False, "error": "channel_not_found"}})
        with self.assertLogs("ev.slack_api", logging.ERROR):
            self.assertFalse(channel._post("1700.000001", "Hi"))


class Choice(ApiCase):
    def test_make_uses_the_api_when_a_token_file_exists_else_the_connector(self) -> None:
        self.assertIsInstance(channels.make(self.gate, self.cfg, FakeDriver(self.cfg)), SlackViaApi)
        os.remove(paths.slack_bot_token())
        self.assertIsInstance(channels.make(self.gate, self.cfg, FakeDriver(self.cfg)), channels.SlackViaClaude)

    def test_reads_are_every_poll_seconds_and_the_loop_sleeps_no_longer(self) -> None:
        channel, _http = self.channel({})
        self.cfg["slack_api_poll_seconds"] = 7
        self.assertEqual(channel.read_every("replies"), 7.0)
        self.assertEqual(runner._sleep_seconds({**self.cfg, "tick_seconds": 20}, [channel]), 7.0)
        connector = FakeChannel(self.gate, {**self.cfg, "slack_replies_seconds": 300})
        self.assertEqual(connector.read_every("replies"), 300.0)
        self.assertEqual(runner._sleep_seconds({**self.cfg, "tick_seconds": 20}, [connector]), 20.0)

    def test_status_says_the_token_is_used(self) -> None:
        self.assertIn("through the bot token", cli.slack_reads(self.cfg))


class Doctor(ApiCase):
    def test_no_file_is_a_pass_that_names_the_connector(self) -> None:
        os.remove(paths.slack_bot_token())
        (ok, text), = slack_api.doctor_lines(self.cfg)
        self.assertTrue(ok)
        self.assertIn("read through the connector", text)

    def test_a_bad_mode_fails_with_the_fix(self) -> None:
        os.chmod(paths.slack_bot_token(), 0o644)
        (ok, text), = slack_api.doctor_lines(self.cfg)
        self.assertFalse(ok)
        self.assertIn("chmod 600", text)

    def test_auth_and_membership(self) -> None:
        cfg = {**self.cfg, "gates": [self.gate, {**self.gate, "channel": "C0OUT"}]}
        http = FakeHttp({"auth.test": AUTH, "conversations.info": [
            {"ok": True, "channel": {"id": CHANNEL, "is_member": True}},
            {"ok": True, "channel": {"id": "C0OUT", "is_member": False}}]})
        lines = slack_api.doctor_lines(cfg, SlackApi(paths.slack_bot_token(), opener=http))
        self.assertEqual([ok for ok, _ in lines], [True, True, True, False])
        self.assertIn(f"bot user {BOT_USER}", lines[1][1])
        self.assertIn("not a member", lines[3][1])
        self.assertTrue(all(TOKEN not in text for _ok, text in lines))

    def test_a_failed_auth_test_fails(self) -> None:
        http = FakeHttp({"auth.test": {"ok": False, "error": "invalid_auth"}})
        lines = slack_api.doctor_lines({**self.cfg, "gates": [self.gate]}, SlackApi(paths.slack_bot_token(),
                                                                                     opener=http))
        self.assertEqual(lines[-1], (False, "slack auth.test: auth.test: invalid_auth"))


class OwnPostInTheRunner(RunnerCase):
    """The bot's own post read back is never a reply: skipped by author before the base sees it."""

    def test_the_bots_post_in_a_thread_does_nothing(self) -> None:
        write_token(paths.slack_bot_token())
        status, body = items.add_item_with_intake({"gate": f"slack:{CHANNEL}", "ref": "1700.000001",
                                                   "author_id": OWNER, "author": "Sam", "text": "Hey EV, tides?",
                                                   "link": ""})
        self.assertEqual(status, 200, body)
        replies = {"ok": True, "messages": [msg("1700.000001", "parent"),
                                            msg("1700.000005", "Agent reply: hello", user=BOT_USER)]}
        http = FakeHttp({"auth.test": AUTH, "users.info": USERS,
                         "conversations.history": {"ok": True, "messages": [
                             msg("1700.000001", "Hey EV, tides?", latest_reply="1700.000005")]},
                         "conversations.replies": replies})
        channel = SlackViaApi({**GATE, "channel": CHANNEL}, self.cfg, None,
                              api=SlackApi(paths.slack_bot_token(), opener=http))
        found, _cursor = channel.read_replies(["1700.000001"], "")
        self.assertEqual(found, [])
        self.assertEqual(items.projects(), {})
        self.assertEqual(rows.read_rows(paths.feedback())[0], [])
        self.assertEqual(handle_reply.__name__, "handle_reply")


class Mrkdwn(EvCase):
    """Markdown as agents write it, to Slack mrkdwn, before chat.postMessage."""

    def test_bold_heading_italic_and_code(self) -> None:
        cases = {"**Decision needed:** x": "*Decision needed:* x", "# Title": "*Title*", "a *it* b": "a _it_ b",
                 "- **close** (agent's pick): x $0": "- *close* (agent's pick): x $0",
                 "a `**code**` b": "a `**code**` b", "```\n**x**\n```": "```\n**x**\n```", "2*3*4": "2*3*4", "**a** and *b*": "*a* and _b_", "## H ##": "*H*", "**x**\n- *y*": "*x*\n- _y_",
                 "an **open bold": "an **open bold", "ev/__init__.py and __main__": "ev/__init__.py and __main__",
                 "* item": "* item", "_Now: running._ · Posted by EV 0.4.2": "_Now: running._ · Posted by EV 0.4.2"}
        for given, want in cases.items():
            self.assertEqual(slack_api.mrkdwn(given), want, given)


class ChoiceSays(EvCase):
    def test_the_key_with_its_text_or_the_bare_key(self) -> None:
        ask = {"choices": [{"key": "a", "text": "Go."}, {"key": "b", "text": ""}, "bad"]}
        self.assertEqual(items._choice_says(ask, "a"), "a (Go)")
        self.assertEqual(items._choice_says(ask, "b"), "b")
        self.assertEqual(items._choice_says(ask, "zz"), "zz")

    def test_a_long_choice_text_is_cut_and_the_ask_id_never(self) -> None:
        # p16: "Recorded the owner's answer: go (...). Ask p11-approve-" lost the end of the ask id.
        ask = {"id": "p11-approve-12", "choices": [{"key": "go", "text": "Run the full set " + "and more " * 40}]}
        text = items._answered("Recorded the owner's answer: ", ask, "go")
        self.assertLessEqual(len(text), items.MAX_EVENT_TEXT)
        self.assertTrue(text.endswith("more…). Ask p11-approve-12."), text)
        self.assertTrue(text.startswith("Recorded the owner's answer: go (Run the full set and more"), text)
        long = items._answered("x" * 180, ask, "go")
        self.assertLessEqual(len(long), items.MAX_EVENT_TEXT)
        self.assertTrue(long.endswith("x…. Ask p11-approve-12."), long)

    def test_a_drop_with_nothing_to_name_keeps_its_bare_line(self) -> None:
        self.assertEqual(items._named("Dropped on the page: ", "", "."), "Dropped on the page.")
        self.assertEqual(items._named("Dropped on the page: ", None, "."), "Dropped on the page.")
        self.assertEqual(items._named("D" * 190 + ": ", "Check the pier.", "."), "D" * 190 + ".")

    def test_the_pick_is_marked_on_its_choice_only(self) -> None:
        ask = {"id": "p1-close-1", "ask": "Close?", "pick": "a",
               "choices": [{"key": "a", "text": "Close.", "usd": 0}, {"key": "b", "text": "More.", "usd": 2}]}
        agent = runner.ask_post(ask, None, 8765).split("\n")
        self.assertEqual(agent[1:3], ["- **a** (agent's pick): Close. $0", "- **b**: More. $2"])
        proxy = runner.ask_post(ask, {"pick": "b"}, 8765).split("\n")
        self.assertEqual(proxy[1:3], ["- **a**: Close. $0", "- **b** (proxy's pick): More. $2"])
        none = runner.ask_post(dict(ask, pick="zz"), None, 8765)
        self.assertNotIn("pick)", none)


class SlackUrl(EvCase):
    """The bot token goes only to Slack (design 3.5, F6): one check, `_slack_url`, also for every redirect."""

    def test_only_https_on_slack_com_or_a_subdomain_passes(self) -> None:
        for url in ("https://slack.com/api/x", "https://files.slack.com/files-pri/T1-F1/a.csv",
                    "https://FILES.Slack.com/x"):
            slack_api._slack_url("download", url)
        for url in ("http://files.slack.com/x", "https://example.com/x", "https://slack.com.evil.test/x",
                    "https://evilslack.com/x", "ftp://slack.com/x", "", "https://files.slack.com@evil.test/x"):
            with self.assertRaises(SlackError, msg=url) as caught:
                slack_api._slack_url("download", url)
            self.assertEqual(str(caught.exception), "download: not a Slack https URL")

    def test_a_redirect_to_another_host_is_refused_and_the_token_is_not_sent(self) -> None:
        seen = {}

        class Other(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                seen["auth"] = self.headers.get("Authorization")
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"x")

            def log_message(self, *args) -> None:
                pass

        other = http.server.HTTPServer(("127.0.0.1", 0), Other)

        class First(Other):
            def do_GET(self) -> None:
                self.send_response(302)
                self.send_header("Location", f"http://localhost:{other.server_port}/f")
                self.end_headers()

        first = http.server.HTTPServer(("127.0.0.1", 0), First)
        for server in (first, other):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        request = urllib.request.Request(f"http://127.0.0.1:{first.server_port}/x",
                                         headers={"Authorization": "Bearer xoxb-TEST"}, method="GET")
        status, _headers, _body = slack_api._urlopen(request, 5, 10)
        self.assertEqual(status, 302)
        self.assertEqual(seen, {})

    def test_a_redirect_to_slack_is_followed(self) -> None:
        request = urllib.request.Request("https://files.slack.com/a", headers={"Authorization": "Bearer xoxb-T"})
        follow = slack_api._SlackRedirects().redirect_request(request, None, 302, "Found", {},
                                                              "https://files-edge.slack.com/b")
        self.assertEqual(follow.full_url, "https://files-edge.slack.com/b")
