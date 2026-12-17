"""The gated self-update (design section 27, batch 3): the ask, `ev pi update`, and the six steps of
ev/selfupdate.py with a fake for every outside act (no test runs gh, claude or a bin/ev)."""
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from ev import asks, cli, config, daemons, guard, items, paths, rows, selfupdate, titles
from tests.fakes import good_ask
from tests.test_cli import CliCase

HEAD = "0123456789abcdef0123456789abcdef01234567"
OTHER_HEAD = "f" * 40
LINK = "https://github.com/jjshoots/EV/pull/12"
NEW = "0.4.7"
OLD = "0.4.6"


def update_ask(**changes) -> dict:
    """A valid approve ask of a self-update to NEW through PR 12."""
    ask = good_ask(kind="approve", reversible="no", touches="EV itself: main and the install", link=LINK,
                   ask="Merge PR 12 and update EV to 0.4.7?",
                   choices=[{"key": "update", "text": "Merge and update.", "consequence": "EV restarts on 0.4.7.",
                             "usd": 0},
                            {"key": "wait", "text": "Not now.", "consequence": "Nothing changes.", "usd": 0}],
                   pick="update", self_update={"pr": 12, "head": HEAD, "version": NEW})
    ask.update(changes)
    return ask


class FakeTools:
    """Every outside act of a self-update, scripted. `results` maps a command's first words to (code, out, err);
    `claude plugin update` makes the new version's folder and moves the install record to it (like the CLI), unless
    `makes_new` is False. `ours`, `beat`, `page` and `version` script the new EV; after the old folder's `ev start`
    the old version runs, unless `old_runs` is False."""

    def __init__(self, new: Path, results: dict | None = None, makes_new: bool = True, live: list | None = None,
                 ours: bool = True, beat: bool = True, page: int = 200, version: str = NEW,
                 old_runs: bool = True) -> None:
        self.new, self.makes_new, self.live = new, makes_new, list(live or [0])
        self.ours, self.beat, self.page, self.version, self.old_runs = ours, beat, page, version, old_runs
        self.results = {("gh", "pr", "view"): (0, json.dumps({"headRefOid": HEAD, "baseRefName": "main",
                                                               "state": "OPEN"}), ""),
                        **(results or {})}
        self.calls: list[list[str]] = []
        self.now = time.time()
        self.slept = 0.0

    def run(self, argv, cwd=None):
        self.calls.append(list(argv))
        if argv[:3] == ["claude", "plugin", "update"] and self.makes_new:
            (self.new / ".claude-plugin").mkdir(parents=True, exist_ok=True)
            (self.new / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "ev", "version": NEW}))
            config.installed_plugins_file().write_text(json.dumps({"plugins": {"ev@ev-market": [
                {"scope": "user", "installPath": str(self.new), "version": NEW, "lastUpdated": "2026-12-18"}]}}))
        if Path(argv[0]).parent.parent.name == OLD and argv[1] == "start" and self.old_runs:
            self.ours, self.beat, self.page, self.version = True, True, 200, OLD
        for size in (4, 3, 2):
            key = tuple(argv[:size])
            if key in self.results:
                return self.results[key]
        if argv[0].endswith("/bin/ev") and (Path(argv[0]).parent.parent.name, argv[1]) in self.results:
            return self.results[(Path(argv[0]).parent.parent.name, argv[1])]
        return 0, "", ""

    def page_status(self, url):
        return self.page

    def sleep(self, seconds):
        self.slept += seconds
        self.now += seconds

    def clock(self):
        return self.now

    def live_turns(self):
        return self.live.pop(0) if len(self.live) > 1 else self.live[0]

    def daemons_ours(self):
        return self.ours

    def heartbeat(self):
        return (float(int(self.now)) if self.beat else 0.0), self.version  # whole seconds, as rows.now() writes


class SelfUpdateCase(CliCase):
    def setUp(self) -> None:
        super().setUp()
        (self.repo / ".claude-plugin").mkdir()
        (self.repo / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "ev", "version": OLD}))
        self.set_origin("git@github.com:jjshoots/EV.git")
        claude = self.tmp / "claude"
        old = os.environ.get("CLAUDE_CONFIG_DIR")
        self.addCleanup(lambda: os.environ.pop("CLAUDE_CONFIG_DIR", None) if old is None
                        else os.environ.__setitem__("CLAUDE_CONFIG_DIR", old))
        os.environ["CLAUDE_CONFIG_DIR"] = str(claude)
        self.cache = claude / "plugins" / "cache" / "ev-market" / "ev"
        self.old = self.cache / OLD
        (self.old / ".claude-plugin").mkdir(parents=True)
        (self.old / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "ev", "version": OLD}))
        config.installed_plugins_file().write_text(json.dumps({"plugins": {"ev@ev-market": [
            {"scope": "user", "installPath": str(self.old), "version": OLD, "lastUpdated": "2026-12-17"}]}}))
        self.new = self.cache / NEW
        self.project = self.make_project("Update EV?")

    def set_origin(self, *urls: str) -> None:
        """Write the repo's `origin` remote with these urls (none: no origin)."""
        file = self.repo / ".git" / "config"
        text = file.read_text(encoding="utf-8").split('[remote "origin"]')[0]
        if urls:
            text += '[remote "origin"]\n' + "".join(f"\turl = {url}\n" for url in urls)
        file.write_text(text, encoding="utf-8")

    def raise_update(self, project: dict | None = None, **changes) -> tuple[int, str, str]:
        self.as_pi(project or self.project)
        return self.ev("pi", "ask", self.write_json("u.json", update_ask(**changes)))

    def approved(self, key: str = "update", by: str = "owner", at: str | None = None) -> str:
        """An update ask of the project, answered `key` by `by` (at `at`). Returns its id."""
        code, out, err = self.raise_update()
        self.assertEqual(code, 0, err)
        ask_id = out.split("Ask: ", 1)[1].strip()
        extra = {"reply_ref": "1700.1"} if by == "agent" else {}
        with mock.patch.object(rows, "now", return_value=at or rows.now()):
            status, row = rows.end_ask(ask_id, "answer", key, by=by, via="page", **extra)
        self.assertEqual(status, 200, row)
        return ask_id

    def update(self, ask_id: str) -> tuple[int, str, str, mock.Mock]:
        self.as_pi(self.project)
        with mock.patch.object(cli, "spawn_selfupdate", return_value=4242) as spawn:
            code, out, err = self.ev("pi", "update", "--ask", ask_id)
        return code, out, err, spawn

    def update_events(self) -> list[str]:
        return [e["text"] for e in items.events(project=self.project["id"]) if e["kind"] == selfupdate.EVENT]


class AskTest(SelfUpdateCase):
    def refused(self, why: str, **changes) -> None:
        code, _out, err = self.raise_update(**changes)
        self.assertEqual(code, 1, err)
        self.assertIn(why, err)
        self.assertEqual([a for a in self.asks_of(self.project["id"]) if a.get("kind") == "approve"], [])

    def test_a_valid_self_update_ask_is_written(self):
        code, _out, err = self.raise_update()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.asks_of(self.project["id"])[-1]["self_update"], {"pr": 12, "head": HEAD,
                                                                                "version": NEW})

    def test_only_an_approve_ask_carries_it(self):
        self.refused("only an approve ask carries a self-update", kind="direction")

    def test_it_is_not_reversible(self):
        self.refused("a self-update is not reversible", reversible="yes")

    def test_its_link_is_the_pull_request(self):
        self.refused("a self-update links its pull request", link="https://github.com/jjshoots/EV/pull/13")

    def test_its_head_is_a_full_sha(self):
        self.refused("self_update.head", self_update={"pr": 12, "head": HEAD[:12], "version": NEW})

    def test_its_fields_are_exact(self):
        self.refused("exactly pr, head, version", self_update={"pr": 12, "head": HEAD})

    def test_it_has_the_choice_update(self):
        self.refused("the choice key update", choices=[
            {"key": "go", "text": "Go.", "consequence": "It runs.", "usd": 0},
            {"key": "wait", "text": "Wait.", "consequence": "Nothing.", "usd": 0}], pick="go")

    def test_only_evs_own_repo_may_ask(self):
        (self.repo / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "tides"}))
        self.refused("the project's repo is not EV")

    def test_the_pull_request_is_in_evs_own_github_repo(self):
        self.refused("the pull request is not in EV's own repo, jjshoots/EV",
                     link="https://github.com/someone/EV/pull/12")

    def test_the_repo_match_ignores_case(self):
        code, _out, err = self.raise_update(link="https://github.com/JJShoots/ev/pull/12")
        self.assertEqual(code, 0, err)

    def test_an_unknown_origin_is_refused(self):
        for urls in ((), ("https://example.org/jjshoots/EV.git",), ("git@github.com:jjshoots/EV.git",) * 2):
            with self.subTest(urls=urls):
                self.set_origin(*urls)
                self.refused("cannot tell EV's GitHub repo")

    def test_the_origin_is_read_from_each_url_form_and_a_work_tree(self):
        for url in ("https://github.com/jjshoots/EV", "https://github.com/jjshoots/EV.git",
                    "git@github.com:jjshoots/EV.git", "ssh://git@github.com/jjshoots/EV.git"):
            with self.subTest(url=url):
                self.set_origin(url)
                self.assertEqual(asks.origin_repo(self.repo), "jjshoots/EV")
        tree, folder = self.tmp / "tree", self.repo / ".git" / "worktrees" / "tree"
        tree.mkdir()
        folder.mkdir(parents=True)
        (folder / "commondir").write_text("../..\n")
        (tree / ".git").write_text(f"gitdir: {folder}\n")
        self.assertEqual(asks.origin_repo(tree), "jjshoots/EV")

    def test_its_pr_version_and_link_are_exact(self):
        for pr in (True, 0, "12"):
            with self.subTest(pr=pr):
                self.refused("self_update.pr", self_update={"pr": pr, "head": HEAD, "version": NEW})
        for version in ("0.4", "../0.4.7"):
            with self.subTest(version=version):
                self.refused("self_update.version", self_update={"pr": 12, "head": HEAD, "version": version})
        self.refused("a self-update links its pull request", link=LINK.replace("https", "http"))

    def test_a_question_cannot_carry_it(self):
        question = asks.question_ask("p1", "Which year?", "A fact is missing.", by="pi")
        self.assertEqual(asks.refusals(question), [])
        self.assertEqual(asks.refusals({**question, "self_update": {"pr": 12}}),
                         ["self_update: only an approve ask carries a self-update"])

    def test_is_ev_repo_fails_closed(self):
        manifest = self.repo / ".claude-plugin" / "plugin.json"
        self.assertTrue(asks.is_ev_repo(self.repo))
        self.assertFalse(asks.is_ev_repo(None))
        for text in ("not json", "[]", "{}"):
            manifest.write_text(text)
            self.assertFalse(asks.is_ev_repo(self.repo), text)
        manifest.unlink()
        self.assertFalse(asks.is_ev_repo(self.repo))


class PiUpdateTest(SelfUpdateCase):
    def refused(self, ask_id: str, why: str) -> None:
        before = self.update_events()
        code, _out, err, spawn = self.update(ask_id)
        self.assertEqual(code, 1, err)
        self.assertIn(why, err)
        spawn.assert_not_called()
        self.assertEqual(self.update_events(), before)

    def test_the_owners_answer_starts_it_once(self):
        ask_id = self.approved()
        code, out, err, spawn = self.update(ask_id)
        self.assertEqual(code, 0, err)
        self.assertIn("End your turn.", out)
        spawn.assert_called_once_with(ask_id)
        self.assertEqual(self.update_events(), ["The owner approved the self-update to 0.4.7 (PR #12); EV starts it."])
        self.refused(ask_id, "was started already; an approval is used once")

    def test_an_unanswered_ask_is_refused(self):
        code, out, err = self.raise_update()
        self.assertEqual(code, 0, err)
        self.refused(out.split("Ask: ", 1)[1].strip(), "is not answered; wait for the owner's answer")

    def test_another_answer_is_refused(self):
        self.refused(self.approved(key="wait"), "not with update")

    def reply(self, frm: str, ref: str, text: str = "update") -> None:
        """A thread reply EV read into the project's chat, from the owner or a collaborator."""
        extra = {"author_id": "U2", "author": "Lee"} if frm == "collaborator" else {}
        items.add_chat(self.project["id"], frm, text, via=self.project["gate"], ref=ref, sent_at=time.time() + 1,
                       **extra)

    def test_an_owner_reply_the_pi_recorded_starts_it(self):
        code, out, err = self.raise_update()
        self.assertEqual(code, 0, err)
        ask_id = out.split("Ask: ", 1)[1].strip()
        self.reply("owner", "1700.9")
        code, _out, err = self.ev("pi", "answer", "--ask", ask_id, "--key", "update", "--reply", "1700.9")
        self.assertEqual(code, 0, err)
        code, out, err, spawn = self.update(ask_id)
        self.assertEqual(code, 0, err)
        spawn.assert_called_once_with(ask_id)

    def test_a_collaborator_reply_the_pi_recorded_is_refused(self):
        code, out, err = self.raise_update()
        self.assertEqual(code, 0, err)
        ask_id = out.split("Ask: ", 1)[1].strip()
        self.reply("collaborator", "1700.8")
        status, row = rows.end_ask(ask_id, "answer", "update", by="agent", via=self.project["gate"],
                                   reply_ref="1700.8")
        self.assertEqual(status, 200, row)
        self.refused(ask_id, "does not rest on a thread reply of the owner")

    def test_an_answer_the_agent_recorded_with_no_owner_reply_is_refused(self):
        self.refused(self.approved(by="agent"), "does not rest on a thread reply of the owner")

    def test_an_owner_reply_written_before_the_ask_is_refused(self):
        code, out, err = self.raise_update()
        self.assertEqual(code, 0, err)
        ask_id = out.split("Ask: ", 1)[1].strip()
        items.add_chat(self.project["id"], "owner", "update", via=self.project["gate"], ref="1700.7", sent_at=1.0)
        self.assertEqual(rows.end_ask(ask_id, "answer", "update", by="agent", via=self.project["gate"],
                                      reply_ref="1700.7")[0], 200)
        self.refused(ask_id, "does not rest on a thread reply of the owner")

    def recorded(self, sent_at: float, via: str = "", asked: str | None = None) -> str:
        """An update ask (raised at `asked`) the agent answered from an owner reply written at `sent_at` via `via`."""
        with mock.patch.object(rows, "now", return_value=asked or rows.now()):
            code, out, err = self.raise_update()
        self.assertEqual(code, 0, err)
        ask_id = out.split("Ask: ", 1)[1].strip()
        items.add_chat(self.project["id"], "owner", "update", via=via or self.project["gate"], ref="1700.6",
                       sent_at=sent_at)
        self.assertEqual(rows.end_ask(ask_id, "answer", "update", by="agent", via=self.project["gate"],
                                      reply_ref="1700.6")[0], 200)
        return ask_id

    def test_an_old_owner_reply_recorded_now_is_refused(self):
        # The agent may record the answer long after the owner wrote it: the age counts from the reply.
        asked = (datetime.now().astimezone() - timedelta(hours=30)).isoformat(timespec="seconds")
        self.refused(self.recorded(time.time() - 25 * 3600, asked=asked), "older than 24 hours")

    def test_an_owner_reply_from_another_surface_is_refused(self):
        self.refused(self.recorded(time.time() + 1, via="page"), "does not rest on a thread reply of the owner")

    def test_a_spawn_that_fails_says_the_approval_is_used(self):
        ask_id = self.approved()
        self.as_pi(self.project)
        with mock.patch.object(cli, "spawn_selfupdate", side_effect=OSError(13, "Permission denied")):
            code, _out, err = self.ev("pi", "update", "--ask", ask_id)
        self.assertEqual(code, 1)
        self.assertIn("could not start (Permission denied); the approval is used", err)
        self.assertTrue(selfupdate.used(ask_id))

    def test_an_answer_by_the_runner_is_refused(self):
        self.refused(self.approved(by="runner"), "only the owner's own answer")

    def test_an_answer_older_than_24_hours_is_refused(self):
        old = (datetime.now().astimezone() - timedelta(hours=25)).isoformat(timespec="seconds")
        self.refused(self.approved(at=old), "older than 24 hours")

    def test_an_ask_with_no_self_update_is_refused(self):
        self.as_pi(self.project)
        code, out, err = self.ev("pi", "ask", self.write_json("a.json", good_ask(kind="approve")))
        self.assertEqual(code, 0, err)
        ask_id = out.split("Ask: ", 1)[1].strip()
        self.assertEqual(rows.end_ask(ask_id, "answer", "Continue", by="owner", via="page")[0], 200)
        self.refused(ask_id, "carries no self_update")

    def test_an_ask_of_another_project_is_refused(self):
        ask_id = self.approved()
        other = self.make_project("Another one")
        self.as_pi(other)
        with mock.patch.object(cli, "spawn_selfupdate") as spawn:
            code, _out, err = self.ev("pi", "update", "--ask", ask_id)
        self.assertEqual(code, 1)
        self.assertIn("is not an ask of this project", err)
        spawn.assert_not_called()

    def test_an_installed_version_is_refused(self):
        ask_id = self.approved()
        self.new.mkdir(parents=True)
        self.refused(ask_id, "0.4.7 is installed already")

    def test_an_unknown_ask_is_refused(self):
        self.refused("p1-approve-99", "no ask p1-approve-99")

    def test_only_a_pi_runs_it(self):
        ask_id = self.approved()
        for name in ("EV_PROJECT", "EV_TOKEN"):
            os.environ.pop(name, None)
        with mock.patch.object(cli, "spawn_selfupdate") as spawn:
            code, _out, err = self.ev("pi", "update", "--ask", ask_id)
        self.assertEqual(code, 1)
        self.assertIn("EV_TOKEN", err)
        spawn.assert_not_called()

    def test_an_agent_cannot_run_ev_selfupdate(self):
        ask_id = self.approved()
        self.as_pi(self.project)
        with mock.patch.object(selfupdate, "run") as run:
            code, _out, err = self.ev("selfupdate", "--ask", ask_id)
        self.assertEqual(code, 1)
        self.assertIn("only the owner runs this command", err)
        run.assert_not_called()

    def test_the_spawned_process_gets_no_agent_token(self):
        self.as_pi(self.project)
        paths.ensure()
        with mock.patch.object(cli.subprocess, "Popen") as popen:
            popen.return_value.pid = 7
            self.assertEqual(cli.spawn_selfupdate("p1-approve-1"), 7)
        argv, kwargs = popen.call_args[0][0], popen.call_args[1]
        self.assertEqual(argv[-4:], ["ev", "selfupdate", "--ask", "p1-approve-1"])
        self.assertTrue(kwargs["start_new_session"])
        self.assertNotIn("EV_TOKEN", kwargs["env"])
        self.assertNotIn("EV_PROJECT", kwargs["env"])

    def test_the_guard_and_the_deny_list_still_refuse_the_pis_own_merge(self):
        self.assertIn("Bash(gh pr merge*)", config.DEFAULTS["pi_disallowed_tools"])
        self.assertIn("merging", guard.refusal(f"gh pr merge 12 --merge --match-head-commit {HEAD}", self.repo, []))


class RunTest(SelfUpdateCase):
    def started(self) -> str:
        ask_id = self.approved()
        self.assertEqual(self.update(ask_id)[0], 0)
        return ask_id

    def run_with(self, ask_id: str, **fake) -> tuple[int, FakeTools]:
        tools = FakeTools(self.new, **fake)
        return selfupdate.run(ask_id, tools), tools

    def ev_calls(self, tools: FakeTools) -> list[tuple[str, str]]:
        return [(Path(c[0]).parent.parent.name, c[1]) for c in tools.calls if c[0].endswith("/bin/ev")]

    def test_the_happy_path_runs_the_six_steps_in_order(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, live=[2, 1, 0])
        self.assertEqual(code, 0, self.update_events())
        self.assertEqual(tools.calls, [
            ["gh", "pr", "view", "12", "--repo", "jjshoots/EV", "--json", "headRefOid,baseRefName,state"],
            ["gh", "pr", "merge", "12", "--repo", "jjshoots/EV", "--merge", "--match-head-commit", HEAD],
            ["claude", "plugin", "marketplace", "update", "ev-market"],
            ["claude", "plugin", "update", "ev@ev-market"],
            [str(self.new / "bin" / "ev"), "doctor"],
            [str(self.old / "bin" / "ev"), "stop"],
            [str(self.new / "bin" / "ev"), "start"]])
        self.assertEqual(tools.slept, 2 * selfupdate.WAIT_STEP_SECONDS)
        said = self.update_events()
        self.assertEqual(len(said), 8, said)
        self.assertEqual(said[-1], "EV is updated to 0.4.7 and running (PR #12).")
        again = FakeTools(self.new)
        self.assertEqual(selfupdate.run(ask_id, again), 1)  # once only
        self.assertEqual(again.calls, [])

    def test_it_runs_only_after_ev_pi_update(self):
        code, tools = self.run_with(self.approved())
        self.assertEqual(code, 1)
        self.assertEqual(tools.calls, [])

    def test_a_head_that_moved_stops_before_the_merge(self):
        ask_id = self.started()
        moved = (0, json.dumps({"headRefOid": OTHER_HEAD, "baseRefName": "main", "state": "OPEN"}), "")
        code, tools = self.run_with(ask_id, results={("gh", "pr", "view"): moved})
        self.assertEqual(code, 1)
        self.assertEqual(len(tools.calls), 1)
        self.assertIn("not the approved 0123456789ab; nothing was merged", self.update_events()[-1])

    def test_a_base_other_than_main_stops_before_the_merge(self):
        ask_id = self.started()
        other = (0, json.dumps({"headRefOid": HEAD, "baseRefName": "dev", "state": "OPEN"}), "")
        code, tools = self.run_with(ask_id, results={("gh", "pr", "view"): other})
        self.assertEqual((code, len(tools.calls)), (1, 1))
        self.assertIn("not open into main", self.update_events()[-1])

    def test_a_failed_merge_stops_with_no_admin(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, results={("gh", "pr", "merge"): (1, "", "base branch policy prohibits")})
        self.assertEqual(code, 1)
        self.assertEqual(len(tools.calls), 2)
        self.assertNotIn("--admin", tools.calls[1])
        self.assertIn("the merge of PR #12 failed (base branch policy prohibits)", self.update_events()[-1])

    def test_a_failed_plugin_update_stops_and_ev_runs_as_before(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, results={("claude", "plugin", "update"): (1, "", "no network")})
        self.assertEqual(code, 1)
        self.assertEqual(self.ev_calls(tools), [])
        self.assertIn("failed (no network); PR #12 is merged; EV runs as before.", self.update_events()[-1])

    def test_a_failed_doctor_stops_before_the_restart(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, results={(NEW, "doctor"): (1, "pass  python\nFAIL  config: x", "")})
        self.assertEqual(code, 1)
        self.assertEqual(self.ev_calls(tools), [(NEW, "doctor"), (OLD, "doctor")])
        self.assertIn("its doctor failed (FAIL config: x)", self.update_events()[-1])
        self.assertIn("reinstall 0.4.6 by hand", self.update_events()[-1])

    def test_a_doctor_failure_the_old_install_shares_passes(self):
        ask_id = self.started()
        fail = (1, "pass  python\nFAIL  slack gate C1: Slack is not set up", "")
        code, tools = self.run_with(ask_id, results={(NEW, "doctor"): fail, (OLD, "doctor"): fail})
        self.assertEqual(code, 0, self.update_events())
        self.assertEqual(self.ev_calls(tools)[:3], [(NEW, "doctor"), (OLD, "doctor"), (OLD, "stop")])
        self.assertIn("its failures fail in the old one too", " ".join(self.update_events()))

    def test_a_doctor_failure_only_the_new_install_has_stops(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, results={
            (NEW, "doctor"): (1, "FAIL  slack gate C1: Slack is not set up\nFAIL  config: x", ""),
            (OLD, "doctor"): (1, "FAIL  slack gate C1: Slack is not set up", "")})
        self.assertEqual(code, 1)
        self.assertEqual(self.ev_calls(tools), [(NEW, "doctor"), (OLD, "doctor")])
        self.assertIn("its doctor failed (FAIL config: x)", self.update_events()[-1])

    def test_a_doctor_that_fails_with_no_fail_line_stops(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, results={(NEW, "doctor"): (1, "", "Traceback: boom")})
        self.assertEqual(code, 1)
        self.assertIn("its doctor failed (Traceback: boom)", self.update_events()[-1])

    def test_a_heartbeat_of_another_version_rolls_back(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, version=OLD)
        self.assertEqual(code, 1)
        self.assertEqual(self.ev_calls(tools)[-2:], [(NEW, "stop"), (OLD, "start")])
        self.assertIn("the heartbeat is not of 0.4.7", self.update_events()[-1])

    def test_a_missing_new_folder_stops_before_the_doctor(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, makes_new=False)
        self.assertEqual(code, 1)
        self.assertEqual(self.ev_calls(tools), [])
        self.assertIn("installed nothing new (the install record did not move)", self.update_events()[-1])

    def test_a_new_folder_of_another_version_stops_before_the_doctor(self):
        ask_id = self.started()
        with mock.patch.object(selfupdate.ev, "version", return_value="0.4.8"):
            code, tools = self.run_with(ask_id)
        self.assertEqual((code, self.ev_calls(tools)), (1, []))
        self.assertIn("does not hold version 0.4.7", self.update_events()[-1])

    def test_a_pull_request_that_is_not_open_or_not_readable_stops_before_the_merge(self):
        merged = json.dumps({"headRefOid": HEAD, "baseRefName": "main", "state": "MERGED"})
        for result, why in (((0, merged, ""), "is MERGED into main, not open"),
                            ((1, "", "no such PR"), "view failed (no such PR)"),
                            ((0, "not json", ""), "not the approved")):
            with self.subTest(why=why):
                ask_id = self.started()
                code, tools = self.run_with(ask_id, results={("gh", "pr", "view"): result})
                self.assertEqual((code, len(tools.calls)), (1, 1))
                self.assertIn(why, self.update_events()[-1])
                self.assertIn("nothing was merged", self.update_events()[-1])

    def test_no_installed_plugin_stops_after_the_merge(self):
        ask_id = self.started()
        config.installed_plugins_file().write_text(json.dumps({"plugins": {}}))
        code, tools = self.run_with(ask_id)
        self.assertEqual((code, len(tools.calls)), (1, 2))
        self.assertIn("cannot find the installed EV (ev@ev-market is not installed at user scope); PR #12 is merged",
                      self.update_events()[-1])

    def test_a_failed_marketplace_update_stops_before_the_plugin_update(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, results={("claude", "plugin", "marketplace"): (1, "", "no network")})
        self.assertEqual((code, len(tools.calls)), (1, 3))
        self.assertIn("`claude plugin marketplace update ev-market` failed (no network)", self.update_events()[-1])

    def test_a_new_start_that_fails_rolls_back(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, results={(NEW, "start"): (1, "", "no port")})
        self.assertEqual(code, 1)
        self.assertEqual(self.ev_calls(tools)[-3:], [(NEW, "start"), (NEW, "stop"), (OLD, "start")])
        self.assertIn("Rolled back from 0.4.7: its ev start failed (no port). EV runs 0.4.6 again",
                      self.update_events()[-1])

    def test_no_heartbeat_since_the_start_rolls_back(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, beat=False)
        self.assertEqual((code, self.ev_calls(tools)[-1]), (1, (OLD, "start")))
        self.assertIn("no heartbeat since the start", self.update_events()[-1])

    def test_a_rollback_whose_old_start_fails_says_so(self):
        ask_id = self.started()
        code, _tools = self.run_with(ask_id, ours=False, results={(OLD, "start"): (1, "", "no port")})
        self.assertEqual(code, 1)
        # The plain `ev` may be 0.4.7 by now, so the event names the old one.
        self.assertEqual(self.update_events()[-2:], [
            "0.4.7 failed: the self-test failed (the runner or the page server is not up). The rollback to 0.4.6 "
            "failed: its ev start failed: no port. PR #12 stays merged.",
            f"EV may be down. By hand, run `stop`, then `start`, with {self.old}/bin/ev."])

    def test_a_long_reason_of_a_failed_rollback_is_cut_and_keeps_the_pr(self):
        ask_id = self.started()
        long = (1, "", "no port " * 50)
        self.assertEqual(self.run_with(ask_id, results={(NEW, "start"): long, (OLD, "start"): long})[0], 1)
        why = self.update_events()[-2]
        self.assertLess(len(why), items.MAX_EVENT_TEXT)
        self.assertEqual(why.count(titles.CUT), 2)
        self.assertTrue(why.endswith(". PR #12 stays merged."), why)

    def test_a_long_reason_of_a_rollback_keeps_the_last_instruction(self):
        ask_id = self.started()
        self.assertEqual(self.run_with(ask_id, results={(NEW, "start"): (1, "", "no port " * 50)})[0], 1)
        last = self.update_events()[-1]
        self.assertLess(len(last), items.MAX_EVENT_TEXT)
        self.assertTrue(last.endswith("reinstall 0.4.6 by hand."), last)

    def test_a_rollback_where_the_new_ev_still_runs_says_so(self):
        # The new EV did not stop, so the old folder's `ev start` found "already running" and exited 0.
        ask_id = self.started()
        code, _tools = self.run_with(ask_id, page=500, old_runs=False)
        self.assertEqual(code, 1)
        why, by_hand = self.update_events()[-2:]
        self.assertIn("The rollback to 0.4.6 failed: the heartbeat is not of 0.4.6.", why)
        self.assertEqual(by_hand, f"EV may be down. By hand, run `stop`, then `start`, with {self.old}/bin/ev.")

    def test_a_failed_self_test_rolls_back_to_the_old_folder(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, ours=False)
        self.assertEqual(code, 1)
        self.assertEqual(self.ev_calls(tools), [(NEW, "doctor"), (OLD, "stop"), (NEW, "start"), (NEW, "stop"),
                                                (OLD, "start")])
        self.assertGreaterEqual(tools.slept, selfupdate.SELF_TEST_SECONDS)
        last = self.update_events()[-1]
        self.assertTrue(last.startswith("Rolled back from 0.4.7: the self-test failed (the runner or the page server "
                                        "is not up)."), last)
        self.assertIn("reinstall 0.4.6 by hand.", last)

    def test_a_page_that_does_not_answer_rolls_back(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, page=500)
        self.assertEqual(code, 1)
        self.assertEqual(self.ev_calls(tools)[-2:], [(NEW, "stop"), (OLD, "start")])
        self.assertIn("the page did not answer 200", self.update_events()[-1])

    def test_the_restart_waits_at_most_15_minutes_for_live_turns(self):
        ask_id = self.started()
        code, tools = self.run_with(ask_id, live=[3])
        self.assertEqual(code, 0)
        self.assertEqual(tools.slept, selfupdate.WAIT_TURNS_SECONDS)
        self.assertIn("3 live turns are cut and resume at their next turn", " ".join(self.update_events()))

    def test_every_event_fits(self):
        ask_id = self.started()
        self.run_with(ask_id, ours=False)
        for text in self.update_events():
            self.assertLessEqual(len(text), items.MAX_EVENT_TEXT)
            self.assertTrue(text.endswith("."), text)
        self.assertEqual(asks.SELF_UPDATE_KEY, "update")


class ToolsTest(SelfUpdateCase):
    def test_a_command_gets_no_agent_token_and_no_pythonpath(self):
        names = ("EV_PROJECT", "EV_TOKEN", "EV_DESK_TOKEN", "PYTHONPATH")
        with mock.patch.dict(os.environ, {name: "x" for name in names}):
            code, out, _err = selfupdate.Tools().run([sys.executable, "-c", "import os; print(*os.environ)"])
        self.assertEqual(code, 0)
        self.assertEqual(set(names) & set(out.split()), set())
        self.assertIn("EV_HOME", out.split())

    def test_a_missing_command_is_127(self):
        code, out, err = selfupdate.Tools().run([str(self.tmp / "no-such-command")])
        self.assertEqual((code, out), (127, ""))
        self.assertIn("FileNotFoundError", err)

    def test_the_heartbeat_gives_its_time_and_version(self):
        self.assertEqual(selfupdate.Tools().heartbeat(), (0.0, ""))
        stamp = rows.now()
        rows.write_json(paths.heartbeat(), {"at": stamp, "version": OLD})
        self.assertEqual(selfupdate.Tools().heartbeat(), (rows.epoch(stamp), OLD))

    def test_a_corrupt_heartbeat_reads_as_none(self):
        for text in ("not json", "[]"):
            with self.subTest(text=text):
                paths.heartbeat().write_text(text)
                self.assertEqual(selfupdate.Tools().heartbeat(), (0.0, ""))

    def test_the_daemons_are_ours_only_when_both_are(self):
        paths.pid_file("run").write_text("4242\n")
        with mock.patch.object(daemons, "is_ours", side_effect=lambda pid: pid == 4242):
            self.assertFalse(selfupdate.Tools().daemons_ours())
            paths.pid_file("serve").write_text("4242\n")
            self.assertTrue(selfupdate.Tools().daemons_ours())
