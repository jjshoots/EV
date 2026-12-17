"""EV updates itself, behind one owner-answered approve ask (design section 27, batch 3; owner 2026-12-17).

approval    the ask of a self-update and "", or {} and why it cannot run (not answered `update` by the owner, older
            than 24 h, not this project's). `begin` and `run` both check it.
gate_ref    the ref of an ask's gate event.
used        True when `ev pi update` already started the update of this ask (its gate event is written).
started     True when the update of this ask already ran (its `start` event is written).
cache_folder  where `claude plugin update` puts a version of EV.
begin       the single-use gate of `ev pi update`: every check, then the gate event.
run         the six steps, in a detached `ev selfupdate --ask <id>`; each step writes a `self_update` event:
            1. `gh pr view`: the PR's head is the approved sha and its base is main;
            2. `gh pr merge <n> --merge --match-head-commit <sha>` (a merge commit keeps the sha in main; no --admin);
            3. `claude plugin marketplace update ev-market`, `claude plugin update ev@ev-market`;
            4. the new folder holds the version and `<new>/bin/ev doctor` passes, but for lines that fail in
               `<old>/bin/ev doctor` too;
            5. wait up to 15 minutes for the live turns to end, `<old>/bin/ev stop`, `<new>/bin/ev start`;
            6. self-test (the run and serve pids are EV's, a heartbeat of the new version after the start, the page
               answers 200); on a failure `<new>/bin/ev stop`, `<old>/bin/ev start`, the same test of the old
               version, and the event "Rolled back", or how the owner starts the old one by hand.
            Not rolled back: the merge on main (a revert needs its own ask) and the CLI's install record, which may
            point at the new version (PI ruling 2: EV says so; the owner reinstalls by hand).
Tools       every outside act (commands, the page check, sleep, clock, live turns, pids, heartbeat); tests pass a
            fake, so no test runs gh, claude or a bin/ev.
"""
import json
import logging
import math
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import ev
from ev import asks, config, daemons, driver, items, paths, rows, titles

log = logging.getLogger("ev.selfupdate")

EVENT = "self_update"
MARKET = "ev-market"
PLUGIN = f"ev@{MARKET}"
MAX_AGE_SECONDS = 86400  # PI ruling 3: an approval expires after 24 hours
WAIT_TURNS_SECONDS = 900  # PI ruling 1: the restart waits up to 15 minutes for the live turns to end
WAIT_STEP_SECONDS = 10
SELF_TEST_SECONDS = 120
SELF_TEST_STEP_SECONDS = 5
COMMAND_SECONDS = 600
MAX_WHY = 120
# The environment a step's command must not carry: an agent's token, and the old folder's PYTHONPATH.
DROPPED_ENV = (*paths.AGENT_ENV, "PYTHONPATH")


def gate_ref(ask_id: str) -> str:
    """The ref of the event `ev pi update` writes: one per ask, so an approval is used once."""
    return f"{EVENT}:{ask_id}"


def cache_folder(version: str) -> Path:
    """The folder `claude plugin update` makes for this version of EV."""
    return paths.claude_dir() / "plugins" / "cache" / MARKET / "ev" / version


def approval(ask_id: str, project: str, now: float) -> tuple[dict, str]:
    """(the ask, "") when ask `ask_id` of `project` carries `self_update` and its first decision is the owner's
    answer `update` less than MAX_AGE_SECONDS old: by: owner (the page), or by: agent resting on a thread reply of
    the owner (`ev pi answer`; never a collaborator's), whose age counts from the time the owner wrote the reply;
    else ({}, why). The caller holds the lock."""
    found, decisions, bad = rows.read_all()
    if bad:
        return {}, "asks: bad lines; cannot tell what was answered"
    ask = next((a for a in found if a.get("id") == ask_id), None)
    if ask is None:
        return {}, f"--ask: no ask {ask_id}"
    if ask.get("project") != project:
        return {}, f"--ask: {ask_id} is not an ask of this project"
    if not isinstance(ask.get(asks.SELF_UPDATE), dict):
        return {}, f"--ask: {ask_id} carries no {asks.SELF_UPDATE}; raise an approve ask with it first"
    first = next((d for d in decisions if d.get("ask_id") == ask_id), None)
    if first is None:
        return {}, f"--ask: {ask_id} is not answered; wait for the owner's answer"
    if first.get("end") != "answer" or first.get("key") != asks.SELF_UPDATE_KEY:
        return {}, (f"--ask: {ask_id} ended {first.get('end')} {first.get('key', '')}".rstrip()
                    + f", not with {asks.SELF_UPDATE_KEY}; EV does not update")
    by = first.get("by")
    if by not in ("owner", "agent"):
        return {}, (f"--ask: {ask_id} was answered by {by}, not by the owner; only the owner's own answer (the page, "
                    "or the owner's reply) approves a self-update")
    answered = _owner_reply_time(project, ask, first) if by == "agent" else rows.epoch(first.get("at"))
    if answered is None:
        return {}, (f"--ask: the answer to {ask_id} does not rest on a thread reply of the owner; only the "
                    "owner's own answer (the page, or the owner's reply) approves a self-update")
    if now - answered >= MAX_AGE_SECONDS:
        return {}, f"--ask: the owner's answer to {ask_id} is older than 24 hours; raise a new ask"
    return ask, ""


def _owner_reply_time(project: str, ask: dict, decision: dict) -> float | None:
    """When the owner wrote the thread reply that an answer `by: agent` (`ev pi answer`) rests on; None unless it is
    the owner's (not a collaborator's), from the decision's surface, written after the ask (PI ruling 1)."""
    reply = items.thread_reply(project, decision.get("reply_ref", ""), decision.get("via", ""))
    if reply is None or reply.get("from") != "owner":
        return None
    when = items.reply_time(reply)
    if when is None or when < rows.epoch(ask.get("at")):
        return None
    return when


def used(ask_id: str) -> bool:
    """True when the update of this ask was started (its gate event exists)."""
    return any(e["kind"] == EVENT and e.get("ref") == gate_ref(ask_id) for e in items.events())


def started(ask_id: str) -> bool:
    """True when the update of this ask already ran (its `start` event exists)."""
    return any(e.get("ref") == f"{gate_ref(ask_id)}:start" for e in items.events())


def begin(ask_id: str, project: str, now: float) -> tuple[str, str]:
    """(the version, "") after the gate event of ask `ask_id` is written, so its approval is used; or ("", why) with
    nothing written: no approval, used before, or the version is installed. The caller holds the lock."""
    ask, why = approval(ask_id, project, now)
    if why:
        return "", why
    if used(ask_id):
        return "", f"--ask: the self-update of {ask_id} was started already; an approval is used once"
    version, pr = ask[asks.SELF_UPDATE]["version"], ask[asks.SELF_UPDATE]["pr"]
    folder = cache_folder(version)
    if folder.exists():
        return "", f"version: {version} is installed already ({folder}); a self-update installs a new version"
    items.add_event("", project, EVENT, f"The owner approved the self-update to {version} (PR #{pr}); EV starts it.",
                    items.RUNNER, gate_ref(ask_id))
    return version, ""


class Tools:
    """The outside acts of a self-update. Tests pass a fake with the same methods."""

    def run(self, argv: list[str], cwd: str | None = None) -> tuple[int, str, str]:
        env = {k: v for k, v in os.environ.items() if k not in DROPPED_ENV}
        try:
            done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=COMMAND_SECONDS,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as error:
            return 127, "", f"{type(error).__name__}: {error}"
        return done.returncode, done.stdout, done.stderr

    def page_status(self, url: str) -> int:
        try:
            with urllib.request.urlopen(url, timeout=10) as answer:  # 127.0.0.1 only
                return answer.status
        except urllib.error.HTTPError as error:
            return error.code
        except (OSError, ValueError):
            return 0

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def clock(self) -> float:
        return time.time()

    def live_turns(self) -> int:
        return len(driver.live_turns())

    def daemons_ours(self) -> bool:
        return daemons.all_ours()

    def heartbeat(self) -> tuple[float, str]:
        """(its time in epoch seconds, the version that wrote it); (0.0, "") when there is none to read."""
        try:
            beat = rows.read_json(paths.heartbeat(), {})
        except ValueError:
            beat = {}
        if not isinstance(beat, dict):
            return 0.0, ""
        return rows.epoch(beat.get("at")), str(beat.get("version", ""))


def _line(text: str) -> str:
    """The first line of a command's output, cut for an event."""
    first = next((line.strip() for line in str(text or "").splitlines() if line.strip()), "no output")
    return first[:MAX_WHY]


def _failures(out: str) -> list[str]:
    """The FAIL lines of an `ev doctor` output (cli.cmd_doctor prints each check as `pass  ` or `FAIL  `)."""
    return [line.strip() for line in str(out or "").splitlines() if line.startswith("FAIL")]


class _Update:
    """One self-update: the ask, its project and the folders; `say` writes the step's event."""

    def __init__(self, ask: dict, tools: Tools) -> None:
        self.ask, self.tools = ask, tools
        self.project = ask["project"]
        self.pr = ask[asks.SELF_UPDATE]["pr"]
        self.head = ask[asks.SELF_UPDATE]["head"]
        self.version = ask[asks.SELF_UPDATE]["version"]
        self.repo = asks.pull_request(ask["link"])[0]
        self.old: Path | None = None
        self.new: Path | None = None

    def say(self, step: str, text: str) -> None:
        items.add_event("", self.project, EVENT, text, items.RUNNER, f"{gate_ref(self.ask['id'])}:{step}")
        log.info("self-update %s %s: %s", self.ask["id"], step, text)

    def stop(self, step: str, text: str) -> int:
        self.say(step, f"Self-update to {self.version} stopped: {text}")
        return 1

    def ev(self, folder: Path, *argv: str) -> tuple[int, str, str]:
        return self.tools.run([str(folder / "bin" / "ev"), *argv])

    def check_pr(self) -> int:
        code, out, err = self.tools.run(["gh", "pr", "view", str(self.pr), "--repo", self.repo, "--json",
                                         "headRefOid,baseRefName,state"])
        if code != 0:
            return self.stop("pr", f"gh pr view failed ({_line(err or out)}); nothing was merged.")
        try:
            view = json.loads(out)
        except ValueError:
            view = {}
        head, base, state = view.get("headRefOid"), view.get("baseRefName"), view.get("state")
        if head != self.head:
            return self.stop("pr", f"PR #{self.pr} head is {str(head)[:12]}, not the approved {self.head[:12]}; "
                                   "nothing was merged.")
        if base != "main" or state != "OPEN":
            return self.stop("pr", f"PR #{self.pr} is {state} into {base}, not open into main; nothing was merged.")
        self.say("pr", f"Self-update: PR #{self.pr} head is the approved {self.head[:12]}, into main.")
        return 0

    def merge(self) -> int:
        code, out, err = self.tools.run(["gh", "pr", "merge", str(self.pr), "--repo", self.repo, "--merge",
                                         "--match-head-commit", self.head])
        if code != 0:
            return self.stop("merge", f"the merge of PR #{self.pr} failed ({_line(err or out)}); nothing changed.")
        self.say("merge", f"Self-update: PR #{self.pr} is merged into main (a merge commit).")
        return 0

    def install(self) -> int:
        self.old, why = config.resolve_plugin(PLUGIN)
        if self.old is None:
            return self.stop("install", f"cannot find the installed EV ({titles.cut(_line(why), 80)}); "
                                        f"PR #{self.pr} is merged; EV runs as before.")
        for argv in (["claude", "plugin", "marketplace", "update", MARKET], ["claude", "plugin", "update", PLUGIN]):
            code, out, err = self.tools.run(argv)
            if code != 0:
                return self.stop("install", f"`{' '.join(argv)}` failed ({_line(err or out)}); PR #{self.pr} is "
                                            "merged; EV runs as before.")
        self.new, why = config.resolve_plugin(PLUGIN)
        if self.new is None or self.new == self.old:
            why = why or "the install record did not move"
            return self.stop("install", f"the update installed nothing new ({titles.cut(_line(why), 80)}); "
                                        f"PR #{self.pr} is merged; EV runs as before.")
        self.say("install", f"Self-update: the plugin is updated to {self.version}.")
        return 0

    def check_new(self) -> int:
        record = f" The install record may point at {self.version}: reinstall {self.old.name} by hand."
        if ev.version(self.new) != self.version:
            return self.stop("check", f"{self.new} does not hold version {self.version}; EV runs as before." + record)
        code, out, err = self.ev(self.new, "doctor")
        if code == 0:
            self.say("check", f"Self-update: {self.version} is installed and its doctor passes.")
            return 0
        failures = _failures(out)
        if not failures:
            return self.stop("check", f"its doctor failed ({_line(err or out)}); EV runs as before." + record)
        # PI ruling 2: only a doctor line that fails in the new install and not in the old one stops the update.
        _old_code, old_out, _old_err = self.ev(self.old, "doctor")
        shared = set(_failures(old_out))
        new = [line for line in failures if line not in shared]
        if new:
            return self.stop("check", f"its doctor failed ({_line(new[0])}); EV runs as before." + record)
        self.say("check", f"Self-update: {self.version} is installed and its doctor passes (its failures fail in the "
                          "old one too).")
        return 0

    def restart(self) -> int:
        waiting_since = self.tools.clock()
        while self.tools.live_turns() and self.tools.clock() - waiting_since < WAIT_TURNS_SECONDS:
            self.tools.sleep(WAIT_STEP_SECONDS)
        left = self.tools.live_turns()
        self.say("restart", f"Self-update: EV restarts on {self.version}"
                            + (f"; {left} live turns are cut and resume at their next turn." if left else "."))
        self.ev(self.old, "stop")
        since = self.tools.clock()
        code, out, err = self.ev(self.new, "start")
        if code != 0:
            return self.rollback(f"its ev start failed ({titles.cut(_line(err or out), 60)})")
        why = self.self_test(self.version, since)
        if why:
            return self.rollback(f"the self-test failed ({why})")
        return 0

    def self_test(self, version: str, since: float) -> str:
        """"" when EV `version` runs after its start at `since`: the run and serve pids are EV's, a heartbeat of that
        version came after the start, the page answers 200. Else the last thing that failed, after
        SELF_TEST_SECONDS."""
        url = config.page_address(config.load())
        deadline = self.tools.clock() + SELF_TEST_SECONDS
        while True:
            beat_at, beat_version = self.tools.heartbeat()
            if not self.tools.daemons_ours():
                why = "the runner or the page server is not up"
            elif beat_at < math.floor(since):  # a heartbeat's time is in whole seconds
                why = "no heartbeat since the start"
            elif beat_version != version:
                why = f"the heartbeat is not of {version}"
            elif self.tools.page_status(url) != 200:
                why = "the page did not answer 200"
            else:
                return ""
            if self.tools.clock() >= deadline:
                return why
            self.tools.sleep(SELF_TEST_STEP_SECONDS)

    def rollback(self, why: str) -> int:
        """Stop the new EV and start the old one; the event says whether the old one runs. A new EV that did not stop
        keeps its pids, so `ev start` alone proves nothing: the self-test asks for the old version's heartbeat."""
        self.ev(self.new, "stop")
        since = self.tools.clock()
        old = ev.version(self.old)
        code, out, err = self.ev(self.old, "start")
        failed = f"its ev start failed: {_line(err or out)}" if code != 0 else self.self_test(old, since)
        if failed:
            log.error("self-update %s: the rollback to %s failed: %s", self.ask["id"], old, failed)
            self.say("failed", f"{self.version} failed: {titles.cut(why, 70)}. The rollback to {old} failed: "
                               f"{titles.cut(failed, 50)}. PR #{self.pr} stays merged.")
            # The plain `ev` may now be the new version, and it may still run: name the old one, and stop first.
            self.say("rollback", f"EV may be down. By hand, run `stop`, then `start`, with {self.old}/bin/ev.")
            return 1
        self.say("rollback", f"Rolled back from {self.version}: {titles.cut(why, 64)}. EV runs {old} again. "
                             f"PR #{self.pr} stays merged. The install record may say {self.version}: "
                             f"reinstall {old} by hand.")
        return 1


def _refusal(ask_id: str, now: float) -> tuple[dict, str]:
    """(the ask, "") when its update may run now, or ({}, why): its approval still holds, `ev pi update` wrote the
    gate event, and it did not run before. The caller holds the lock."""
    found = next((a for a in rows.read_all()[0] if a.get("id") == ask_id), {})
    ask, why = approval(ask_id, found.get("project", ""), now)
    if why:
        return {}, why
    if not used(ask_id):
        return {}, f"ev pi update did not start the update of {ask_id}"
    if started(ask_id):
        return {}, f"the update of {ask_id} already ran; an approval is used once"
    return ask, ""


def run(ask_id: str, tools: Tools | None = None) -> int:
    """The self-update of ask `ask_id`, once: 0 when the new version runs, 1 on a refusal or a stop. It runs only
    after `ev pi update` wrote the gate event, and only once (its `start` event)."""
    tools = tools or Tools()
    with rows.locked():
        ask, why = _refusal(ask_id, tools.clock())
        if why:
            log.error("self-update refused: %s", why)
            return 1
        update = _Update(ask, tools)
        update.say("start", f"Self-update to {update.version} (PR #{update.pr}) starts: EV checks the pull request.")
    for step in (update.check_pr, update.merge, update.install, update.check_new, update.restart):
        if step():
            return 1
    update.say("done", f"EV is updated to {update.version} and running (PR #{update.pr}).")
    return 0
