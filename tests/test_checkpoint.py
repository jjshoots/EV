"""The advisory checkpoint review (design 00 §5.3, §5.4, §10): due, run once, parse, guard, snapshot, runner job,
thread post. FakeDriver only; a temp EV_HOME."""
import hashlib
import json
import os
import time
from pathlib import Path
from unittest import mock

from ev import checkpoint, config, desk, guard, items, pause, paths, rows, runner
from ev import driver as driver_module
from ev.driver import FakeDriver, Turn
from tests.fakes import EvCase, good_ask
from tests.test_runner import RunnerCase

POINT = {"lens": "baseline", "text": "The gain is inside the spread of two reps.", "cites": ["results/a.csv:1-9"]}
GOOD = json.dumps({"points": [POINT], "own_option": {"text": "Run three more reps.", "why": "It settles the spread."},
                   "open": ["Whether the owner wants a wider test set."]})


class HoldPool:
    """A pool that keeps the jobs and runs none (they stay in flight)."""

    def __init__(self) -> None:
        self.jobs: list = []

    def submit(self, fn, *args):
        self.jobs.append(fn)


class CheckpointCase(RunnerCase):
    def setUp(self) -> None:
        super().setUp()
        self.started([self.status_turn("waiting")])
        self.folder = self.repo / "expts" / "e1"
        (self.folder / "data").mkdir(parents=True)
        (self.folder / "notes.md").write_text("x", encoding="utf-8")
        items.set_project("p1", folder=str(self.folder))
        self.folder = self.folder.resolve()
        old = runner._started
        runner._started = time.time() - 5
        self.addCleanup(setattr, runner, "_started", old)
        self.addCleanup(runner._checkpoints_in_flight.clear)

    def ask(self, **changes) -> dict:
        status, row = items.raise_ask(good_ask(project="p1", **changes), items.AGENT)
        self.assertEqual(status, 200, row)
        return row

    def reviews(self) -> list[dict]:
        return rows.read_rows(paths.checkpoints())[0]

    def events(self) -> list[dict]:
        return [e for e in items.events(project="p1") if e["kind"] == "checkpoint"]


class Due(CheckpointCase):
    def row(self, **changes) -> dict:
        return {"id": "p1-close-9", "kind": "close", "by": "pi", "at": rows.now(), **changes}

    def test_due_per_kind(self) -> None:
        for kind in ("close", "direction", "budget"):
            self.assertTrue(checkpoint.due(self.row(kind=kind), self.cfg, {}, 0), kind)
        for kind in ("approve", "intake", "question", "stopped"):
            self.assertFalse(checkpoint.due(self.row(kind=kind), self.cfg, {}, 0), kind)

    def test_not_due(self) -> None:
        self.assertFalse(checkpoint.due(self.row(by="runner"), self.cfg, {}, 0))
        self.assertFalse(checkpoint.due(self.row(), self.cfg, {"p1-close-9": {"ask_id": "p1-close-9"}}, 0))
        self.assertFalse(checkpoint.due(self.row(), {**self.cfg, "checkpoint_kinds": []}, {}, 0))
        self.assertFalse(checkpoint.due(self.row(), self.cfg, {}, time.time() + 60))
        self.assertFalse(checkpoint.due(self.row(at="not a time"), self.cfg, {}, 0))

    def test_the_runner_close_ask_is_due_for_review(self) -> None:
        close = self.row(by="runner", choices=runner.CLOSE_CHOICES)
        self.assertTrue(checkpoint.due(close, self.cfg, {}, 0))
        self.assertFalse(checkpoint.due({**close, "kind": "stopped"}, {**self.cfg, "checkpoint_kinds": ["stopped"]},
                                        {}, 0))
        self.assertFalse(checkpoint.due({**close, "id": "p1-close-9"}, self.cfg, {"p1-close-9": {}}, 0))

    def test_the_runner_raises_a_close_ask_that_gets_a_review(self) -> None:
        self.write_status("p1", state="done", step_boundary=False, next="all read")
        self.assertTrue(runner.ask_close_if_done("p1", time.time() - 5))
        live, = [a for a in rows.live_asks(*rows.read_all()[:2]) if a["by"] == "runner" and a["kind"] == "close"]
        self.assertTrue(checkpoint.due(live, self.cfg, items.checkpoints(), runner._started))

    def test_no_review_before_the_loop_starts(self) -> None:
        runner._started = None
        self.ask()
        fake = FakeDriver(self.cfg)
        runner._checkpoint(self.cfg, fake, self.pool)
        self.assertEqual(fake.calls, [])


class Run(CheckpointCase):
    def test_one_review_row_event_and_no_folder_left(self) -> None:
        ask = self.ask()
        items.add_chat("p1", "owner", "Page words only.")
        items.add_chat("p1", "owner", "Thread words.", via=items.projects()["p1"]["gate"], ref="1700.1")
        seen = {}

        def turn(call: dict) -> Turn:
            snap = paths.checkpoint_dir(ask["id"])
            seen["files"] = sorted(p.name for p in snap.iterdir())
            seen["modes"] = {p.name: p.stat().st_mode & 0o777 for p in snap.iterdir()}
            seen["dir"] = snap.stat().st_mode & 0o777
            seen["chat"] = json.loads((snap / "owner_chat.json").read_text())
            seen["ask"] = json.loads((snap / "ask.json").read_text())
            seen["roots"] = checkpoint.guard_roots(ask["id"], self.cfg)
            return Turn(ok=True, text=GOOD)

        fake = FakeDriver(self.cfg, [turn])
        row = checkpoint.run(ask, self.cfg, fake)
        call, = fake.calls
        snap = paths.checkpoint_dir(ask["id"])
        self.assertEqual(call["purpose"], f"checkpoint:{ask['id']}")
        self.assertEqual(call["opts"], driver_module.checkpoint_opts(self.cfg, [self.folder, snap], ask["id"]))
        self.assertIn(str(snap), call["prompt"])
        self.assertIn(str(self.folder), call["prompt"])
        self.assertEqual(seen["files"], ["ask.json", "owner_chat.json", "records.json", "status.json"])
        self.assertEqual(set(seen["modes"].values()), {0o600})
        self.assertEqual(seen["dir"], 0o700)
        self.assertEqual([m["text"] for m in seen["chat"]], ["Thread words."])
        self.assertEqual(seen["ask"]["id"], ask["id"])
        self.assertNotIn("copied", json.dumps(seen["ask"]["rests_on"]))
        self.assertEqual(seen["roots"], [self.folder, snap])
        self.assertFalse(snap.exists())
        self.assertIsNone(checkpoint.guard_roots(ask["id"], self.cfg))
        self.assertEqual(row["points"], [POINT])
        self.assertEqual(row["error"], "")
        self.assertEqual(row["model"], "opus")
        self.assertEqual(row["prompt_sha"], hashlib.sha256(checkpoint.PROMPT.read_bytes()).hexdigest())
        self.assertEqual(row["prompt_sha"], checkpoint.prompt_sha())
        self.assertEqual(self.reviews(), [row])
        event, = self.events()
        self.assertEqual((event["text"], event["ref"]), (f"Checkpoint review of {ask['id']}: 1 points.", ask["id"]))
        found, decisions, _bad = rows.read_all()
        self.assertFalse([d for d in decisions if d["ask_id"] == ask["id"]])
        self.assertIn(ask["id"], [a["id"] for a in rows.live_asks(found, decisions)])

    def test_once_per_ask_also_on_failure(self) -> None:
        ask = self.ask()
        for script, why in (([Turn(ok=False, error="boom")], "turn: boom"), ([Turn(ok=True, text="no json")],
                                                                              "reply: no JSON object")):
            with self.subTest(why=why):
                paths.checkpoints().unlink(missing_ok=True)
                fake = FakeDriver(self.cfg, script)
                row = checkpoint.run(ask, self.cfg, fake)
                self.assertEqual(row["error"], why)
                self.assertEqual(row["points"], [])
                self.assertEqual(checkpoint.run(ask, self.cfg, fake), row)
                self.assertEqual(len(fake.calls), 1)
                self.assertEqual(len(self.reviews()), 1)
                self.assertFalse(paths.checkpoint_dir(ask["id"]).exists())
        self.assertEqual(self.events(), [])

    def test_the_claude_limit_writes_no_row_so_the_review_runs_after_the_pause(self) -> None:
        ask = self.ask()
        limit = "You've hit your individual spend limit · your 5-hour limit resets 8:50pm (America/Los_Angeles)"
        for turn in (Turn(ok=False, error=limit), Turn(ok=False, refused=True, error=pause.REFUSED)):
            with self.subTest(error=turn.error):
                self.assertIsNone(checkpoint.run(ask, self.cfg, FakeDriver(self.cfg, [turn])))
                self.assertEqual(self.reviews(), [])
                self.assertFalse(paths.checkpoint_dir(ask["id"]).exists())
                pause.clear()
        row = checkpoint.run(ask, self.cfg, FakeDriver(self.cfg, [Turn(ok=True, text=GOOD)]))
        self.assertEqual((row["error"], len(self.reviews())), ("", 1))

    def test_no_review_is_submitted_while_paused(self) -> None:
        self.ask()
        pause.note("You've hit your limit · resets 8:50pm (America/Los_Angeles)")
        self.addCleanup(pause.clear)
        fake = FakeDriver(self.cfg, [Turn(ok=True, text=GOOD)] * 5)
        self.tick(fake)
        self.assertFalse([c for c in fake.calls if c["purpose"].startswith("checkpoint:")])
        self.assertEqual(self.reviews(), [])

    def test_the_runner_submits_each_due_ask_once(self) -> None:
        ask = self.ask()
        fake = FakeDriver(self.cfg, [Turn(ok=False, error="boom")])
        for _ in range(3):
            runner._checkpoint(self.cfg, fake, self.pool)
        self.assertEqual([c["purpose"] for c in fake.calls], [f"checkpoint:{ask['id']}"])
        self.assertEqual(len(self.reviews()), 1)

    def test_the_tick_runs_it(self) -> None:
        ask = self.ask()
        fake = FakeDriver(self.cfg, [lambda call: Turn(ok=True, text=GOOD if call["purpose"].startswith(
            "checkpoint:") else "ok")] * 5)
        self.tick(fake)
        self.assertIn(f"checkpoint:{ask['id']}", [c["purpose"] for c in fake.calls])
        self.assertEqual(len(self.events()), 1)

    def test_in_flight_cap(self) -> None:
        for n in range(3):
            self.ask(ask=f"Close the round {n} or continue?")
        pool = HoldPool()
        cfg = {**self.cfg, "checkpoint_max": 2}
        runner._checkpoint(cfg, FakeDriver(cfg), pool)
        runner._checkpoint(cfg, FakeDriver(cfg), pool)
        self.assertEqual(len(pool.jobs), 2)


class Parse(CheckpointCase):
    def test_errors_name_the_field(self) -> None:
        base = {"points": [POINT], "own_option": None, "open": []}
        for change, field in (({"points": "x"}, "points:"), ({"points": [{**POINT, "lens": "style"}]},
                                                             "points[0].lens:"),
                              ({"points": [{**POINT, "text": 3}]}, "points[0].text:"),
                              ({"points": [{**POINT, "cites": "a"}]}, "points[0].cites:"),
                              ({"own_option": {"why": "w"}}, "own_option.text:"),
                              ({"own_option": {"text": "t"}}, "own_option.why:"),
                              ({"own_option": "x"}, "own_option:"), ({"open": "x"}, "open:"),
                              ({"open": [4]}, "open[0]:")):
            with self.subTest(field=field):
                fields, error = checkpoint.parse(json.dumps({**base, **change}))
                self.assertEqual(fields, {})
                self.assertTrue(error.startswith(field), error)
        self.assertEqual(checkpoint.parse("nothing")[1], "reply: no JSON object")
        self.assertEqual(checkpoint.parse('{"points": []}')[1], "reply: missing own_option, open")

    def test_text_that_is_only_a_link_is_refused(self) -> None:
        base = {"points": [POINT], "own_option": None, "open": []}
        fields, error = checkpoint.parse(json.dumps({**base, "points": [{**POINT, "text": "<https://z.example>"}]}))
        self.assertEqual((fields, error[:len("points[0].text:")]), ({}, "points[0].text:"))
        self.assertEqual(checkpoint.parse(json.dumps({**base, "open": ["https://z.example"]}))[1][:7], "open[0]")

    def test_links_are_removed(self) -> None:
        text = ("See https://example.org/a?b=1 and www.example.com/x and <https://slack.example/p|the post> "
                "and <https://z.example> here.")
        fields, error = checkpoint.parse(json.dumps({
            "points": [{**POINT, "text": text, "cites": ["http://x.example/y", "a.py:1"]}],
            "own_option": {"text": text, "why": text}, "open": [text]}))
        self.assertEqual(error, "")
        for value in (fields["points"][0]["text"], fields["own_option"]["text"], fields["own_option"]["why"],
                      fields["open"][0]):
            self.assertEqual(value, "See and and and here.")
        self.assertEqual(fields["points"][0]["cites"], ["a.py:1"])
        self.assertEqual(checkpoint.parse(json.dumps({"points": [{**POINT, "text": "https://x.example"}],
                                                      "own_option": None, "open": []}))[1][:15], "points[0].text:")

    def test_caps(self) -> None:
        long = "word " * 400
        fields, error = checkpoint.parse(json.dumps({
            "points": [{**POINT, "text": long, "cites": ["a:1", "b:2", "c:3", "d:4"]}] * 7,
            "own_option": {"text": long, "why": long}, "open": ["one", "two", "three", "four"]}))
        self.assertEqual(error, "")
        self.assertEqual(len(fields["points"]), checkpoint.MAX_POINTS)
        self.assertTrue(all(len(p["text"]) <= checkpoint.MAX_POINT for p in fields["points"]))
        self.assertEqual(len(fields["points"][0]["cites"]), checkpoint.MAX_CITES)
        self.assertLessEqual(len(fields["own_option"]["text"]), checkpoint.MAX_OPTION)
        self.assertEqual(fields["open"], ["one", "two", "three"])

    def test_lenses_match_the_prompt(self) -> None:
        text = checkpoint.PROMPT.read_text(encoding="utf-8")
        self.assertIn("one of: " + ", ".join(checkpoint.LENSES) + '>"', text)


class Guard(CheckpointCase):
    def setUp(self) -> None:
        super().setUp()
        self.live = self.ask()
        self.snap = paths.checkpoint_dir(self.live["id"])
        self.snap.mkdir(parents=True)
        (self.snap / "records.json").write_text("{}")
        self.roots = [self.folder, self.snap]
        self.blocked = config.DEFAULTS["blocked_parts"]

    def check(self, tool: str, roots=None, **tool_input) -> str:
        return guard.checkpoint_refusal({"tool_name": tool, "tool_input": tool_input, "cwd": str(self.tmp)},
                                        self.roots if roots is None else roots, self.blocked)

    def test_reads_inside_are_allowed(self) -> None:
        self.assertEqual(self.check("Read", file_path=str(self.folder / "notes.md")), "")
        self.assertEqual(self.check("Read", file_path=str(self.snap / "records.json")), "")
        self.assertEqual(self.check("Grep", pattern="x", path=str(self.snap)), "")

    def test_outside_state_dir_and_blocked_are_refused(self) -> None:
        token = paths.home() / "slack_bot_token"
        token.write_text("xoxb")
        self.assertIn("outside", self.check("Read", file_path=str(self.repo / "notes" / "findings.md")))
        self.assertIn("outside", self.check("Read", file_path=str(token)))
        self.assertIn("state dir", self.check("Read", roots=[self.tmp], file_path=str(token)))
        self.assertIn("state dir", self.check("Grep", roots=[self.tmp], pattern="x", path=str(self.tmp)))
        self.assertIn("blocked", self.check("Read", file_path=str(self.folder / "data" / "x.csv")))
        self.assertIn("blocked folder", self.check("Grep", pattern="x", path=str(self.folder)))
        claude = self.tmp / "claude"
        claude.mkdir()
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(claude)}):
            self.assertIn("config folder", self.check("Read", roots=[self.tmp], file_path=str(claude / "x.json")))

    def test_other_tools_are_refused(self) -> None:
        for tool in ("Bash", "Edit", "Write", "Agent", "WebFetch", "Skill", "mcp__s__slack_send_message"):
            self.assertIn("has no tool", self.check(tool, file_path=str(self.folder / "notes.md"), command="ls"))

    def test_guard_roots(self) -> None:
        self.assertEqual(checkpoint.guard_roots(self.live["id"], self.cfg), self.roots)
        self.assertIsNone(checkpoint.guard_roots("p1-close-99", self.cfg))
        self.assertIsNone(checkpoint.guard_roots("../x", self.cfg))
        self.snap.joinpath("records.json").unlink()
        self.snap.rmdir()
        self.assertIsNone(checkpoint.guard_roots(self.live["id"], self.cfg))

    def test_the_hook_fails_closed(self) -> None:
        refuse = lambda data: guard.checkpoint_refusal(data, self.roots, self.blocked)  # noqa: E731
        self.assertEqual(guard.read_hook("not json", refuse)[0], 2)
        self.assertEqual(guard.read_hook("[]", refuse)[0], 2)
        self.assertEqual(guard.read_hook("{}", lambda data: 1 / 0)[0], 2)
        allowed = json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(self.snap / "records.json")}})
        self.assertEqual(guard.read_hook(allowed, refuse), (0, ""))

    def test_the_options(self) -> None:
        opts = driver_module.checkpoint_opts(self.cfg, self.roots, self.live["id"])
        self.assertEqual((opts.model, opts.tools, opts.mcp, opts.permission_mode),
                         ("opus", "Read,Glob,Grep", "none", "dontAsk"))
        self.assertEqual(opts.allowed_tools, ("Read", "Glob", "Grep"))
        for tool in ("Bash", "Edit", "Write", "Agent", "WebFetch", "Skill"):
            self.assertIn(tool, opts.disallowed_tools)
        self.assertEqual(opts.add_dirs, tuple(str(r) for r in self.roots))
        hook, = json.loads(opts.settings_json)["hooks"]["PreToolUse"]
        self.assertEqual(hook["matcher"], "*")
        self.assertTrue(hook["hooks"][0]["command"].endswith(f"pi guard --checkpoint {self.live['id']}"))

    def test_the_desk_guard_is_unchanged(self) -> None:
        desk_dir = paths.desk_dir("p1")
        desk_dir.mkdir(parents=True)
        data = {"tool_name": "Read", "tool_input": {"file_path": str(desk_dir / "records" / "x")},
                "cwd": str(desk_dir)}
        self.assertEqual(guard.desk_refusal(data, [desk_dir, self.folder], self.blocked), "")
        data["tool_input"]["file_path"] = str(paths.home() / "slack_bot_token")
        self.assertIn("outside", guard.desk_refusal(data, [desk_dir, self.folder], self.blocked))


class Post(CheckpointCase):
    def test_post_only_while_live_and_with_points(self) -> None:
        ask = self.ask()
        event = {"kind": "checkpoint", "ref": ask["id"], "project": "p1", "text": "t"}
        live = {ask["id"]: ask}
        self.assertIsNone(runner._event_post(self.cfg, None, {}, event, live))
        checkpoint.run(ask, self.cfg, FakeDriver(self.cfg, [Turn(ok=True, text=GOOD)]))
        body = runner._event_post(self.cfg, None, {}, event, live)
        self.assertTrue(body.startswith(f"**Checkpoint review** of ask {ask['id']} (advisory"))
        self.assertIn(POINT["text"], body)
        self.assertIn("Run three more reps.", body)
        self.assertIsNone(runner._event_post(self.cfg, None, {}, event, {}))

    def test_a_review_without_points_has_no_event_and_no_post(self) -> None:
        ask = self.ask()
        row = checkpoint.run(ask, self.cfg, FakeDriver(self.cfg, [Turn(ok=True, text='{"points": [], "own_option": null, "open": []}')]))
        self.assertEqual((row["points"], row["error"]), ([], ""))
        self.assertEqual(self.events(), [])
        event = {"kind": "checkpoint", "ref": ask["id"], "project": "p1", "text": "t"}
        self.assertIsNone(runner._event_post(self.cfg, None, {}, event, {ask["id"]: ask}))

    def test_no_post_for_an_error_row(self) -> None:
        ask = self.ask()
        checkpoint.run(ask, self.cfg, FakeDriver(self.cfg, [Turn(ok=False, error="boom")]))
        event = {"kind": "checkpoint", "ref": ask["id"], "project": "p1", "text": "t"}
        self.assertIsNone(runner._event_post(self.cfg, None, {}, event, {ask["id"]: ask}))

    def test_post_fits(self) -> None:
        long = "x" * checkpoint.MAX_POINT
        row = {"ask_id": "p1-close-1", "points": [{"lens": "goal", "text": long, "cites": ["c" * 200] * 3}] * 5,
               "own_option": {"text": long, "why": long}, "open": [long] * 3}
        body = checkpoint.post(row, {"id": "p1-close-1"}, {"port": 9999})
        self.assertLessEqual(len(body), checkpoint.MAX_POST)
        self.assertIn("p1-close-1", body.splitlines()[0])

    def test_a_long_post_is_cut_at_a_sentence_end(self) -> None:
        # p16: 10 of 10 review posts were cut mid-word.
        point = "The gain rests on one seed. " * 14
        row = {"ask_id": "p1-close-1", "points": [{"lens": "numbers", "text": point.strip()}] * 9, "open": []}
        body = checkpoint.post(row, {"id": "p1-close-1"}, {"port": 9999})
        self.assertLessEqual(len(body), checkpoint.MAX_POST)
        self.assertTrue(body.endswith("one seed.\n(Cut to fit. The whole review is on the page: "
                                      "http://127.0.0.1:9999/)"), body[-120:])
        self.assertEqual(checkpoint._fit("one two\nthree four", 14, "M"), "one two\nM")
        self.assertEqual(checkpoint._fit("one two three four", 14, "M"), "one two…\nM")
        self.assertEqual(checkpoint._fit("It is. More words here", 14, "M"), "It is.\nM")
        self.assertEqual(checkpoint._fit("It is.", 6, "M"), "It is.")


class GuardCommand(EvCase):
    """`ev pi guard --checkpoint <ask_id>`: refuses everything for an unknown ask; reads only in its roots."""

    def _run(self, ask_id, data):
        import contextlib
        import io
        from ev import cli
        err = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(json.dumps(data))), contextlib.redirect_stderr(err):
            code = cli.main(["pi", "guard", "--checkpoint", ask_id])
        return code, err.getvalue()

    def test_unknown_ask_refuses_every_call(self):
        code, err = self._run("p9-close-1", {"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}})
        self.assertEqual(code, 2)
        self.assertIn("no checkpoint review is running", err)

    def test_bad_name_refuses(self):
        code, _err = self._run("../x", {"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}})
        self.assertEqual(code, 2)


class ReviewFixes(CheckpointCase):
    """Fixes from the code review of 2026-12-03 (p7)."""

    def test_no_link_or_mention_survives_cleaning(self) -> None:
        for text in ("<<x>!channel> hi", "<<x>mailto:a@b.c|click> z", "see evil.com/login now",
                     "[x](evil.com) here", "ftp://h/x there", "<@U123> ping"):
            with self.subTest(text=text):
                clean = checkpoint._clean(text, 400)
                self.assertNotIn("<", clean)
                self.assertNotIn(">", clean)
                self.assertNotIn("evil.com", clean)
                self.assertNotIn("://", clean)
                self.assertNotIn("mailto", clean)

    def test_plain_text_and_cites_survive_cleaning(self) -> None:
        self.assertEqual(checkpoint._clean("The gain (2.1 vs 1.9) is in notes/results.md:12-14.", 400),
                         "The gain (2.1 vs 1.9) is in notes/results.md:12-14.")

    def test_a_session_that_raises_still_writes_one_row(self) -> None:
        ask = self.ask()

        fake = FakeDriver(self.cfg)
        with mock.patch.object(fake, "one_shot", side_effect=OSError("lock")) as call:
            checkpoint.run(ask, self.cfg, fake)
            checkpoint.run(ask, self.cfg, fake)
        self.assertEqual(call.call_count, 1)
        found = self.reviews()
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["error"].startswith("turn: OSError"))
        self.assertFalse(paths.checkpoint_dir(ask["id"]).exists())

    def test_an_ask_that_ended_before_the_job_ran_gets_no_session(self) -> None:
        ask = self.ask()
        status, _row = items.end_ask(ask["id"], "withdrawn", reason="not needed any more now", by="owner", via="cli")
        self.assertEqual(status, 200)
        fake = FakeDriver(self.cfg, [Turn(ok=True, text="{}")])
        self.assertIsNone(checkpoint.run(ask, self.cfg, fake))
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.reviews(), [])

    def test_recover_removes_left_snapshot_folders(self) -> None:
        left = paths.checkpoint_dir("p1-close-9")
        left.mkdir(parents=True)
        (left / "records.json").write_text("{}", encoding="utf-8")
        runner.recover()
        self.assertFalse(left.exists())

    def test_a_linked_handoff_is_not_copied(self) -> None:
        target = paths.home() / "secret.txt"
        target.write_text("token", encoding="utf-8")
        paths.handoff_dir("p1").mkdir(parents=True, exist_ok=True)
        link = paths.handoff("p1")
        link.unlink(missing_ok=True)
        link.symlink_to(target)
        out = desk.snapshot("p1")
        self.assertFalse((out / "records" / "handoff.md").exists() or (out / "handoff.md").exists())
