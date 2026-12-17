"""Tests of the `ev` commands, run in-process through cli.main. No real `claude` call."""
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import ev
from ev import asks, cli, config, daemons, driver, items, paths, rows
from ev.channels import slack as slack_channel
from tests.fakes import EvCase, good_ask, good_intake

ROOT = Path(__file__).resolve().parent.parent

INIT_EVENT = {
    "type": "system", "subtype": "init", "session_id": "s",
    "tools": ["Bash", "Read", "mcp__claude_ai_Slack__slack_read_channel", "mcp__claude_ai_Slack__slack_read_thread",
              "mcp__claude_ai_Slack__slack_search_channels", "mcp__claude_ai_Slack__slack_send_message",
              "mcp__other_Slack__slack_send_message", "mcp__claude_ai_Tides__read_table"],
    "mcp_servers": [{"name": "other Slack", "status": "connected"},
                    {"name": "claude.ai Slack", "status": "connected"},
                    {"name": "claude.ai Tides", "status": "connected"}],
}


class CliCase(EvCase):
    def setUp(self) -> None:
        super().setUp()
        for name in ("EV_PROJECT", "EV_TOKEN", "EV_DESK_TOKEN"):
            old = os.environ.pop(name, None)
            if old is not None:
                self.addCleanup(os.environ.__setitem__, name, old)
        self.addCleanup(lambda: [os.environ.pop(n, None) for n in ("EV_PROJECT", "EV_TOKEN", "EV_DESK_TOKEN")])

    def ev(self, *argv: str, stdin: str | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        patch = mock.patch("sys.stdin", io.StringIO(stdin)) if stdin is not None else contextlib.nullcontext()
        with patch, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def init(self) -> None:
        code, _, err = self.ev("init", "--repo", str(self.repo), "--no-slack-probe")
        self.assertEqual(code, 0, err)

    def make_project(self, text: str = "How late is the north pier tide?") -> dict:
        """An accepted project in self.repo, made through the writers."""
        if not paths.config().exists():
            self.init()
        status, ask = items.add_item_with_intake({"gate": "manual", "ref": "", "author_id": "", "author": "owner",
                                                  "text": text, "link": ""})
        self.assertEqual(status, 200, ask)
        status, answer = rows.end_ask(ask["id"], "answer", "accept", by="owner", via="cli")
        self.assertEqual(status, 200, answer)
        status, project = items.accept(ask, answer, config.load())
        self.assertEqual(status, 200, project)
        return project

    def as_pi(self, project: dict, token: str | None = None) -> None:
        os.environ["EV_PROJECT"] = project["id"]
        os.environ["EV_TOKEN"] = project["token"] if token is None else token

    def write_json(self, name: str, data) -> str:
        path = self.tmp / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def asks_of(self, project: str) -> list[dict]:
        found, _ = rows.read_rows(paths.asks())
        return [a for a in found if a.get("project") == project]

    def spend_rows(self) -> list[dict]:
        return rows.read_rows(paths.spend())[0]

    def live_child(self, *argv: str) -> subprocess.Popen:
        child = subprocess.Popen(list(argv), start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def end() -> None:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        self.addCleanup(end)
        return child


class InitTest(CliCase):
    def test_init_writes_config(self):
        self.init()
        cfg = json.loads(paths.config().read_text())
        self.assertEqual(cfg["repos"], [str(self.repo)])
        self.ev("init", "--repo", str(self.repo), "--no-slack-probe")
        self.assertEqual(config.load()["repos"], [str(self.repo)])

    def test_init_refuses_path_that_is_not_a_git_work_tree(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        code, out, err = self.ev("init", "--repo", str(plain), "--no-slack-probe")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Refused, nothing was written: "), err)
        self.assertIn("not a git work tree", err)
        self.assertFalse(paths.config().exists())

    def test_init_slack_flags_make_a_gate_post_off(self):
        code, _, err = self.ev("init", "--repo", str(self.repo), "--slack-channel", "C0000000001",
                               "--slack-mention", "@EV", "--slack-owner-id", "U0000000001", "--no-slack-probe")
        self.assertEqual(code, 0, err)
        gate = config.find_gate(config.load(), "slack", "C0000000001")
        self.assertEqual(gate, {"kind": "slack", "channel": "C0000000001", "mention": "@EV",
                                "owner_user_id": "U0000000001", "post": False})
        self.ev("init", "--slack-channel", "C0000000001", "--slack-post", "--no-slack-probe")
        cfg = config.load()
        self.assertEqual(len(cfg["gates"]), 1)
        self.assertTrue(cfg["gates"][0]["post"])

    def test_slack_flag_with_no_channel_is_refused(self):
        for flags in (["--slack-owner-id", "U1"], ["--slack-mention", "@EV"], ["--slack-post"]):
            code, _, err = self.ev("init", "--repo", str(self.repo), *flags, "--no-slack-probe")
            self.assertEqual(code, 1, flags)
            self.assertTrue(err.startswith("Refused, nothing was written: --slack-channel"), err)
        self.assertFalse(paths.config().exists())

    def test_decision_skill_that_does_not_exist_is_refused(self):
        code, _, err = self.ev("init", "--repo", str(self.repo), "--decision-skill", str(self.tmp / "no-skill"),
                               "--no-slack-probe")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Refused, nothing was written: --decision-skill"), err)
        self.assertFalse(paths.config().exists())

    def test_show_writes_nothing(self):
        code, out, _ = self.ev("init", "--show")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["port"], config.DEFAULTS["port"])
        self.assertFalse(paths.config().exists())

    def test_probe_stores_the_connector(self):
        turn = driver.Turn(ok=True, text="ok", init=INIT_EVENT)
        with mock.patch.object(driver.ClaudeCliDriver, "one_shot", return_value=turn) as shot:
            code, out, err = self.ev("init", "--repo", str(self.repo), "--slack-channel", "C1",
                                     "--slack-owner-id", "U1")
        self.assertEqual(code, 0, err)
        opts = shot.call_args.args[2]
        self.assertEqual((opts.mcp, opts.tools), ("inherit", ""))
        self.assertEqual(config.load()["slack"]["server_key"], "claude_ai_Slack")

    def test_probe_failure_keeps_the_gate(self):
        with mock.patch.object(driver.ClaudeCliDriver, "one_shot", return_value=driver.Turn(ok=False, error="x")):
            code, out, _ = self.ev("init", "--slack-channel", "C1", "--slack-owner-id", "U1")
        self.assertEqual(code, 0)
        self.assertIn("ev doctor", out)
        self.assertEqual(len(config.load()["gates"]), 1)


class SlackFromInitTest(CliCase):
    def test_picks_connected_claude_ai_server_and_its_tools(self):
        found = cli.slack_from_init(INIT_EVENT)
        self.assertEqual(found, {
            "server_key": "claude_ai_Slack",
            "read_tools": ["mcp__claude_ai_Slack__slack_read_channel", "mcp__claude_ai_Slack__slack_read_thread"],
            "send_tool": "mcp__claude_ai_Slack__slack_send_message"})

    def test_tool_names_come_from_the_slack_channel(self):
        self.assertFalse(hasattr(cli, "SLACK_READ") or hasattr(cli, "SLACK_SEND"))
        event = {"tools": ["mcp__claude_ai_Slack__tide_read_a", "mcp__claude_ai_Slack__tide_read_b",
                           "mcp__claude_ai_Slack__tide_send", "mcp__claude_ai_Slack__slack_send_message"],
                 "mcp_servers": [{"name": "claude.ai Slack", "status": "connected"}]}
        with mock.patch.multiple(slack_channel, READ_CHANNEL="tide_read_a", READ_THREAD="tide_read_b",
                                 SEND="tide_send"):
            found = cli.slack_from_init(event)
            self.assertEqual(cli.slack_missing(found), [])
        self.assertEqual(found["read_tools"], ["mcp__claude_ai_Slack__tide_read_a", "mcp__claude_ai_Slack__tide_read_b"])
        self.assertEqual(found["send_tool"], "mcp__claude_ai_Slack__tide_send")

    def test_none_without_a_slack_server(self):
        event = {"tools": ["mcp__claude_ai_Tides__read_table"],
                 "mcp_servers": [{"name": "claude.ai Tides", "status": "connected"}]}
        self.assertIsNone(cli.slack_from_init(event))

    def test_ignores_a_needs_auth_server(self):
        event = {"tools": [], "mcp_servers": [{"name": "claude.ai Slack", "status": "needs-auth"}]}
        self.assertIsNone(cli.slack_from_init(event))


class ItemAskSpendTest(CliCase):
    def test_item_add_makes_one_intake_ask(self):
        code, out, err = self.ev("item", "add", "--text", "Are the bridge loads within the limit?")
        self.assertEqual(code, 0, err)
        found = self.asks_of("intake")
        self.assertEqual(len(found), 1)
        self.assertIn(found[0]["id"], out)

    def test_item_add_empty_text_refused(self):
        code, _, err = self.ev("item", "add", "--text", "  ")
        self.assertEqual(code, 1)
        self.assertIn("Refused, nothing was written", err)
        self.assertEqual(self.lines(paths.asks()), [])
        self.assertEqual(self.lines(paths.items()), [])

    def test_ask_add_good_file(self):
        project = self.make_project()
        code, out, err = self.ev("ask", "add", self.write_json("a.json", good_ask(project=project["id"])))
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.asks_of(project["id"])), 1)

    def test_ask_add_bad_file_refused(self):
        project = self.make_project()
        bad = good_ask(project=project["id"])
        del bad["why_now"]
        code, _, err = self.ev("ask", "add", self.write_json("a.json", bad))
        self.assertEqual(code, 1)
        self.assertIn("why_now", err)
        self.assertEqual(self.asks_of(project["id"]), [])

    def test_ask_withdraw_needs_a_reason(self):
        project = self.make_project()
        self.ev("ask", "add", self.write_json("a.json", good_ask(project=project["id"])))
        ask_id = self.asks_of(project["id"])[0]["id"]
        before = len(self.lines(paths.decisions()))
        code, _, err = self.ev("ask", "withdraw", ask_id)
        self.assertEqual(code, 1)
        self.assertEqual(len(self.lines(paths.decisions())), before)
        code, _, err = self.ev("ask", "withdraw", ask_id, "--reason", "The gauge was moved.")
        self.assertEqual(code, 0, err)

    def test_ask_check_returns_1_on_a_changed_source(self):
        project = self.make_project()
        self.ev("ask", "add", self.write_json("a.json", good_ask(project=project["id"])))
        self.assertEqual(self.ev("ask", "check")[0], 0)
        (self.repo / "notes" / "findings.md").write_text("changed\nlines\n", encoding="utf-8")
        code, out, _ = self.ev("ask", "check")
        self.assertEqual(code, 1)
        self.assertIn("source changed", out)

    def test_spend_add_refuses_a_grant_not_by_the_owner(self):
        code, _, err = self.ev("spend", "add", "--project", "p1", "--type", "grant", "--usd", "5",
                               "--source", "owner said", "--by", "pi")
        self.assertEqual(code, 1)
        self.assertIn("grant", err)
        self.assertEqual(self.spend_rows(), [])

    def test_spend_add_refuses_a_bad_source(self):
        code, _, err = self.ev("spend", "add", "--project", "p1", "--type", "spend", "--usd", "1",
                               "--source", "somewhere")
        self.assertEqual(code, 1)
        self.assertEqual(self.spend_rows(), [])
        code, _, err = self.ev("spend", "add", "--project", "p1", "--type", "spend", "--usd", "1",
                               "--source", "owner said")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.ev("spend", "check")[0], 0)

    def test_finding_add_by_owner(self):
        project = self.make_project()
        code, _, err = self.ev("finding", "add", "--project", project["id"], "--text", "The tide came late.",
                               "--sure", "strong", "--source", "notes/findings.md:1")
        self.assertEqual(code, 0, err)
        self.assertEqual(items.findings()[0]["by"], "owner")

    def test_unsafe_project_name_is_a_refusal(self):
        code, _, err = self.ev("finding", "add", "--project", "../x", "--text", "t", "--sure", "strong",
                               "--source", "s")
        self.assertEqual(code, 1)
        self.assertIn("Refused", err)
        with mock.patch.object(items, "add_finding", side_effect=ValueError("project: not a safe name: '../x'")):
            code, _, err = self.ev("finding", "add", "--project", "../x", "--text", "t", "--sure", "strong",
                                   "--source", "s")
        self.assertEqual(code, 1)
        self.assertIn("Refused, nothing was written: project: not a safe name", err)


class PiTest(CliCase):
    def test_pi_ask_fixes_project_and_by(self):
        project = self.make_project()
        other = self.make_project("Bridge loads")
        self.as_pi(project)
        code, out, err = self.ev("pi", "ask", self.write_json("a.json", good_ask(project=other["id"], by="owner")))
        self.assertEqual(code, 0, err)
        written = self.asks_of(project["id"])
        self.assertEqual(len(written), 1)
        self.assertEqual((written[0]["by"], written[0]["pick_by"]), ("pi", "pi"))
        self.assertEqual(self.asks_of(other["id"]), [])

    def test_pi_ask_refuses_intake(self):
        project = self.make_project()
        self.as_pi(project)
        before = len(self.lines(paths.asks()))
        code, _, err = self.ev("pi", "ask", self.write_json("a.json", good_intake()))
        self.assertEqual(code, 1)
        self.assertIn("a PI cannot raise an intake ask", err)
        self.assertEqual(len(self.lines(paths.asks())), before)

    def test_pi_ask_refuses_a_wrong_token(self):
        project = self.make_project()
        self.as_pi(project, token="0" * 32)
        code, _, err = self.ev("pi", "ask", self.write_json("a.json", good_ask()))
        self.assertEqual(code, 1)
        self.assertIn("EV_TOKEN", err)
        self.assertEqual(self.asks_of(project["id"]), [])

    def test_pi_ask_refuses_a_missing_token(self):
        project = self.make_project()
        os.environ["EV_PROJECT"] = project["id"]
        code, _, err = self.ev("pi", "ask", self.write_json("a.json", good_ask()))
        self.assertEqual(code, 1)
        self.assertEqual(self.asks_of(project["id"]), [])

    def test_pi_ask_refuses_replacing_another_projects_ask(self):
        project = self.make_project()
        other = self.make_project("Bridge loads")
        self.ev("ask", "add", self.write_json("o.json", good_ask(project=other["id"])))
        theirs = self.asks_of(other["id"])[0]["id"]
        self.as_pi(project)
        code, _, err = self.ev("pi", "ask", self.write_json("a.json", good_ask()), "--replaces", theirs)
        self.assertEqual(code, 1)
        self.assertIn("--replaces", err)
        self.assertEqual(self.asks_of(project["id"]), [])
        self.assertFalse(any(theirs in line for line in self.lines(paths.decisions())))

    def test_pi_ask_replaces_its_own_ask(self):
        project = self.make_project()
        self.as_pi(project)
        self.ev("pi", "ask", self.write_json("a.json", good_ask()))
        first = self.asks_of(project["id"])[0]["id"]
        code, _, err = self.ev("pi", "ask", self.write_json("b.json", good_ask()), "--replaces", first)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.asks_of(project["id"])), 2)

    def test_pi_ask_refuses_a_proxy_pick_label(self):
        project = self.make_project()
        self.as_pi(project)
        code, _, err = self.ev("pi", "ask", self.write_json("a.json", good_ask(pick_by="owner-skill proxy")))
        self.assertEqual(code, 1)
        self.assertIn("pick_by", err)
        self.assertEqual(self.asks_of(project["id"]), [])

    def test_pi_ask_pick_by_is_forced(self):
        project = self.make_project()
        self.as_pi(project)
        code, _, err = self.ev("pi", "ask", self.write_json("a.json", good_ask(pick_by="none")))
        self.assertEqual(code, 0, err)
        no_pick = good_ask(pick="", why="", would_change="", pick_by="pi")
        code, _, err = self.ev("pi", "ask", self.write_json("b.json", no_pick))
        self.assertEqual(code, 0, err)
        self.assertEqual([a["pick_by"] for a in self.asks_of(project["id"])], ["pi", "none"])

    def test_pi_spend_refuses_grant(self):
        project = self.make_project()
        self.as_pi(project)
        before = len(self.spend_rows())
        code, _, err = self.ev("pi", "spend", "--usd", "5", "--source", "owner said", "--type", "grant")
        self.assertEqual(code, 1)
        self.assertIn("a PI cannot grant", err)
        self.assertEqual(len(self.spend_rows()), before)

    def test_pi_spend_refuses_by(self):
        project = self.make_project()
        self.as_pi(project)
        before = len(self.spend_rows())
        code, _, err = self.ev("pi", "spend", "--usd", "1", "--source", "owner said", "--by", "owner")
        self.assertEqual(code, 1)
        self.assertEqual(len(self.spend_rows()), before)

    def test_pi_spend_writes_by_pi(self):
        project = self.make_project()
        self.as_pi(project)
        code, _, err = self.ev("pi", "spend", "--usd", "1.5", "--source", "notes/findings.md:1")
        self.assertEqual(code, 0, err)
        row = self.spend_rows()[-1]
        self.assertEqual((row["project"], row["type"], row["by"], row["usd"]), (project["id"], "spend", "pi", 1.5))

    def test_pi_finding_writes(self):
        project = self.make_project()
        self.as_pi(project)
        code, _, err = self.ev("pi", "finding", "--text", "The tide came late.", "--sure", "moderate",
                               "--source", "notes/findings.md:1")
        self.assertEqual(code, 0, err)
        row = items.findings()[-1]
        self.assertEqual((row["project"], row["by"]), (project["id"], "pi"))

    def test_pi_note_writes(self):
        project = self.make_project()
        self.as_pi(project)
        code, _, err = self.ev("pi", "note", "--text", "Owner said: look at the south pier first.")
        self.assertEqual(code, 0, err)
        row = items.chat(project["id"])[-1]
        self.assertEqual(row["from"], "pi")
        self.assertTrue(row["text"].startswith("Note: "))

    def test_pi_guard_refuses_push_to_main(self):
        hook = {"tool_name": "Bash", "tool_input": {"command": "git push origin main"}, "cwd": str(self.repo)}
        code, _, err = self.ev("pi", "guard", stdin=json.dumps(hook))
        self.assertEqual(code, 2)
        self.assertIn("EV:", err)

    def test_pi_guard_allows_git_status(self):
        hook = {"tool_name": "Bash", "tool_input": {"command": "git status"}, "cwd": str(self.repo)}
        code, _, err = self.ev("pi", "guard", stdin=json.dumps(hook))
        self.assertEqual((code, err), (0, ""))


CLOSE_CHOICES = [{"key": "close_project", "text": "Close the project.", "consequence": "The project is done.", "usd": 0},
                 {"key": "continue", "text": "Keep it open.", "consequence": "The agent goes on.", "usd": 0}]


class OwnerControlTest(CliCase):
    """Design 3.1 C2, 3.2 R4-R5, 3.3 T6, 3.4 S5: what only the owner may do, and the scope question's room."""

    def runner_ask(self, project: dict, kind: str = "close", choices=None) -> dict:
        status, ask = items.raise_ask(asks.runner_ask(project["id"], kind, "Close it?", "The agent says done.",
                                                      choices=choices), items.RUNNER)
        self.assertEqual(status, 200, ask)
        return ask

    def answer(self, ask: dict, key: str) -> tuple[int, str, str]:
        return self.ev("pi", "answer", "--ask", ask["id"], "--key", key, "--reply", "1700.30")

    def test_pi_answer_refuses_close_project_on_the_runner_close_ask(self):
        project = self.make_project()
        ask = self.runner_ask(project, choices=CLOSE_CHOICES)
        self.as_pi(project)
        before = len(self.lines(paths.decisions()))
        code, _, err = self.answer(ask, "close_project")
        self.assertEqual(code, 1)
        self.assertIn(cli.OWNER_CLOSES, err)
        self.assertIn("they answer on the page, or type `close` or `stop`", err)
        self.assertIn("where EV reads the owner's words", err)
        self.assertEqual(len(self.lines(paths.decisions())), before)

    def old_pi_ask(self, choices: list, pick: str) -> None:
        """A PI ask written before 0.4.4, when `ev pi ask` still took EV's own keys (asks.EV_KEYS)."""
        with mock.patch.object(asks, "EV_KEYS", ()):
            code, _, err = self.ev("pi", "ask", self.write_json("a.json", good_ask(choices=choices, pick=pick)))
        self.assertEqual(code, 0, err)

    def test_pi_ask_refuses_evs_own_keys(self):
        project = self.make_project()
        self.as_pi(project)
        for key in ("close_project", "stop"):
            choices = [{**CLOSE_CHOICES[0], "key": key}, CLOSE_CHOICES[1]]
            code, _, err = self.ev("pi", "ask", self.write_json("a.json", good_ask(choices=choices, pick="continue")))
            self.assertEqual(code, 1)
            self.assertIn(f"choices[0].key: {key} is EV's own key", err)
        self.assertEqual(self.asks_of(project["id"]), [])

    def test_pi_answer_refuses_close_project_on_any_ask(self):
        project = self.make_project()
        self.as_pi(project)
        self.old_pi_ask(CLOSE_CHOICES, "close_project")
        ask = self.asks_of(project["id"])[0]
        code, _, err = self.answer(ask, "close_project")
        self.assertEqual(code, 1)
        self.assertIn(cli.OWNER_CLOSES, err)

    def test_pi_answer_refuses_stop_on_a_runner_ask_only(self):
        project = self.make_project()
        ask = self.runner_ask(project, kind="stopped")
        self.as_pi(project)
        code, _, err = self.answer(ask, "stop")
        self.assertEqual(code, 1)
        self.assertIn(cli.OWNER_CLOSES, err)
        self.old_pi_ask([{"key": "stop", "text": "Stop the round.", "consequence": "The round ends.", "usd": 0},
                         {"key": "more", "text": "One more week.", "consequence": "More readings.", "usd": 0}], "stop")
        own = next(a for a in self.asks_of(project["id"]) if a["by"] == "pi")
        code, _, err = self.answer(own, "stop")
        self.assertEqual(code, 1)
        self.assertNotIn(cli.OWNER_CLOSES, err)
        self.assertIn("--reply", err)

    def closed(self, kind: str = "done") -> dict:
        project = self.make_project()
        items.close_project(project["id"], kind, "word:1700.30")
        self.assertEqual(items.projects()[project["id"]]["state"], kind)
        return project

    def test_restart_reopens_a_done_project(self):
        project = self.closed()
        code, out, err = self.ev("restart", project["id"], "--text", "Now the south pier.")
        self.assertEqual(code, 0, err)
        self.assertIn("is start", out)
        self.assertEqual(items.projects()[project["id"]]["state"], "start")
        self.assertEqual(items.chat(project["id"])[-1]["text"], "Now the south pier.")

    def test_restart_of_a_running_project_is_refused_with_the_reason(self):
        project = self.make_project()
        code, _, err = self.ev("restart", project["id"])
        self.assertEqual(code, 1)
        self.assertIn("only a done or stopped project restarts", err)

    def test_restart_is_refused_for_an_ev_agent(self):
        project = self.closed("stopped")
        for name in ("EV_TOKEN", "EV_DESK_TOKEN"):
            with mock.patch.dict(os.environ, {name: "a" * 32}):
                code, _, err = self.ev("restart", project["id"])
            self.assertEqual(code, 1, name)
            self.assertIn("only the owner runs this command; you are an EV agent", err)
            self.assertEqual(items.projects()[project["id"]]["state"], "stopped")

    def test_ask_withdraw_is_refused_for_an_ev_agent(self):
        project = self.make_project()
        self.ev("ask", "add", self.write_json("a.json", good_ask(project=project["id"])))
        ask_id = self.asks_of(project["id"])[0]["id"]
        before = len(self.lines(paths.decisions()))
        for name in ("EV_TOKEN", "EV_DESK_TOKEN"):
            with mock.patch.dict(os.environ, {name: "a" * 32}):
                code, _, err = self.ev("ask", "withdraw", ask_id, "--reason", "The gauge was moved.")
            self.assertEqual(code, 1, name)
            self.assertIn("only the owner runs this command; you are an EV agent", err)
        self.assertEqual(len(self.lines(paths.decisions())), before)

    def question(self, text: str, scope: bool = False) -> tuple[int, str, str]:
        return self.ev("pi", "question", "--ask", text, "--why", "It picks the pier.", *(["--scope"] if scope else []))

    def test_a_scope_question_may_be_2500_characters_and_others_600(self):
        project = self.make_project()
        self.as_pi(project)
        code, _, err = self.question("x" * (asks.MAX_SCOPE_ASK + 1), scope=True)
        self.assertEqual(code, 1)
        self.assertIn(f"a scope question has at most {asks.MAX_SCOPE_ASK} characters", err)
        code, _, err = self.question("x" * (asks.MAX_QUESTION_ASK + 1))
        self.assertEqual(code, 1)
        self.assertIn(f"a question has at most {asks.MAX_QUESTION_ASK} characters", err)
        self.assertEqual(self.asks_of(project["id"]), [])
        code, _, err = self.question("1. Which pier?\n2. Which weeks?\n" + "x" * 2400, scope=True)
        self.assertEqual(code, 0, err)
        row = self.asks_of(project["id"])[0]
        self.assertTrue(row["scope"])
        self.assertIn("\n2. Which weeks?", row["ask"])

    def test_one_live_scope_question_outside_the_cap_of_two(self):
        project = self.make_project()
        self.as_pi(project)
        for text in ("Which pier?", "Which weeks?"):
            self.assertEqual(self.question(text)[0], 0)
        code, _, err = self.question("1. Which gauge?", scope=True)
        self.assertEqual(code, 0, err)
        code, _, err = self.question("1. Which tide table?", scope=True)
        self.assertEqual(code, 1)
        self.assertIn("already has a live scope question", err)
        code, _, err = self.question("Which year?")
        self.assertEqual(code, 1)
        self.assertIn("already has 2 live questions", err)
        self.assertEqual(len(self.asks_of(project["id"])), 3)

    def test_pi_finding_cap_is_600_or_1500_with_a_table_and_a_table_keeps_its_lines(self):
        project = self.make_project()
        self.as_pi(project)
        code, _, err = self.ev("pi", "finding", "--text", "x" * (items.MAX_FINDING + 1), "--sure", "weak",
                               "--source", "notes/findings.md:1")
        self.assertEqual(code, 1)
        self.assertIn(f"--text: a finding has at most {items.MAX_FINDING} characters", err)
        table = "The tide came late at both piers.\n\n| pier | late |\n|---|---|\n| north | 12 min |\n"
        code, _, err = self.ev("pi", "finding", "--text", table + "| x |\n" * 300, "--sure", "weak",
                               "--source", "notes/findings.md:1")
        self.assertEqual(code, 1)
        self.assertIn(f"at most {items.MAX_FINDING_TABLE} characters", err)
        self.assertEqual(items.findings(), [])
        long_table = table + "| south | 9 min |\n" * 40
        self.assertGreater(len(long_table), items.MAX_FINDING)
        code, _, err = self.ev("pi", "finding", "--text", long_table, "--sure", "moderate",
                               "--source", "notes/findings.md:1")
        self.assertEqual(code, 0, err)
        self.assertEqual(items.findings()[-1]["text"], long_table.strip())


class OpsTest(CliCase):
    def doctor(self) -> tuple[int, str]:
        with mock.patch.object(cli, "claude_version", return_value=driver.TESTED_CLI):
            code, out, _ = self.ev("doctor")
        return code, out

    def test_doctor_names_a_slack_gate_that_is_not_set_up(self):
        self.ev("init", "--repo", str(self.repo), "--slack-channel", "C1", "--slack-owner-id", "U1",
                "--no-slack-probe")
        code, out = self.doctor()
        lines = out.splitlines()
        self.assertTrue(all(line.startswith(("pass  ", "FAIL  ")) for line in lines), out)
        self.assertIn("pass  config", lines)
        self.assertIn(f"pass  repo {self.repo}", lines)
        self.assertTrue(any(line.startswith("FAIL  slack gate C1: Slack is not set up") for line in lines), out)
        self.assertEqual(code, 1)

    def test_doctor_passes_a_good_home(self):
        self.init()
        code, out = self.doctor()
        failed = [line for line in out.splitlines() if line.startswith("FAIL")]
        if (ROOT / "ev" / "prompts" / "pi.md").is_file():
            self.assertEqual((code, failed), (0, []))
        else:
            self.assertEqual(failed, ["FAIL  ev/prompts/pi.md: missing"])

    def test_doctor_returns_1_on_a_config_problem(self):
        self.init()
        data = json.loads(paths.config().read_text())
        data["max_agents"] = 50
        paths.config().write_text(json.dumps(data))
        code, out = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("FAIL  config: max_agents", out)

    def test_doctor_reports_bad_lines_of_posts_turns_and_agent_sessions(self):
        self.init()
        for path in (paths.posts(), paths.turns(), paths.agent_sessions()):
            path.write_text("{not json\n", encoding="utf-8")
        code, out = self.doctor()
        self.assertEqual(code, 1)
        for name in ("posts.jsonl", "turns.jsonl", "agent_sessions.jsonl"):
            self.assertIn(f"FAIL  runner: bad line: {name} line 1 (not JSON)", out.splitlines())

    def test_run_refuses_a_config_with_a_problem(self):
        self.init()
        data = json.loads(paths.config().read_text())
        data["max_agents"] = 50
        paths.config().write_text(json.dumps(data))
        with mock.patch("ev.runner.run", side_effect=AssertionError("the runner ran")), \
                mock.patch.object(cli.logging, "basicConfig"):
            code, _, err = self.ev("run")
        self.assertEqual(code, 1)
        self.assertIn("Refused, nothing was written: config: max_agents", err)

    def test_run_and_serve_set_up_the_log_format(self):
        self.init()
        for command, target in (("run", "ev.runner.run"), ("serve", "ev.server.serve")):
            with mock.patch(target, return_value=0), mock.patch.object(cli.logging, "basicConfig") as setup:
                self.assertEqual(self.ev(command)[0], 0, command)
            setup.assert_called_once_with(level=cli.logging.INFO,
                                          format="%(asctime)s %(levelname)s %(name)s %(message)s")

    def test_is_ours_is_false_for_pid_0_and_1(self):
        with mock.patch.object(daemons.os, "kill"), \
                mock.patch.object(daemons, "command_of", return_value="python3 -m ev run"):
            self.assertTrue(daemons.is_ours(4242))
            self.assertFalse(daemons.is_ours(0))
            self.assertFalse(daemons.is_ours(1))

    def test_stop_kills_a_turn_pid_only_when_it_is_a_turn_process(self):
        rows.append(paths.turns(), {"turn_id": "t1", "project": "p1", "session_id": "s", "purpose": "x", "pid": 4242,
                                    "started": rows.now()})
        rows.append(paths.turns(), {"turn_id": "t2", "project": "p1", "session_id": "s", "purpose": "x", "pid": 4343,
                                    "started": rows.now()})
        with mock.patch.object(daemons, "command_of", return_value="claude -p continue"), \
                mock.patch.object(driver, "is_turn_process", side_effect=lambda pid: pid == 4343), \
                mock.patch.object(driver, "kill_group") as kill:
            self.assertEqual(self.ev("stop")[0], 0)
        self.assertEqual([c.args[0] for c in kill.call_args_list], [4343])
        self.assertEqual(driver.live_turns(), [])

    def test_status_on_an_empty_home(self):
        code, out, err = self.ev("status")
        self.assertEqual(code, 0, err)
        self.assertIn("runner: off", out)
        self.assertIn("http://127.0.0.1:", out)

    def test_stop_with_no_pid_files(self):
        self.assertEqual(self.ev("stop")[0], 0)
        self.assertEqual(self.ev("stop")[0], 0)

    def test_stop_ends_live_turns(self):
        rows.append(paths.turns(), {"turn_id": "t1", "project": "p1", "session_id": "s", "purpose": "x", "pid": 0,
                                    "started": rows.now()})
        self.assertEqual(self.ev("stop")[0], 0)
        self.assertEqual(driver.live_turns(), [])
        self.assertEqual(driver.turns()["t1"]["error"], "stopped by ev stop")

    def test_stop_does_not_kill_a_pid_that_is_not_ours(self):
        paths.ensure()
        child = self.live_child("sleep", "30")
        paths.pid_file("run").write_text(f"{child.pid}\n")
        self.assertEqual(self.ev("stop")[0], 0)
        time.sleep(0.2)
        self.assertIsNone(child.poll())
        self.assertFalse(paths.pid_file("run").exists())

    def test_start_does_not_start_a_second_one(self):
        paths.ensure()
        child = self.live_child(sys.executable, "-c", "import time; time.sleep(30)", "-m", "ev")
        for name in daemons.DAEMONS:
            paths.pid_file(name).write_text(f"{child.pid}\n")
        with mock.patch.object(cli, "_spawn", side_effect=AssertionError("started a second one")):
            code, out, err = self.ev("start")
        self.assertEqual(code, 0, err)
        self.assertIn("run: already running", out)
        self.assertIn("http://127.0.0.1:", out)

    def test_launch_argv(self):
        argv, env = cli.launch("run")
        self.assertEqual(argv, [sys.executable, "-m", "ev", "run"])
        self.assertEqual(env["PYTHONPATH"], str(ev.root()))
        self.assertEqual(env["EV_HOME"], str(self.home))


class BinTest(CliCase):
    def run_bin(self, program: Path) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["EV_HOME"] = str(self.home)
        return subprocess.run([str(program), "init", "--show"], env=env, cwd=str(self.tmp), capture_output=True,
                              text=True, timeout=60, stdin=subprocess.DEVNULL)

    def test_bin_ev_runs(self):
        done = self.run_bin(ROOT / "bin" / "ev")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('"repos"', done.stdout)

    def test_bin_ev_runs_through_a_symlink(self):
        link = self.tmp / "ev-link"
        link.symlink_to(ROOT / "bin" / "ev")
        done = self.run_bin(link)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('"repos"', done.stdout)
