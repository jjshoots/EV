"""The front desk of a project (design section 20, owner rulings 2026-12-03: "One front desk per PI").

FakeDriver and FakeChannel only. Each test uses a temp EV_HOME.
"""
import io
import json
import logging
from contextlib import redirect_stderr, redirect_stdout
import os
from pathlib import Path
from unittest import mock

import ev
from ev import cli, config, desk, guard, items, paths, rows, runner
from ev import driver as driver_module
from ev.driver import FakeDriver, Turn
from tests.test_followups import NAME, THREAD, FollowCase, by_purpose
from tests.test_runner import GATE, OWNER
from tests.test_talk import run_ev

OTHER = "U0009"


def run_desk(call: dict, *argv: str) -> tuple[int, str, str]:
    """Run `ev <argv>` as the front desk of this turn would: its EV_PROJECT and EV_DESK_TOKEN, no PI token."""
    env = call["opts"].env
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, {"EV_PROJECT": env["EV_PROJECT"], "EV_DESK_TOKEN": env["EV_DESK_TOKEN"],
                                      "EV_TOKEN": ""}):
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class DeskCase(FollowCase):
    def setUp(self) -> None:
        super().setUp()
        self.cfg["front_desk"] = True
        self.ran: list = []

    def forward(self, ref: str, text: str = "Sent on."):
        """A desk script entry: the desk runs `ev desk forward --reply <ref>` and replies."""
        def turn(call: dict) -> Turn:
            self.ran.append(run_desk(call, "desk", "forward", "--reply", ref))
            return Turn(ok=True, text=text)
        return turn

    def running(self, **desk_answers):
        script = [by_purpose(start=self.status_turn("waiting"), chat="On it.", **desk_answers)] * 40
        return self.channel_project(script=script)

    def say(self, channel, text: str, ref: str, author: str = OWNER) -> None:
        channel.replies.append(self.reply(text, author, "Sam" if author == OWNER else "Lee", ref))

    def desk_calls(self, fake: FakeDriver) -> list[dict]:
        return [c for c in fake.calls if c["purpose"].startswith(desk.PURPOSE)]

    def owner_chat(self) -> list[str]:
        return [m["text"] for m in items.chat("p1") if m["from"] == "owner"]


class Flow(DeskCase):
    def test_an_owner_question_is_answered_by_the_desk_and_reaches_no_pi(self) -> None:
        channel, fake = self.running(desk="Two findings so far, both moderate.")
        self.say(channel, "What did you find so far?", "1700.30")
        self.tick(fake, [channel])
        call, = self.desk_calls(fake)
        self.assertEqual((call["kind"], call["project"], call["cwd"]), ("start", "", paths.desk_dir("p1")))
        self.assertEqual(call["opts"], driver_module.desk_opts(self.cfg, items.projects()["p1"]))
        self.assertIn('"from_owner": true', call["prompt"])
        self.assertTrue(any(t.startswith(f"{desk.LABEL}\nTwo findings so far") for t in self.texts(channel)))
        self.assertEqual(self.owner_chat(), [])
        self.assertEqual([m["state"] for m in items.desk("p1")], ["answered"])
        self.assertNotIn("chat:", " ".join(c["purpose"] for c in fake.calls))

    def test_an_owner_steer_is_forwarded_to_the_pi(self) -> None:
        channel, fake = self.running(desk=self.forward("1700.31"))
        self.say(channel, "Stop the south pier work and read the north gauge.", "1700.31")
        self.tick(fake, [channel])
        self.assertEqual(self.ran[0][0], 0, self.ran)
        self.assertEqual(self.owner_chat(), ["Stop the south pier work and read the north gauge."])
        # Owner ruling 2026-12-09: the forward line is short and is sent with no state line; p16: it names what
        # was passed.
        line = 'Passed to the agent: "Stop the south pier work and read the north gauge."'
        self.assertEqual([t for t in self.texts(channel) if "agent" in t], [f"{line}\nPosted by EV {ev.version()}"])
        self.tick(fake, [channel])
        self.assertTrue(any(c["purpose"].startswith("chat:") for c in fake.calls))
        chat, = [m for m in items.chat("p1") if m["from"] == "owner"]
        self.assertEqual((chat["ref"], chat["via"]), ("1700.31", NAME))

    def test_another_persons_steer_is_never_forwarded(self) -> None:
        channel, fake = self.running(desk=self.forward("1700.32", "Only the owner can steer it."))
        self.say(channel, "Stop the work now.", "1700.32", OTHER)
        self.tick(fake, [channel])
        code, _out, err = self.ran[0]
        self.assertEqual(code, 1)
        self.assertIn("not the owner's message", err)
        self.assertEqual(self.owner_chat(), [])
        self.assertEqual([f["text"] for f in items.feedback()], ["Stop the work now."])
        self.assertTrue(any(t.startswith(f"{desk.LABEL}\nOnly the owner") for t in self.texts(channel)))

    def test_one_desk_session_per_project_resumed_for_each_message(self) -> None:
        channel, fake = self.running(desk="Noted.")
        self.say(channel, "First question?", "1700.33", OTHER)
        self.tick(fake, [channel])
        self.say(channel, "Second question?", "1700.34", OTHER)
        self.tick(fake, [channel])
        calls = self.desk_calls(fake)
        self.assertEqual([c["kind"] for c in calls], ["start", "send"])
        self.assertEqual(len({c["session_id"] for c in calls}), 1)
        self.assertEqual(calls[0]["session_id"], items.projects()["p1"]["desk_session_id"])

    def test_over_the_cap_another_persons_message_is_feedback_only_and_the_owners_goes_to_the_pi(self) -> None:
        self.cfg["front_desk_per_thread_per_hour"] = 1
        channel, fake = self.running(desk="Noted.")
        self.say(channel, "First?", "1700.35", OTHER)
        self.tick(fake, [channel])
        self.say(channel, "Second?", "1700.36", OTHER)
        with self.assertLogs("ev.runner", logging.WARNING) as logs:
            self.tick(fake, [channel])
        self.assertEqual(len(self.desk_calls(fake)), 1)
        self.assertEqual(len([line for line in logs.output if "feedback only" in line]), 1)
        self.say(channel, "Please also read the gauge log.", "1700.37")
        self.tick(fake, [channel])
        self.assertEqual(len(self.desk_calls(fake)), 1)
        self.assertEqual(self.owner_chat(), ["Please also read the gauge log."])

    def test_a_failed_desk_turn_sends_the_owners_message_to_the_pi(self) -> None:
        channel, fake = self.running(desk=lambda call: Turn(ok=False, error="boom"))
        self.say(channel, "Change the plan.", "1700.38")
        with self.assertLogs("ev.runner", logging.WARNING):
            self.tick(fake, [channel])
        self.assertEqual(self.owner_chat(), ["Change the plan."])

    def test_the_desk_asks_for_a_compact_and_gets_one_after_the_message(self) -> None:
        def ask_compact(call: dict) -> Turn:
            self.ran.append(run_desk(call, "desk", "compact"))
            return Turn(ok=True, text="Noted.")
        channel, fake = self.running(**{"desk:compact": "", "desk": ask_compact})
        self.say(channel, "Status?", "1700.39", OTHER)
        self.tick(fake, [channel])
        self.assertEqual([c["purpose"] for c in self.desk_calls(fake)][-1], desk.COMPACT)
        self.assertTrue(self.desk_calls(fake)[-1]["prompt"].startswith("/compact"))
        self.assertEqual(items.projects()["p1"].get("desk_care"), "")

    def test_with_posting_off_the_owners_reply_goes_to_the_pi_as_before(self) -> None:
        channel, fake = self.channel_project(post=False, script=[by_purpose(start=self.status_turn("waiting"))] * 20)
        self.say(channel, "How far?", "1700.40")
        self.tick(fake, [channel])
        self.assertEqual(self.desk_calls(fake), [])
        self.assertEqual(self.owner_chat(), ["How far?"])

    def test_the_snapshot_holds_the_records_and_the_pis_hand_off(self) -> None:
        channel, fake = self.running(desk="Noted.")
        items.add_finding("p1", "The tide is late.", "moderate", "notes/findings.md:1", "pi")
        paths.handoff("p1").write_text("Goal: tides.\nNext action: read.\n", encoding="utf-8")
        folder = desk.snapshot("p1")
        data = json.loads((folder / "records" / "records.json").read_text())
        self.assertEqual(data["findings"][0]["claim"], "The tide is late.")
        self.assertEqual(data["findings"][0]["source"], "notes/findings.md:1")
        self.assertTrue((folder / "records" / "handoff.md").is_file())
        self.assertEqual(oct((folder / "records" / "records.json").stat().st_mode & 0o777), "0o600")


class Sent(DeskCase):
    def test_the_forward_line_quotes_the_message_or_is_bare(self) -> None:
        self.assertEqual(desk.sent(""), desk.SENT)
        self.assertEqual(desk.sent(None), desk.SENT)
        quote = desk.sent("read the north gauge " * 20).split(': "', 1)[1].removesuffix('"')
        self.assertTrue(quote.endswith("…"), quote)
        self.assertLessEqual(len(quote), desk.SENT_QUOTE)


class Forward(DeskCase):
    def setUp(self) -> None:
        super().setUp()
        self.channel_project(script=[by_purpose(start=self.status_turn("waiting"))] * 10)
        self.row = runner._desk_session("p1")
        items.add_desk("p1", NAME, "1800.1", OWNER, "Sam", True, "Read the north gauge.")
        items.add_desk("p1", NAME, "1800.2", OTHER, "Lee", False, "Stop it.")

    def as_desk(self, *argv: str, token: str | None = None) -> tuple[int, str, str]:
        env = {"EV_PROJECT": "p1", "EV_DESK_TOKEN": self.row["desk_token"] if token is None else token}
        return run_desk({"opts": mock.Mock(env=env)}, *argv)

    def test_the_owners_message_is_forwarded_once(self) -> None:
        self.assertEqual(self.as_desk("desk", "forward", "--reply", "1800.1")[0], 0)
        code, _out, err = self.as_desk("desk", "forward", "--reply", "1800.1")
        self.assertEqual(code, 1)
        self.assertIn("already forwarded", err)
        self.assertEqual(self.owner_chat(), ["Read the north gauge."])

    def test_another_persons_message_and_an_unknown_ref_are_refused(self) -> None:
        for ref, why in (("1800.2", "not the owner's message"), ("1800.9", "is not a message in this project")):
            code, _out, err = self.as_desk("desk", "forward", "--reply", ref)
            self.assertEqual(code, 1)
            self.assertIn(why, err)
        self.assertEqual(self.owner_chat(), [])

    def test_no_desk_token_no_forward(self) -> None:
        for token in ("", "wrong", items.projects()["p1"]["token"]):
            self.assertEqual(self.as_desk("desk", "forward", "--reply", "1800.1", token=token)[0], 1)
        self.assertEqual(self.owner_chat(), [])


class Guard(DeskCase):
    def setUp(self) -> None:
        super().setUp()
        self.folder = self.repo / "expts" / "e1"
        (self.folder / "data").mkdir(parents=True)
        (self.folder / "notes.md").write_text("x")
        (self.folder / "src").mkdir()
        self.desk_dir = paths.desk_dir("p1")
        self.desk_dir.mkdir(parents=True)
        self.roots = [self.desk_dir, self.folder]
        self.blocked = config.DEFAULTS["blocked_parts"]

    def check(self, tool: str, **tool_input) -> str:
        return guard.desk_refusal({"tool_name": tool, "tool_input": tool_input, "cwd": str(self.desk_dir)},
                                  self.roots, self.blocked)

    def test_reads_inside_the_two_folders_are_allowed(self) -> None:
        self.assertEqual(self.check("Read", file_path=str(self.folder / "notes.md")), "")
        self.assertEqual(self.check("Read", file_path="records/records.json"), "")
        self.assertEqual(self.check("Grep", pattern="tide", path=str(self.folder / "src")), "")
        self.assertEqual(self.check("Glob", pattern="*.md", path=str(self.folder / "src")), "")

    def test_a_path_outside_is_refused(self) -> None:
        for path in (str(self.repo / "notes" / "findings.md"), "../../config.json", "/etc/hosts"):
            self.assertIn("outside", self.check("Read", file_path=path), path)

    def test_a_symlink_out_of_the_folder_is_refused(self) -> None:
        os.symlink(self.repo / "notes", self.folder / "src" / "link")
        self.assertIn("outside", self.check("Read", file_path=str(self.folder / "src" / "link" / "findings.md")))

    def test_blocked_parts_are_refused_also_by_a_wide_search(self) -> None:
        self.assertIn("blocked", self.check("Read", file_path=str(self.folder / "data" / "x.csv")))
        self.assertIn("blocked folder", self.check("Grep", pattern="x", path=str(self.folder)))
        self.assertIn("blocked", self.check("Glob", pattern="data/*", path=str(self.folder / "src")))
        self.assertIn("may leave", self.check("Glob", pattern="../*", path=str(self.folder / "src")))

    def test_any_other_tool_or_command_is_refused(self) -> None:
        for tool in ("Write", "Edit", "Agent", "WebFetch", "Skill", "NotebookEdit", "mcp__s__slack_send_message"):
            self.assertIn("has no tool", self.check(tool, file_path=str(self.folder / "notes.md")), tool)
        for command in ("ls", "ev pi finding --text x", "ev desk forward --reply 1; rm -rf /", "cat records.json"):
            self.assertIn("may run only", self.check("Bash", command=command), command)
        self.assertEqual(self.check("Bash", command="ev desk forward --reply 1700.31"), "")
        self.assertEqual(self.check("Bash", command="ev desk compact"), "")

    def test_the_hook_refuses_input_it_cannot_read(self) -> None:
        self.assertEqual(guard.desk_hook("not json", self.roots, self.blocked)[0], 2)
        self.assertEqual(guard.desk_hook("[]", self.roots, self.blocked)[0], 2)

    def test_the_cli_hook_uses_the_projects_folder(self) -> None:
        self.channel_project(script=[by_purpose(start=self.status_turn("waiting"))] * 10)
        items.set_project("p1", folder=str(self.folder))
        stdin = json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(self.folder / "notes.md")},
                            "cwd": str(self.desk_dir)})
        with mock.patch("sys.stdin", __import__("io").StringIO(stdin)):
            self.assertEqual(cli.main(["pi", "guard", "--desk", "p1"]), 0)
        stdin = json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(self.repo / "notes" / "findings.md")},
                            "cwd": str(self.desk_dir)})
        with mock.patch("sys.stdin", __import__("io").StringIO(stdin)), \
                mock.patch("sys.stderr", __import__("io").StringIO()):
            self.assertEqual(cli.main(["pi", "guard", "--desk", "p1"]), 2)


class Folder(DeskCase):
    def setUp(self) -> None:
        super().setUp()
        self.channel_project(script=[by_purpose(start=self.status_turn("waiting"))] * 10)
        (self.repo / "expts" / "e1" / "data").mkdir(parents=True)

    def test_the_pi_names_a_folder_inside_its_repo(self) -> None:
        self.assertEqual(self.as_agent("pi", "folder", "--path", str(self.repo / "expts" / "e1"))[0], 0)
        self.assertEqual(items.projects()["p1"]["folder"], str((self.repo / "expts" / "e1").resolve()))
        self.assertEqual(desk.folder_of(items.projects()["p1"], self.cfg), str((self.repo / "expts" / "e1").resolve()))

    def test_the_repo_itself_a_missing_folder_a_blocked_one_and_one_outside_are_refused(self) -> None:
        for path, why in ((self.repo, "too wide"), (self.repo / "nope", "not an existing folder"),
                          (self.repo / "expts" / "e1" / "data", "blocked"), (self.tmp, "not a folder inside")):
            code, _out, err = self.as_agent("pi", "folder", "--path", str(path))
            self.assertEqual(code, 1, path)
            self.assertIn(why, err)
        self.assertNotIn("folder", items.projects()["p1"])

    def test_the_hand_off_names_the_folder_when_the_row_does_not(self) -> None:
        paths.handoff("p1").write_text(f"Goal: x.\nFolder: {self.repo / 'expts' / 'e1'}\nNext action: y.\n")
        self.assertEqual(desk.folder_of(items.projects()["p1"], self.cfg), str((self.repo / "expts" / "e1").resolve()))

    def as_agent(self, *argv: str) -> tuple[int, str, str]:
        row = items.projects()["p1"]
        return run_ev({"opts": mock.Mock(env={"EV_PROJECT": "p1", "EV_TOKEN": row["token"]})}, *argv)


class Options(DeskCase):
    def test_the_desk_set(self) -> None:
        row = {"id": "p1", "desk_token": "dt", "token": "pi-token"}
        opts = driver_module.desk_opts({**self.cfg, "front_desk_model": "sonnet"}, row, str(self.repo / "x"))
        self.assertEqual((opts.model, opts.tools, opts.mcp), ("sonnet", "Read,Glob,Grep,Bash", "none"))
        self.assertEqual(opts.allowed_tools, ("Read", "Glob", "Grep", "Bash(ev desk forward*)",
                                              "Bash(ev desk compact*)", "Bash(ev desk collaborator*)",
                                              "Bash(ev desk skip*)"))
        self.assertIn("Write", opts.disallowed_tools)
        self.assertIn("Agent", opts.disallowed_tools)
        self.assertEqual(opts.env["EV_DESK_TOKEN"], "dt")
        self.assertNotIn("EV_TOKEN", opts.env)
        hook = json.loads(opts.settings_json)["hooks"]["PreToolUse"]
        self.assertEqual([h["matcher"] for h in hook], ["*"])
        self.assertTrue(hook[0]["hooks"][0]["command"].endswith("pi guard --desk p1"))
        self.assertEqual(opts.add_dirs, (str(self.repo / "x"),))

    def test_the_desk_folder_is_the_one_cwd_outside_the_repos(self) -> None:
        paths.desk_dir("p1").mkdir(parents=True)
        self.assertTrue(driver_module.in_desk(paths.desk_dir("p1")))
        self.assertFalse(driver_module.in_desk(paths.home()))
        self.assertFalse(driver_module.in_desk(paths.desk_dir("p1") / "records"))
        fake = FakeDriver(self.cfg)
        self.assertFalse(fake.send("", "s1", paths.desk_dir("p1"), "hi", "desk:x", driver_module.SessionOpts()).refused)
        self.assertTrue(fake.send("", "s2", paths.home(), "hi", "desk:x", driver_module.SessionOpts()).refused)


class Talk(DeskCase):
    def test_before_acceptance_the_owners_reply_still_goes_to_the_talk_agent(self) -> None:
        from tests.test_talk import REQUEST
        from ev.channels import FakeChannel, Item
        channel = FakeChannel({**GATE, "post": True}, self.cfg,
                              items=[Item(gate=NAME, ref=THREAD, author_id=OWNER, author="Sam", text=REQUEST,
                                          link="", at="")])
        fake = FakeDriver(self.cfg, [Turn(ok=True, text="I read it.")] * 5)
        self.tick(fake, [channel])
        self.say(channel, "Wait, first read the log.", "1700.50")
        self.tick(fake, [channel])
        self.assertEqual(self.owner_chat(), ["Wait, first read the log."])
        self.assertEqual(items.desk("p1"), [])
