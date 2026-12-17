"""Tests of the owner's rulings on the 0.4.0 design review (2026-12-03, review calls 4 to 11).

FakeDriver and FakeChannel only: no network, no real claude. Each test uses a temp EV_HOME.
"""
import contextlib
import io
import json
import os
import stat
import threading
import time
from unittest import mock

from ev import cli, config, guard, items, paths, rows, runner, server, spend
from ev import channels
from ev import driver as driver_module
from ev.channels import FakeChannel, Item
from ev.driver import FakeDriver, Turn
from tests.fakes import EvCase, good_ask
from tests.test_runner import GATE, RunnerCase
from tests.test_server import ServerCase
from tests.test_talk import TalkCase

READ = ("mcp__s__slack_read_channel", "mcp__s__slack_read_thread")
SEND = "mcp__s__slack_send_message"
CHANNEL = "C0TIDE"


def hook_input(tool: str, channel=CHANNEL, **extra) -> str:
    tool_input = {} if channel is None else {"channel_id": channel}
    return json.dumps({"tool_name": tool, "tool_input": {**tool_input, **extra}})


class SlackLock(EvCase):
    """Call 4: the Slack one-shot sessions allow only their own tools, only on the gate's channel."""

    def cfg(self) -> dict:
        return {**config.DEFAULTS, "slack": {"server_key": "s", "read_tools": list(READ), "send_tool": SEND}}

    def test_a_read_tool_on_the_gate_channel_is_allowed(self) -> None:
        self.assertEqual(guard.slack_hook(hook_input(READ[0]), list(READ), CHANNEL), (0, ""))
        self.assertEqual(guard.slack_hook(hook_input(SEND, thread_ts="1.2"), [SEND], CHANNEL), (0, ""))

    def test_a_tool_outside_the_set_is_refused(self) -> None:
        for tool in (SEND, "mcp__s__slack_search_public", "Bash", "mcp__other__read"):
            code, message = guard.slack_hook(hook_input(tool), list(READ), CHANNEL)
            self.assertEqual(code, 2, tool)
            self.assertIn("has no tool", message)
        self.assertEqual(guard.slack_hook(hook_input(READ[0]), [SEND], CHANNEL)[0], 2)

    def test_another_channel_or_no_channel_is_refused(self) -> None:
        for given in ("C0OTHER", "", None):
            code, message = guard.slack_hook(hook_input(READ[0], channel=given), list(READ), CHANNEL)
            self.assertEqual(code, 2, given)
            self.assertIn("only the gate's channel", message)

    def test_an_empty_gate_channel_refuses_everything(self) -> None:
        self.assertEqual(guard.slack_hook(hook_input(READ[0], channel=""), list(READ), "")[0], 2)

    def test_input_that_cannot_be_read_is_refused(self) -> None:
        for text in ("not json", "[1, 2]", json.dumps({"tool_name": READ[0], "tool_input": "x"})):
            self.assertEqual(guard.slack_hook(text, list(READ), CHANNEL)[0], 2, text)
        self.assertEqual(guard.slack_hook(hook_input(READ[0]), [], CHANNEL)[0], 2)

    def hook_command(self, opts) -> str:
        settings = json.loads(opts.settings_json)
        entries = settings["hooks"]["PreToolUse"]
        self.assertEqual([e["matcher"] for e in entries], ["*"])
        return entries[0]["hooks"][0]["command"]

    def test_the_read_and_post_sets_carry_the_lock_hook(self) -> None:
        read = self.hook_command(driver_module.slack_read_opts(self.cfg(), CHANNEL))
        self.assertTrue(read.endswith(f"pi guard --slack-channel {CHANNEL} --slack-tool {READ[0]} "
                                      f"--slack-tool {READ[1]}"), read)
        post = self.hook_command(driver_module.slack_post_opts(self.cfg(), CHANNEL))
        self.assertTrue(post.endswith(f"pi guard --slack-channel {CHANNEL} --slack-tool {SEND}"), post)

    def test_the_slack_channel_passes_its_own_channel_to_the_sets(self) -> None:
        cfg = self.cfg()
        fake = FakeDriver(cfg)
        channel = channels.make({**GATE, "channel": CHANNEL}, cfg, fake)
        channel.ingest("")
        channel.read_replies(["1700.000001"], "")
        channel._post("1700.000001", "Hello.")
        commands = [self.hook_command(call["opts"]) for call in fake.calls]
        self.assertEqual(len(commands), 3)
        self.assertTrue(all(f"--slack-channel {CHANNEL} " in c for c in commands), commands)

    def ev_guard(self, *argv: str, stdin: str) -> int:
        with mock.patch("sys.stdin", io.StringIO(stdin)), contextlib.redirect_stderr(io.StringIO()):
            return cli.main(["pi", "guard", *argv])

    def test_the_cli_runs_the_slack_hook(self) -> None:
        args = ("--slack-channel", CHANNEL, "--slack-tool", READ[0])
        self.assertEqual(self.ev_guard(*args, stdin=hook_input(READ[0])), 0)
        self.assertEqual(self.ev_guard(*args, stdin=hook_input(SEND)), 2)
        self.assertEqual(self.ev_guard(*args, stdin=hook_input(READ[0], channel="C0OTHER")), 2)
        self.assertEqual(self.ev_guard("--slack-channel", CHANNEL, stdin=hook_input(READ[0])), 2)


class SlowChannel(FakeChannel):
    """A FakeChannel whose reads and posts wait on an event, and that counts its calls."""

    def __init__(self, *args, gate_open: threading.Event, slow=("ingest", "replies", "post"), **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.gate_open = gate_open
        self.slow = set(slow)
        self.calls = {"ingest": 0, "replies": 0, "post": 0}
        self.lock = threading.Lock()

    def count(self, what: str) -> None:
        with self.lock:
            self.calls[what] += 1
        if what in self.slow:
            self.gate_open.wait(5)

    def _ingest(self, cursor: str):
        self.count("ingest")
        return [Item(gate=self.name, ref="1700.01", author_id="U0002", author="Kim",
                     text="Are the bridge loads within the limit, span 1? Please look.", link="", at="")], "7"

    def _read_replies(self, threads, cursor):
        self.count("replies")
        return [], "9"

    def _post(self, thread, text):
        self.count("post")
        return super()._post(thread, text)


class OffTheTick(RunnerCase):
    """Call 5: Slack reads and posts run in the pool; a slow call never holds the tick or the heartbeat."""

    def slow(self, **kwargs) -> tuple[SlowChannel, threading.Event, object]:
        """A slow channel, its gate (closed) and a real pool; the gate opens before the pool shuts down."""
        gate_open = threading.Event()
        channel = SlowChannel({**GATE, "post": True}, self.cfg, gate_open=gate_open, echo=False, **kwargs)
        pool = runner.ThreadPoolExecutor(8)
        self.addCleanup(pool.shutdown, True)
        self.addCleanup(gate_open.set)
        return channel, gate_open, pool

    def wait_for(self, check) -> None:
        for _ in range(250):
            if check():
                return
            time.sleep(0.02)
        self.fail("timed out")

    def test_the_tick_returns_at_once_and_the_heartbeat_stays_fresh(self) -> None:
        channel, _gate_open, pool = self.slow()
        fake = FakeDriver(self.cfg)
        begin = time.monotonic()
        self.tick(fake, [channel], pool=pool)
        self.tick(fake, [channel], pool=pool)
        self.assertLess(time.monotonic() - begin, 2.0)
        self.assertEqual(rows.read_json(paths.heartbeat(), {})["tick"], 2)
        self.assertFalse(server.runner_state({**self.cfg, "tick_seconds": 20})["off"])

    def test_one_read_of_each_kind_per_gate_and_the_cursor_moves_only_when_it_ends(self) -> None:
        channel, gate_open, pool = self.slow()
        fake = FakeDriver(self.cfg)
        self.tick(fake, [channel], pool=pool)
        self.wait_for(lambda: channel.calls["ingest"] == 1)
        for _ in range(3):
            self.tick(fake, [channel], pool=pool)
        time.sleep(0.1)
        self.assertEqual(channel.calls["ingest"], 1)
        self.assertEqual(runner._cursor(channel.name), "")
        self.assertEqual(items.items(), [])
        gate_open.set()
        self.wait_for(lambda: runner._cursor(channel.name) == "7")
        self.assertEqual([i["ref"] for i in items.items()], ["1700.01"])

    def test_posts_run_in_the_pool_once_per_key(self) -> None:
        channel, gate_open, pool = self.slow(slow=("post",))
        fake = FakeDriver(self.cfg)
        events = f"events:{channel.name}"

        def posting() -> bool:
            self.tick(fake, [channel], pool=pool)
            return channel.calls["post"] == 1

        self.wait_for(posting)
        begin = time.monotonic()
        for _ in range(3):
            self.tick(fake, [channel], pool=pool)
        self.assertLess(time.monotonic() - begin, 2.0)
        self.assertEqual(channel.calls["post"], 1)
        self.assertEqual(runner._cursor(events), "")
        gate_open.set()
        self.wait_for(lambda: runner._cursor(events) == str(items.events()[-1]["id"]))
        for _ in range(2):
            self.tick(fake, [channel], pool=pool)
        self.wait_for(lambda: not runner._slack_in_flight)
        self.assertEqual(len(channel.sent), 1)
        posted = rows.read_rows(paths.posts())[0]
        self.assertEqual([r.get("ok") for r in posted], [None, True])


class AgentEnds(TalkCase):
    """Call 6: a drop or an answer the agent records from the owner's reply is told in the thread, once."""

    def test_an_agent_drop_is_posted_once(self) -> None:
        channel, fake = self.talking()
        ref = f"{time.time() + 1:.6f}"
        fake.script = [self.agent("pi", "answer", "--ask", self.project()["ask_id"], "--key", "drop",
                                  "--reply", ref)]
        channel.replies.append(self.owner_reply("No, drop it.", ref))
        for _ in range(3):
            self.tick(fake, [channel])
        self.assertEqual(self.ran[-1][0], 0, self.ran[-1])
        # p16: the drop names what was dropped, and its state line says stopped, not "waits for acceptance".
        line = "Dropped: \"Hey EV, are the bridge loads within the limit?\" The agent read the owner's reply as a drop."
        dropped = [t for _, t in channel.sent if t.startswith("Dropped")]
        self.assertEqual([t.splitlines()[0] for t in dropped], [line])
        self.assertTrue(dropped[0].splitlines()[-1].startswith("_Now: stopped._"), dropped[0])
        self.assertEqual([e["surface"] for e in items.events() if e["kind"] == "dropped"], [items.AGENT])

    def test_an_agent_answer_to_a_question_is_an_event_and_no_post(self) -> None:
        channel, fake = self.talking()
        start = f"{time.time() - 3600:.6f}"
        fake.script = [self.begin(start)] + [self.status_turn("waiting")] * 3
        channel.replies.append(self.owner_reply("Go.", start))
        for _ in range(3):
            self.tick(fake, [channel])
        question = self.question()
        ref = f"{time.time() + 1:.6f}"
        fake.script = [self.agent("pi", "answer", "--ask", question["id"], "--reply", ref)]
        channel.replies.append(self.owner_reply("The north pier.", ref))
        for _ in range(3):
            self.tick(fake, [channel])
        self.assertEqual(self.ran[-1][0], 0, self.ran[-1])
        line = f"Recorded the owner's reply as the answer to question {question['id']}."
        # Owner ruling 2026-12-09: the agent's reply in the thread says it; the code-built line is an event only.
        self.assertEqual([t for _, t in channel.sent if "Recorded" in t], [])
        self.assertEqual([e["text"] for e in items.events() if e["kind"] == "answered"], [line])


class PageBudget(ServerCase):
    """Call 8: a budget answer on the page writes a grant, through the writer `ev pi answer --budget` uses."""

    def budget_ask(self) -> dict:
        status, row = items.raise_ask(good_ask(project=self.project["id"], kind="budget"), items.AGENT)
        self.assertEqual(status, 200, row)
        return row

    def grants(self) -> list:
        return [(r["usd"], r["source"], r["by"]) for r in rows.read_rows(paths.spend(), spend.SPEND_NEED)[0]
                if r["type"] == "grant" and r["project"] == self.project["id"]]

    def test_a_budget_answer_on_the_page_writes_the_grant_of_the_choice(self) -> None:
        ask = self.budget_ask()
        before = self.grants()
        status, text = self.post({"ask_id": ask["id"], "key": "Continue", "reason": ""})
        self.assertEqual(status, 200, text)
        self.assertEqual(self.grants(), before + [(2.5, spend.OWNER_SAID, "owner")])

    def test_the_page_grant_is_not_capped(self) -> None:
        cfg = config.load()
        cfg["budget_max_usd"] = 21
        self.assertEqual(config.save(cfg), [])
        choices = [{"key": "More", "text": "Grant 50.", "consequence": "It runs on.", "usd": 50},
                   {"key": "Stop", "text": "Stop.", "consequence": "It stops.", "usd": 0}]
        status, ask = items.raise_ask(good_ask(project=self.project["id"], kind="budget", choices=choices,
                                               pick="More"), items.AGENT)
        self.assertEqual(status, 200, ask)
        before = self.grants()
        self.assertEqual(self.post({"ask_id": ask["id"], "key": "More", "reason": ""})[0], 200)
        self.assertEqual(self.grants(), before + [(50, spend.OWNER_SAID, "owner")])

    def test_no_grant_for_a_zero_choice_or_another_kind(self) -> None:
        ask = self.budget_ask()
        before = self.grants()
        self.assertEqual(self.post({"ask_id": ask["id"], "key": "Close", "reason": ""})[0], 200)
        self.assertEqual(self.post({"ask_id": self.ask_id, "key": "Continue", "reason": ""})[0], 200)
        self.assertEqual(self.grants(), before)

    def test_page_and_agent_share_one_writer(self) -> None:
        ask = self.budget_ask()
        with mock.patch.object(items, "budget_grant", wraps=items.budget_grant) as writer:
            self.assertEqual(server.answer({"ask_id": ask["id"], "key": "Continue", "reason": ""})[0], 200)
        writer.assert_called_once_with(self.project["id"], 2.5)
        with open(cli.__file__, encoding="utf-8") as source:
            text = source.read()
        self.assertIn("items.budget_grant(row[\"id\"], args.budget)", text)
        self.assertNotIn('"source": spend.OWNER_SAID', text)


class StateToken(ServerCase):
    """Call 9: GET /api/state needs the page token, as a POST does."""

    def test_no_token_or_a_wrong_token_is_403(self) -> None:
        for token in (None, "", "wrong"):
            status, text = self.call("GET", "/api/state", X_EV_Token=token)
            self.assertEqual(status, 403, token)
            self.assertNotIn("findings", text)

    def test_the_right_token_is_200(self) -> None:
        status, text = self.call("GET", "/api/state?project=" + self.project["id"], X_EV_Token=self.token)
        self.assertEqual(status, 200, text)
        self.assertIn("findings", json.loads(text))

    def test_the_page_itself_needs_no_token_and_sends_it_on_its_state_read(self) -> None:
        status, page = self.call("GET", "/", X_EV_Token=None)
        self.assertEqual(status, 200)
        self.assertIn(self.token, page)
        self.assertIn('fetch("/api/state?project=" + encodeURIComponent(chatProject()), { cache: "no-store", '
                      'headers: { "X-EV-Token": TOKEN } })', page)


class StateDirModes(EvCase):
    """Call 10: ~/.ev is an approved place for PHI copies; its folders are 0700 and EV's new files 0600."""

    def mode(self, path) -> int:
        return stat.S_IMODE(os.stat(path).st_mode)

    def test_folders_are_0700_and_appended_files_are_0600(self) -> None:
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        root = paths.ensure()
        self.assertEqual(self.mode(root), 0o700)
        self.assertEqual(self.mode(root / "chat"), 0o700)
        rows.append(paths.events(), {"id": 1})
        rows.append(paths.chat("p1"), {"id": "c1"})
        rows.write_json(paths.cursors(), {})
        for path in (paths.events(), paths.chat("p1"), paths.cursors()):
            self.assertEqual(self.mode(path), 0o600, path)

    def test_the_log_files_are_0600(self) -> None:
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        paths.ensure()
        with mock.patch.object(cli.subprocess, "Popen") as popen:
            popen.return_value.pid = 4242
            cli._spawn("runner")
        self.assertEqual(self.mode(paths.log_file("runner")), 0o600)

    def test_private_keeps_an_existing_files_mode(self) -> None:
        paths.ensure()
        path = paths.home() / "x.jsonl"
        path.write_text("")
        os.chmod(path, 0o640)
        paths.private(path)
        self.assertEqual(self.mode(path), 0o640)


class NoLinear(EvCase):
    """Call 11: the Linear gate kind is removed; config refuses it with a clear line."""

    def test_config_refuses_a_linear_gate(self) -> None:
        cfg = config.load()
        cfg["gates"] = [{"kind": "linear", "channel": "ENG", "owner_user_id": "U0001", "post": False}]
        problems = config.validate(cfg)
        self.assertIn("gates[0].kind: the Linear gate is not built (it was an unfinished stub and is removed); "
                      "use slack.", problems)

    def test_channels_make_refuses_linear(self) -> None:
        with self.assertRaisesRegex(ValueError, "gate.kind"):
            channels.make({**GATE, "kind": "linear"}, config.DEFAULTS, FakeDriver(config.DEFAULTS))
        self.assertEqual(set(channels.KINDS), {"slack"})

    def test_an_unhashable_kind_is_a_problem_not_an_error(self) -> None:
        cfg = config.load()
        cfg["gates"] = [{"kind": ["linear"], "channel": "ENG", "owner_user_id": "U0001", "post": False}]
        self.assertTrue(any(p.startswith("gates[0].kind:") for p in config.validate(cfg)))


if __name__ == "__main__":
    import unittest
    unittest.main()
