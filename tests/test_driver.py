"""Tests of ev.driver. Run: python3 -m unittest tests.test_driver

No real `claude`: a FakeDriver, and a stub executable that prints a recorded stream (invented text,
the event shapes of the installed CLI) and records its argv, cwd and env.
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import ev
from ev import config, driver, paths
from ev.driver import ClaudeCliDriver, FakeDriver, SessionOpts, Turn
from tests.fakes import EvCase

SID = "{SID}"

STUB = r'''#!/usr/bin/env python3
import json, os, subprocess, sys, time
argv = sys.argv[1:]
flag = "--session-id" if "--session-id" in argv else "--resume"
sid = argv[argv.index(flag) + 1]
home = os.environ["EV_HOME"]
def seen(name):
    path = os.path.join(home, name)
    return open(path).read() if os.path.exists(path) else ""
record = {"argv": argv, "cwd": os.getcwd(), "listing": sorted(os.listdir(".")),
          "turns_seen": seen("turns.jsonl"), "sessions_seen": seen("agent_sessions.jsonl"),
          "env": {k: os.environ.get(k) for k in ("EV_PROJECT", "EV_TOKEN", "EV_HOME", "PATH")}}
with open(os.path.join(os.environ["STUB_DIR"], "record.json"), "w") as out:
    json.dump(record, out)
marker = os.environ.get("STUB_MARKER")
if marker:
    subprocess.Popen([sys.executable, "-c",
                      "import sys, time; time.sleep(3); open(sys.argv[1], 'w').write('late')", marker],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(float(os.environ.get("STUB_SLEEP", "0")))
stream = os.environ.get("STUB_STREAM")
if stream:
    for line in open(stream):
        sys.stdout.write(line.replace("{SID}", sid))
sys.stdout.flush()
sys.stderr.write("stub done\n")
sys.exit(int(os.environ.get("STUB_EXIT", "0")))
'''


def init_event(session_id: str = SID) -> dict:
    return {"type": "system", "subtype": "init", "session_id": session_id, "cwd": "/tmp/x", "model": "m",
            "permissionMode": "dontAsk", "tools": ["Bash", "Read"], "mcp_servers": [],
            "claude_code_version": driver.TESTED_CLI}


def assistant(content: list, usage: tuple, parent: str | None = None) -> dict:
    return {"type": "assistant", "parent_tool_use_id": parent, "session_id": SID,
            "message": {"role": "assistant", "content": content,
                        "usage": {"input_tokens": usage[0], "cache_creation_input_tokens": usage[1],
                                  "cache_read_input_tokens": usage[2], "output_tokens": 4}}}


def tool_result(use_id: str, content, parent: str | None = None) -> dict:
    return {"type": "user", "parent_tool_use_id": parent,
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": use_id,
                                                     "content": content, "is_error": False}]},
            "tool_use_result": {"stdout": "x"}}


def result(text: str = "Tides read.", is_error: bool = False) -> dict:
    return {"type": "result", "subtype": "success", "is_error": is_error, "result": text, "session_id": SID,
            "num_turns": 2, "permission_denials": [], "usage": {}, "total_cost_usd": 0.002}


def good_events(compact: bool = False) -> list:
    events = [
        init_event(),
        {"type": "system", "subtype": "thinking_tokens", "tokens": 12},
        {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}},
        {"type": "tide_gauge_event", "level": 3},
        assistant([{"type": "thinking", "thinking": "check the gauge"},
                   {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "echo hello"}}],
                  (2, 100, 1000)),
        tool_result("toolu_1", "hello"),
    ]
    if compact:
        events.append({"type": "system", "subtype": "compact_boundary",
                       "compact_metadata": {"trigger": "manual", "pre_tokens": 40000}})
    events += [
        assistant([{"type": "text", "text": "Tides read."}], (3, 200, 2000)),
        assistant([{"type": "tool_use", "id": "toolu_2", "name": "Read", "input": {"file_path": "notes/a.md"}}],
                  (500000, 400000, 300000), parent="toolu_9"),
        tool_result("toolu_2", [{"type": "text", "text": "north pier"}], parent="toolu_9"),
        result(),
    ]
    return events


class DriverCase(EvCase):
    def setUp(self) -> None:
        super().setUp()
        cfg = config.load()
        cfg["repos"] = [str(self.repo)]
        self.assertEqual(config.save(cfg), [])
        self.cfg = config.load()
        self.stub_dir = self.tmp / "stub"
        self.stub_dir.mkdir()
        self.stub = self.stub_dir / "claude"
        self.stub.write_text(STUB, encoding="utf-8")
        os.chmod(self.stub, 0o755)
        self.sid = "5f0e8a52-1111-4222-8333-444455556666"

    def stream(self, events: list, extra_lines: tuple = ()) -> str:
        path = self.stub_dir / "stream.jsonl"
        lines = [json.dumps(e) for e in events] + list(extra_lines)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return str(path)

    def opts(self, events: list | None = None, extra_lines: tuple = (), **env) -> SessionOpts:
        stub_env = {"STUB_DIR": str(self.stub_dir)}
        if events is not None:
            stub_env["STUB_STREAM"] = self.stream(events, extra_lines)
        stub_env.update({k: str(v) for k, v in env.items()})
        return SessionOpts(model="haiku", env=stub_env)

    def cli(self, cfg: dict | None = None) -> ClaudeCliDriver:
        return ClaudeCliDriver(cfg or self.cfg, claude=str(self.stub))

    def record(self) -> dict:
        return json.loads((self.stub_dir / "record.json").read_text(encoding="utf-8"))

    def rows_of(self, path: Path) -> list[dict]:
        return [json.loads(line) for line in self.lines(path)]

    def end_row(self, turn_id: str) -> dict:
        ends = [r for r in self.rows_of(paths.turns()) if r.get("turn_id") == turn_id and "ended" in r]
        self.assertEqual(len(ends), 1)
        return ends[0]


class Stream(DriverCase):
    def test_good_stream(self) -> None:
        turn = self.cli().start("tide-tables", self.sid, self.repo, "Read the gauge.", "first", self.opts(good_events()))
        self.assertTrue(turn.ok, turn.error)
        self.assertEqual(turn.error, "")
        self.assertEqual(turn.text, "Tides read.")
        self.assertEqual(turn.tokens, 3 + 200 + 2000)
        self.assertEqual(turn.session_id, self.sid)
        self.assertEqual(turn.init["subtype"], "init")
        self.assertEqual(turn.init["session_id"], self.sid)
        self.assertFalse(turn.compacted)
        self.assertFalse(turn.refused)
        self.assertEqual([(r["tool_name"], r["tool_input"]) for r in turn.tool_results],
                         [("Bash", {"command": "echo hello"}), ("Read", {"file_path": "notes/a.md"})])
        self.assertEqual(turn.tool_results[0]["content"], "hello")
        self.assertEqual(turn.tool_results[0]["tool_use_id"], "toolu_1")
        merged = driver.turns()[turn.turn_id]
        self.assertEqual((merged["project"], merged["session_id"], merged["purpose"]), ("tide-tables", self.sid, "first"))
        self.assertGreater(merged["pid"], 0)
        self.assertEqual((merged["ok"], merged["tokens"], merged["compacted"], merged["error"]), (True, 2203, False, ""))

    def test_text_falls_back_to_the_last_main_text(self) -> None:
        events = good_events()
        events[-1] = {**result(), "result": None}
        turn = self.cli().start("tide-tables", self.sid, self.repo, "go", "first", self.opts(events))
        self.assertTrue(turn.ok, turn.error)
        self.assertEqual(turn.text, "Tides read.")

    def test_compact_boundary_sets_compacted(self) -> None:
        turn = self.cli().send("tide-tables", self.sid, self.repo, "/compact Keep it.", "care",
                               self.opts(good_events(compact=True)))
        self.assertTrue(turn.ok, turn.error)
        self.assertTrue(turn.compacted)
        self.assertTrue(self.end_row(turn.turn_id)["compacted"])

    def test_result_is_error_is_not_ok(self) -> None:
        events = good_events()
        events[-1] = result("Credit balance too low", is_error=True)
        turn = self.cli().start("tide-tables", self.sid, self.repo, "go", "first", self.opts(events))
        self.assertFalse(turn.ok)
        self.assertIn("is_error", turn.error)
        self.assertFalse(self.end_row(turn.turn_id)["ok"])

    def test_exit_code_1_after_a_good_result_is_not_ok(self) -> None:
        turn = self.cli().start("tide-tables", self.sid, self.repo, "go", "first", self.opts(good_events(), STUB_EXIT=1))
        self.assertFalse(turn.ok)
        self.assertTrue(turn.error.startswith("exit code 1"), turn.error)
        self.assertIn("stub done", turn.error)
        end = self.end_row(turn.turn_id)
        self.assertFalse(end["ok"])
        self.assertEqual(end["error"], turn.error)

    def test_a_line_that_is_not_json_is_not_ok(self) -> None:
        turn = self.cli().start("tide-tables", self.sid, self.repo, "go", "first",
                                self.opts(good_events(), extra_lines=("tide table follows",)))
        self.assertFalse(turn.ok)
        self.assertEqual(turn.error, "stream not JSON")
        self.assertEqual(self.end_row(turn.turn_id)["error"], "stream not JSON")

    def test_a_json_line_that_is_not_an_object_is_not_ok(self) -> None:
        turn = self.cli().start("tide-tables", self.sid, self.repo, "go", "first",
                                self.opts(good_events(), extra_lines=("[1, 2]",)))
        self.assertFalse(turn.ok)
        self.assertEqual(turn.error, "stream not JSON")

    def test_session_id_mismatch_is_not_ok(self) -> None:
        events = good_events()
        events[0] = init_event("00000000-0000-4000-8000-000000000000")
        turn = self.cli().start("tide-tables", self.sid, self.repo, "go", "first", self.opts(events))
        self.assertFalse(turn.ok)
        self.assertEqual(turn.error, "session id mismatch")
        self.assertEqual(turn.session_id, self.sid)

    def test_no_result_event_is_not_ok(self) -> None:
        turn = self.cli().start("tide-tables", self.sid, self.repo, "go", "first", self.opts(good_events()[:-1]))
        self.assertFalse(turn.ok)
        self.assertIn("no result", turn.error)

    def test_missing_executable_still_writes_the_end_row(self) -> None:
        missing = ClaudeCliDriver(self.cfg, claude=str(self.tmp / "no-such-claude"))
        turn = missing.start("tide-tables", self.sid, self.repo, "go", "first", SessionOpts())
        self.assertFalse(turn.ok)
        self.assertIn("FileNotFoundError", turn.error)
        self.assertFalse(self.end_row(turn.turn_id)["ok"])


class Promises(DriverCase):
    def test_start_row_and_agent_session_are_on_disk_before_the_process_starts(self) -> None:
        turn = self.cli().start("tide-tables", self.sid, self.repo, "go", "first", self.opts(good_events()))
        seen = self.record()
        seen_rows = [json.loads(line) for line in seen["turns_seen"].splitlines() if line.strip()]
        started = [row for row in seen_rows if "started" in row]
        self.assertEqual(len(started), 1)
        self.assertFalse(any("ended" in row for row in seen_rows))
        self.assertEqual(started[0]["turn_id"], turn.turn_id)
        self.assertEqual(started[0]["pid"], 0)
        self.assertNotIn("ended", started[0])
        sessions = [json.loads(line) for line in seen["sessions_seen"].splitlines() if line.strip()]
        self.assertEqual([(s["session_id"], s["project"], s["purpose"]) for s in sessions],
                         [(self.sid, "tide-tables", "first")])

    def test_send_does_not_append_an_agent_session(self) -> None:
        drv = self.cli()
        drv.start("tide-tables", self.sid, self.repo, "go", "first", self.opts(good_events()))
        turn = drv.send("tide-tables", self.sid, self.repo, "continue", "continue", self.opts(good_events()))
        self.assertTrue(turn.ok, turn.error)
        self.assertEqual(len(self.lines(paths.agent_sessions())), 1)
        argv = self.record()["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], self.sid)
        self.assertNotIn("--session-id", argv)

    def test_second_send_on_a_busy_session_is_refused_and_writes_no_row(self) -> None:
        entered, release = threading.Event(), threading.Event()

        def slow(call: dict) -> Turn:
            entered.set()
            release.wait(10)
            return Turn(ok=True, text="slow")

        fake = FakeDriver(self.cfg, [slow])
        out: list = []
        worker = threading.Thread(target=lambda: out.append(
            fake.start("tide-tables", self.sid, self.repo, "go", "first", SessionOpts())))
        worker.start()
        try:
            self.assertTrue(entered.wait(5))
            turns_before = self.lines(paths.turns())
            sessions_before = self.lines(paths.agent_sessions())
            second = fake.send("tide-tables", self.sid, self.repo, "more", "chat", SessionOpts())
            self.assertTrue(second.refused)
            self.assertFalse(second.ok)
            self.assertEqual(second.error, "session busy")
            self.assertEqual(self.lines(paths.turns()), turns_before)
            self.assertEqual(self.lines(paths.agent_sessions()), sessions_before)
            self.assertEqual(len(fake.calls), 1)
        finally:
            release.set()
            worker.join(10)
        self.assertTrue(out[0].ok)
        self.assertEqual(driver.live_turns(), [])

    def test_cwd_outside_the_repos_is_refused_with_no_row(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        fake = FakeDriver(self.cfg)
        for call in (fake.start, fake.send):
            turn = call("tide-tables", self.sid, elsewhere, "go", "first", SessionOpts())
            self.assertTrue(turn.refused)
            self.assertFalse(turn.ok)
            self.assertIn("cwd", turn.error)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.lines(paths.turns()), [])
        self.assertEqual(self.lines(paths.agent_sessions()), [])

    def test_end_row_when_run_raises(self) -> None:
        def boom(call: dict) -> Turn:
            raise RuntimeError("gauge broke")

        fake = FakeDriver(self.cfg, [boom])
        turn = fake.start("tide-tables", self.sid, self.repo, "go", "first", SessionOpts())
        self.assertFalse(turn.ok)
        self.assertIn("RuntimeError", turn.error)
        end = self.end_row(turn.turn_id)
        self.assertFalse(end["ok"])
        self.assertIn("gauge broke", end["error"])
        self.assertEqual(driver.live_turns(), [])

    def test_turn_limit_kills_the_whole_group(self) -> None:
        cfg = dict(self.cfg, turn_limit_seconds=1)
        marker = self.tmp / "marker"
        began = time.monotonic()
        turn = self.cli(cfg).start("tide-tables", self.sid, self.repo, "go", "first",
                                   self.opts(good_events(), STUB_SLEEP=6, STUB_MARKER=marker))
        self.assertLess(time.monotonic() - began, 5)
        self.assertFalse(turn.ok)
        self.assertEqual(turn.error, "turn limit")
        self.assertEqual(self.end_row(turn.turn_id)["error"], "turn limit")
        time.sleep(3.5)
        self.assertFalse(marker.exists())

    def test_one_shot_runs_in_an_empty_temp_dir_that_is_removed(self) -> None:
        cfg = dict(self.cfg, decision_skill=str(self.repo / "notes" / "findings.md"))
        opts = driver.proxy_opts(cfg)
        opts.env = self.opts(good_events()).env
        turn = self.cli(cfg).one_shot("Pick one.", "pick:a-1", opts)
        self.assertTrue(turn.ok, turn.error)
        seen = self.record()
        self.assertEqual(seen["listing"], [])
        self.assertFalse(Path(seen["cwd"]).exists())
        self.assertIsNone(config.repo_of(self.cfg, seen["cwd"]))
        argv = seen["argv"]
        self.assertEqual(argv[argv.index("--session-id") + 1], turn.session_id)
        self.assertEqual(argv[argv.index("--tools") + 1], "Read")
        folder = (self.repo / "notes").resolve()
        self.assertEqual(argv[argv.index("--allowedTools") + 1], f"Read(/{folder}/**)")
        self.assertEqual(argv[argv.index("--add-dir") + 1], str(folder))
        self.assertIn("--strict-mcp-config", argv)
        sessions = self.rows_of(paths.agent_sessions())
        self.assertEqual([(s["session_id"], s["project"]) for s in sessions], [(turn.session_id, "")])
        self.assertEqual(driver.turns()[turn.turn_id]["project"], "")

    def test_fake_records_calls_and_writes_rows(self) -> None:
        fake = FakeDriver(self.cfg, [Turn(ok=True, text="one", tokens=7), lambda call: Turn(ok=False, error=call["prompt"])])
        first = fake.start("tide-tables", self.sid, self.repo, "go", "first", SessionOpts())
        second = fake.send("tide-tables", self.sid, self.repo, "again", "answer:a-1", SessionOpts())
        third = fake.one_shot("pick", "pick:a-1", SessionOpts())
        self.assertEqual((first.ok, first.text, first.tokens, first.session_id), (True, "one", 7, self.sid))
        self.assertEqual((second.ok, second.error), (False, "again"))
        self.assertEqual((third.ok, third.text), (True, "ok"))
        self.assertEqual([(c["kind"], c["project"], c["purpose"]) for c in fake.calls],
                         [("start", "tide-tables", "first"), ("send", "tide-tables", "answer:a-1"),
                          ("one_shot", "", "pick:a-1")])
        self.assertEqual(fake.calls[0]["cwd"], self.repo)
        merged = driver.turns()
        self.assertEqual(len(merged), 3)
        self.assertTrue(all("ended" in row and row["pid"] == 0 for row in merged.values()))
        self.assertEqual(merged[second.turn_id]["purpose"], "answer:a-1")
        self.assertEqual(driver.last_turn("tide-tables")["turn_id"], second.turn_id)


class Argv(DriverCase):
    def test_pi_set_argv_and_env(self) -> None:
        cfg = dict(self.cfg, model="haiku")
        opts = driver.pi_opts(cfg, {"id": "tide-tables", "token": "a" * 32})
        opts.env.update(self.opts(good_events()).env)
        turn = self.cli(cfg).start("tide-tables", self.sid, self.repo, "Start.", "first", opts)
        self.assertTrue(turn.ok, turn.error)
        seen = self.record()
        argv = seen["argv"]
        self.assertEqual(argv[:12], ["-p", "Start.", "--session-id", self.sid, "--output-format", "stream-json",
                                     "--verbose", "--permission-mode", "dontAsk", "--model", "haiku",
                                     "--allowedTools"])
        self.assertEqual(argv[12], ",".join(cfg["pi_allowed_tools"]))
        deny = argv.index("--disallowedTools")
        rules = cfg["pi_disallowed_tools"]
        self.assertEqual(argv[deny + 1:deny + 1 + len(rules)], rules)
        self.assertTrue(argv[deny + 1 + len(rules)].startswith("--"))
        self.assertIn("Bash(git push * -f *)", argv)
        self.assertEqual(argv[argv.index("--add-dir") + 1], str(paths.handoff_dir("tide-tables")))
        self.assertTrue(paths.handoff_dir("tide-tables").is_dir())
        self.assertIn("--strict-mcp-config", argv)
        self.assertEqual(json.loads(argv[argv.index("--mcp-config") + 1]), {"mcpServers": {}})
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "project")
        self.assertNotIn("--tools", argv)
        settings = json.loads(argv[argv.index("--settings") + 1])
        bash = settings["hooks"]["PreToolUse"]
        self.assertEqual(bash[0]["matcher"], "Bash")
        self.assertTrue(bash[0]["hooks"][0]["command"].endswith("/bin/ev pi guard"))
        self.assertEqual(sorted(h["matcher"] for h in settings["hooks"]["PreCompact"]), ["auto", "manual"])
        self.assertIn("hand-off path", settings["hooks"]["PreCompact"][0]["hooks"][0]["command"])
        prompt_file = ev.root() / "ev" / "prompts" / "pi.md"
        self.assertEqual("--append-system-prompt" in argv, prompt_file.is_file())
        env = seen["env"]
        self.assertEqual((env["EV_PROJECT"], env["EV_TOKEN"], env["EV_HOME"]), ("tide-tables", "a" * 32, str(self.home)))
        self.assertTrue(env["PATH"].startswith(str(ev.root() / "bin") + os.pathsep))

    def test_system_prompt_file_is_sent_and_a_missing_one_is_skipped(self) -> None:
        prompt = self.tmp / "pi.md"
        prompt.write_text("Work only in the repo.\n", encoding="utf-8")
        opts = self.opts(good_events())
        opts.system_prompt_file = str(prompt)
        self.assertTrue(self.cli().start("tide-tables", self.sid, self.repo, "go", "first", opts).ok)
        argv = self.record()["argv"]
        self.assertEqual(argv[argv.index("--append-system-prompt") + 1], "Work only in the repo.\n")
        opts.system_prompt_file = str(self.tmp / "missing.md")
        self.assertTrue(self.cli().send("tide-tables", self.sid, self.repo, "go", "continue", opts).ok)
        self.assertNotIn("--append-system-prompt", self.record()["argv"])

    def test_slack_read_set_argv(self) -> None:
        cfg = dict(self.cfg, slack={"server_key": "k", "read_tools": ["mcp__k__read_channel", "mcp__k__read_thread"],
                                     "send_tool": "mcp__k__send_message"})
        opts = driver.slack_read_opts(cfg)
        opts.env = self.opts(good_events()).env
        self.assertTrue(self.cli(cfg).one_shot("Read.", "slack:read", opts).ok)
        argv = self.record()["argv"]
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(argv[argv.index("--allowedTools") + 1], "mcp__k__read_channel,mcp__k__read_thread")
        for flag in ("--strict-mcp-config", "--mcp-config", "--setting-sources"):
            self.assertNotIn(flag, argv)
        self.assertNotIn("mcp__k__send_message", argv[argv.index("--allowedTools") + 1])
        self.assertEqual(argv[argv.index("--disallowedTools") + 1], "mcp__k__send_message")


class OptionSets(DriverCase):
    def slack_cfg(self, read: list, send: str) -> dict:
        return dict(self.cfg, slack={"server_key": "k", "read_tools": read, "send_tool": send})

    def test_slack_read_set_refuses_the_send_tool(self) -> None:
        cfg = self.slack_cfg(["mcp__k__read_channel", "mcp__k__send_message"], "mcp__k__send_message")
        with self.assertRaises(ValueError) as caught:
            driver.slack_read_opts(cfg)
        self.assertIn("slack.read_tools", str(caught.exception))
        good = driver.slack_read_opts(self.slack_cfg(["mcp__k__read_channel"], "mcp__k__send_message"))
        self.assertEqual((good.allowed_tools, good.tools, good.mcp), (("mcp__k__read_channel",), "", "inherit"))

    def test_slack_post_set_holds_only_the_send_tool(self) -> None:
        opts = driver.slack_post_opts(self.slack_cfg(["mcp__k__read_channel"], "mcp__k__send_message"))
        self.assertEqual((opts.allowed_tools, opts.tools, opts.mcp), (("mcp__k__send_message",), "", "inherit"))
        self.assertEqual(opts.disallowed_tools, ())
        with self.assertRaises(ValueError) as caught:
            driver.slack_post_opts(self.slack_cfg(["mcp__k__read_channel"], ""))
        self.assertIn("slack.send_tool", str(caught.exception))

    def test_records_set_holds_no_tool_at_all(self) -> None:
        opts = driver.records_opts(dict(self.cfg, decision_skill=str(self.repo), model="haiku"))
        self.assertEqual((opts.allowed_tools, opts.disallowed_tools, opts.tools, opts.mcp, opts.add_dirs,
                          opts.settings_json, opts.system_prompt_file, opts.env, opts.model),
                         ((), (), "", "none", (), "", "", {}, "haiku"))
        argv = driver._stream_args("s", "p", opts, False, "claude")
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertNotIn("--allowedTools", argv)
        self.assertIn("--strict-mcp-config", argv)

    def test_proxy_set(self) -> None:
        opts = driver.proxy_opts(dict(self.cfg, decision_skill=str(self.repo), model="haiku"))
        folder = self.repo.resolve()
        self.assertEqual((opts.allowed_tools, opts.tools, opts.mcp, opts.add_dirs, opts.model),
                         ((f"Read(/{folder}/**)",), "Read", "none", (str(folder),), "haiku"))
        self.assertEqual(driver.proxy_opts(self.cfg).add_dirs, ())

    def test_proxy_set_never_holds_a_bare_read_rule(self) -> None:
        for cfg in (self.cfg, dict(self.cfg, decision_skill=str(self.repo))):
            self.assertNotIn("Read", driver.proxy_opts(cfg).allowed_tools)

    def test_slack_read_set_denies_the_send_tool(self) -> None:
        opts = driver.slack_read_opts(self.slack_cfg(["mcp__k__read_channel"], "mcp__k__send_message"))
        self.assertEqual(opts.disallowed_tools, ("mcp__k__send_message",))

    def test_is_turn_process_needs_a_group_leader_that_runs_claude(self) -> None:
        import subprocess
        self.assertFalse(driver.is_turn_process(0))
        self.assertFalse(driver.is_turn_process(1))
        self.assertFalse(driver.is_turn_process(os.getpid()))
        other = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            self.assertFalse(driver.is_turn_process(other.pid))
        finally:
            other.kill()
            other.wait()
        stub = self.tmp / "claude"
        stub.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        stub.chmod(0o755)
        ours = subprocess.Popen([str(stub)], start_new_session=True)
        try:
            time.sleep(0.3)
            self.assertTrue(driver.is_turn_process(ours.pid))
        finally:
            driver.kill_group(ours.pid)
            ours.wait()

    def test_pi_set(self) -> None:
        opts = driver.pi_opts(self.cfg, {"id": "bridge-loads", "token": "b" * 32})
        self.assertEqual((opts.mcp, opts.permission_mode, opts.tools), ("none", "dontAsk", None))
        self.assertEqual(opts.disallowed_tools, tuple(self.cfg["pi_disallowed_tools"]))
        self.assertEqual({k: opts.env[k] for k in ("EV_PROJECT", "EV_TOKEN", "EV_HOME")},
                         {"EV_PROJECT": "bridge-loads", "EV_TOKEN": "b" * 32, "EV_HOME": str(self.home)})
        self.assertEqual(opts.system_prompt_file, str(ev.root() / "ev" / "prompts" / "pi.md"))
        self.assertIn("pi guard", opts.settings_json)


class Rows(DriverCase):
    def test_turns_fold_start_pid_and_end(self) -> None:
        from ev import rows
        rows.append(paths.turns(), {"turn_id": "t1", "project": "tide-tables", "session_id": self.sid,
                                    "purpose": "first", "pid": 0, "started": "s1"})
        rows.append(paths.turns(), {"turn_id": "t2", "project": "tide-tables", "session_id": self.sid,
                                    "purpose": "continue", "pid": 0, "started": "s2"})
        rows.append(paths.turns(), {"turn_id": "t1", "pid": 4242})
        driver.end_turn("t2", True, tokens=10)
        driver.end_turn("t1", False, error="runner restarted")
        rows.append(paths.turns(), {"turn_id": "t3", "project": "bridge-loads", "session_id": "s-3",
                                    "purpose": "first", "pid": 0, "started": "s3"})
        merged = driver.turns()
        self.assertEqual(merged["t1"]["pid"], 4242)
        self.assertEqual((merged["t1"]["ok"], merged["t1"]["error"], merged["t1"]["purpose"]),
                         (False, "runner restarted", "first"))
        self.assertEqual((merged["t2"]["ok"], merged["t2"]["tokens"]), (True, 10))
        self.assertEqual([row["turn_id"] for row in driver.live_turns()], ["t3"])
        self.assertEqual(driver.last_turn("tide-tables")["turn_id"], "t1")
        self.assertIsNone(driver.last_turn("bridge-loads"))
        self.assertIsNone(driver.last_turn("none-such"))

    def test_kill_group_on_a_missing_pid_does_not_raise(self) -> None:
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        driver.kill_group(proc.pid)
        driver.kill_group(0)
        driver.kill_group(1)
        driver.kill_group(os.getpid())
        self.assertTrue(True)

    def test_kill_group_ends_a_group(self) -> None:
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
        driver.kill_group(proc.pid)
        self.assertIsNotNone(proc.wait(5))
