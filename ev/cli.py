"""The `ev` commands. Each prints short plain lines and returns 0, or 1 on a refusal or a failed check.

A refusal prints `Refused, nothing was written: <why>` to stderr. No command prints a token or a session id.
Every write goes through the row writers; this module builds no state path of its own.

Owner commands: init, run, serve, start, stop, status, doctor, item add, ask add|withdraw|check,
spend add|check, finding add, restart (restart and ask withdraw refuse an EV agent: EV_TOKEN or EV_DESK_TOKEN set), ledger (the answered asks: pick vs answer, the owner's reason, the checkpoint
review; read only), mcp (the MCP server over stdio; see ev/mcp.py). PI commands:
pi ask|question|finding|note|spend|compact|title|upload|update, and pi begin|answer (record the owner's thread reply as the
agent read it; the only two a talk-mode agent may run), all checked against EV_PROJECT and EV_TOKEN; and pi guard
(the PreToolUse hook of a PI, a front desk (--desk), a checkpoint review (--checkpoint) or a Slack session;
it needs no token). selfupdate (the detached self-update that `ev pi update` starts; see ev/selfupdate.py).
"""
import argparse
import hmac
import json
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import ev

from ev import asks, care, channels, config, desk, driver, guard, items, pause, paths, rows, selfupdate, server, spend
from ev import titles
from ev.channels import slack as slack_channel
from ev.channels import slack_api
from ev.items import CLOSE_KEY

PREFIX = "Refused, nothing was written: "
PROBE_PROMPT = "Reply with the one word: ok"
SLACK_NOT_SET = "Slack is not set up: ingest and replies are off; run ev init"
DAEMONS = ("run", "serve")
MIN_PYTHON = (3, 11)
_OURS = re.compile(r"(^|\s)-m ev(\s|$)")
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
STOP_MARGIN_SECONDS = 15
# The answer keys that close a project (design 3.1, C2): only the owner's answer, or the owner's word, closes.
STOP_KEY = "stop"
OWNER_CLOSES = ("--key: only the owner closes: they answer on the page, or type `close` or `stop` alone on the first "
                "line of a thread message where EV reads the owner's words. Tell them so.")


class Refused(Exception):
    """A refusal: the command wrote nothing."""


def refuse(why) -> int:
    """Print one refusal line to stderr and return 1."""
    why = str(why).strip()
    if why.startswith(PREFIX):
        why = why[len(PREFIX):]
    print(PREFIX + why, file=sys.stderr)
    return 1


def _why(body) -> str:
    """The error text of a writer's refusal body."""
    if isinstance(body, dict):
        return str(body.get("error") or "; ".join(body.get("problems") or []) or "refused")
    return str(body)


def _load() -> dict:
    """The config, or Refused when config.json cannot be read."""
    try:
        return config.load()
    except (ValueError, OSError) as error:
        raise Refused(f"config: {error}") from error


def _read_json_file(path: str) -> dict:
    """One JSON object from a file the user names."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as error:
        raise Refused(f"file: cannot read {path} ({error.strerror})") from error
    except ValueError as error:
        raise Refused(f"file: {path} is not JSON") from error
    if not isinstance(data, dict):
        raise Refused(f"file: {path} does not hold one JSON object")
    return data


def page_address(cfg: dict) -> str:
    return f"http://127.0.0.1:{cfg.get('port', config.DEFAULTS['port'])}/"


# Slack connector

def _slack_reads() -> tuple[str, str]:
    """The read tool suffixes the Slack channel uses."""
    return slack_channel.READ_CHANNEL, slack_channel.READ_THREAD


def slack_from_init(init: dict) -> dict | None:
    """The Slack connector of a CLI init event: {server_key, read_tools, send_tool}; None when no connected
    Slack server is in it. Prefers a server whose name starts with "claude.ai" when several match."""
    if not isinstance(init, dict):
        return None
    servers = [s for s in init.get("mcp_servers") or [] if isinstance(s, dict) and isinstance(s.get("name"), str)]
    found = [s for s in servers if "slack" in s["name"].lower() and s.get("status") == "connected"]
    if not found:
        return None
    chosen = next((s for s in found if s["name"].startswith("claude.ai")), found[0])
    key = re.sub(r"[^A-Za-z0-9_-]", "_", chosen["name"])
    tools = [t for t in init.get("tools") or [] if isinstance(t, str) and t.startswith(f"mcp__{key}__")]
    return {"server_key": key,
            "read_tools": [t for t in tools if t.endswith(_slack_reads())],
            "send_tool": next((t for t in tools if t.endswith(slack_channel.SEND)), "")}


def slack_missing(slack) -> list[str]:
    """The parts of the stored Slack connector that are not set."""
    slack = slack if isinstance(slack, dict) else {}
    missing = [] if slack.get("server_key") else ["server_key"]
    reads = slack.get("read_tools") or []
    missing += [f"read tool {name}" for name in _slack_reads() if not any(str(t).endswith(name) for t in reads)]
    return missing + ([] if slack.get("send_tool") else ["send_tool"])


def _probe_slack(cfg: dict) -> None:
    """One tool-less call to learn the Slack connector; stores it in config. Never fatal."""
    opts = driver.probe_opts(cfg)
    turn = driver.ClaudeCliDriver(cfg).one_shot(PROBE_PROMPT, "init:slack", opts)
    found = slack_from_init(turn.init)
    if found is None:
        why = "no connected Slack server in the CLI's init event"
        if not turn.init:
            why = "the probe call gave no init event" + (f" ({turn.error[:120]})" if turn.error else "")
        print(f"Slack connector: not found: {why}. The gate is kept. Run ev doctor.")
        return
    cfg["slack"] = found
    if config.save(cfg):
        print("Slack connector: found but the config could not be saved. Run ev doctor.")
        return
    missing = slack_missing(found)
    print(f"Slack connector: {found['server_key']}" + (f"; missing: {', '.join(missing)}. Run ev doctor."
                                                       if missing else ""))


# init

def cmd_init(args) -> int:
    if args.show:
        print(json.dumps(_load(), indent=2))
        return 0
    paths.ensure()
    cfg = _load()
    repos = list(cfg.get("repos") or [])
    known = {str(Path(r).resolve()) for r in repos if isinstance(r, str) and r}
    for given in args.repo or []:
        path = str(Path(given).expanduser().resolve())
        if path not in known:
            repos.append(path)
            known.add(path)
    cfg["repos"] = repos
    slack_flags = args.slack_mention is not None or args.slack_owner_id is not None or args.slack_post
    if args.slack_channel is not None:
        channel = args.slack_channel.strip()
        gate = config.find_gate(cfg, "slack", channel)
        if gate is None:
            gate = {"kind": "slack", "channel": channel, "mention": "", "owner_user_id": "", "post": False}
            cfg["gates"] = list(cfg.get("gates") or []) + [gate]
        if args.slack_mention is not None:
            gate["mention"] = args.slack_mention
        if args.slack_owner_id is not None:
            gate["owner_user_id"] = args.slack_owner_id.strip()
        if args.slack_post:
            gate["post"] = True
    elif slack_flags:
        raise Refused("--slack-channel: name the channel of the gate these Slack flags are for")
    if args.decision_skill is not None:
        skill = Path(args.decision_skill).expanduser().resolve()
        if not skill.exists():
            raise Refused(f"--decision-skill: {skill} does not exist")
        cfg["decision_skill"] = str(skill)
    for entry in args.pi_plugin or []:
        entry = entry.strip()
        is_path = entry.startswith(("/", "~", ".")) or "@" not in entry
        value = str(Path(entry).expanduser().resolve()) if is_path else entry
        if value not in cfg.setdefault("pi_plugins", []):
            cfg["pi_plugins"] = list(cfg["pi_plugins"]) + [value]
    for key in config.SKILL_FIELDS:
        if getattr(args, key, None) is not None:
            cfg[key] = getattr(args, key).strip()
    if args.budget is not None:
        cfg["budget_default_usd"] = args.budget
    if args.model is not None:
        cfg["model"] = args.model
    problems = config.save(cfg)
    if problems:
        raise Refused("; ".join(problems))
    gates = [g for g in cfg.get("gates", []) if isinstance(g, dict)]
    print("Config saved.")
    print("Repos: " + (", ".join(cfg["repos"]) or "none"))
    print("Gates: " + (", ".join(f"{g.get('kind')}:{g.get('channel')} (post {'on' if g.get('post') else 'off'})"
                                 for g in gates) or "manual only"))
    if any(g.get("kind") == "slack" for g in gates):
        if args.no_slack_probe:
            print("Slack connector: not probed (--no-slack-probe).")
        else:
            _probe_slack(cfg)
    return 0


# run, serve, start, stop

def _log_setup() -> None:
    """Log lines of the detached processes carry time, level and logger name."""
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)


def cmd_run(args) -> int:
    _log_setup()
    cfg = _load()
    problems = config.validate(cfg)
    if problems:
        for problem in problems:
            refuse(f"config: {problem}")
        return 1
    from ev import runner
    return runner.run(cfg)


def cmd_serve(args) -> int:
    _log_setup()
    cfg = _load()
    server.serve(args.port or cfg["port"])
    return 0


def command_of(pid: int) -> str:
    """The command line of a process, or "" when it is gone or cannot be read."""
    try:
        done = subprocess.run(["ps", "-p", str(int(pid)), "-o", "command="], capture_output=True, text=True,
                              timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def is_ours(pid: int) -> bool:
    """True when pid is a live process whose command line runs `-m ev`."""
    if not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return bool(_OURS.search(command_of(pid)))


def recorded_pid(name: str) -> int:
    """The pid in a pid file, or 0."""
    try:
        text = paths.pid_file(name).read_text(encoding="utf-8").strip()
    except OSError:
        return 0
    return int(text) if text.isdigit() else 0


def launch(name: str) -> tuple[list[str], dict]:
    """The argv and env that `ev start` uses for `ev run` or `ev serve`."""
    env = {**os.environ, "PYTHONPATH": str(ev.root()), "EV_HOME": str(paths.home())}
    return [sys.executable, "-m", "ev", name], env


def _spawn(name: str) -> int:
    """Start one detached process; its output goes to its log file. Returns its pid."""
    argv, env = launch(name)
    with open(paths.private(paths.log_file(name)), "ab") as log:
        proc = subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=log, env=env, cwd=str(paths.home()))
    return proc.pid


def cmd_start(args) -> int:
    cfg = _load()
    paths.ensure()
    for name in DAEMONS:
        running = recorded_pid(name)
        if running and is_ours(running):
            print(f"{name}: already running (pid {running})")
            continue
        pid = _spawn(name)
        paths.pid_file(name).write_text(f"{pid}\n", encoding="utf-8")
        print(f"{name}: started (pid {pid}), log {paths.log_file(name)}")
    print(f"Page: {page_address(cfg)}")
    return 0


def _stop_runner(pid: int) -> None:
    """SIGTERM to the runner, which closes every live session (stdin closed, so background subagents may finish)
    and waits up to live.CLOSE_WAIT_SECONDS; after that and a margin, its group is killed."""
    from ev import live
    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    print(f"run: closing the agents' sessions (up to {live.CLOSE_WAIT_SECONDS}s)")
    deadline = time.monotonic() + live.CLOSE_WAIT_SECONDS + STOP_MARGIN_SECONDS
    while time.monotonic() < deadline and is_ours(pid):
        time.sleep(0.2)
    if is_ours(pid):
        driver.kill_group(pid)


def cmd_stop(args) -> int:
    from ev import live
    for name in DAEMONS:
        pid = recorded_pid(name)
        if pid > 1 and is_ours(pid):
            if name == "run":
                _stop_runner(pid)
            else:
                driver.kill_group(pid)
            print(f"{name}: stopped (pid {pid})")
        else:
            print(f"{name}: not running")
        try:
            paths.pid_file(name).unlink(missing_ok=True)
        except OSError:
            pass
    ended = 0
    for turn in driver.live_turns():
        pid = turn.get("pid") or 0
        if driver.is_turn_process(pid):
            driver.kill_group(pid)
        driver.end_turn(turn["turn_id"], ok=False, error="stopped by ev stop")
        ended += 1
    for record in live.leftover():
        pid = record.get("pid")
        if isinstance(pid, int) and pid > 1 and driver.is_turn_process(pid):
            driver.kill_group(pid)
        record["path"].unlink(missing_ok=True)
    print(f"Live turns ended: {ended}")
    return 0


# status, doctor

def cmd_status(args) -> int:
    try:
        cfg = config.load()
    except (ValueError, OSError) as error:
        print(f"config: cannot be read ({error})")
        cfg = dict(config.DEFAULTS)
    beat = server.runner_state(cfg)
    if beat["off"]:
        print("runner: off")
    else:
        print(f"runner: on, heartbeat {beat['age_seconds']:g}s ago")
    held = pause.current()
    if held:
        print(f"paused: {pause.line(held)}")
    serve_pid = recorded_pid("serve")
    print(f"server: on (pid {serve_pid})" if serve_pid and is_ours(serve_pid) else "server: off")
    found, decisions, bad = rows.read_all()
    if bad:
        print("asks: cannot tell (bad lines; run ev doctor)")
        live = []
    else:
        live = rows.live_asks(found, decisions)
        levels = Counter(a.get("level") for a in live)
        print(f"asks: {len(live)} live ({levels.get('planned', 0)} planned, {levels.get('interrupt', 0)} interrupt)")
    states = Counter(p.get("state", "") for p in items.projects().values())
    print("projects: " + (", ".join(f"{n} {s}" for s, n in sorted(states.items())) or "none"))
    for row in items.projects().values():
        if items.collaborators(row) and row.get("state") not in items.CLOSED:
            print(f"collaborators of {row['id']}: " + ", ".join(
                f"{items.known_name(c) or c} ({c})" for c in items.collaborators(row)))
    print(f"live turns: {len(driver.live_turns())}")
    spend_rows, bad_spend = rows.read_rows(paths.spend(), spend.SPEND_NEED)
    if bad_spend:
        print("spend: cannot tell (bad lines; run ev doctor)")
    else:
        total = spend.totals(spend_rows, live)["total"]
        print(f"spend: budget ${total['budget']:g}, current ${total['current']:g}, "
              f"projected {'at least ' if total['at_least'] else ''}${total['projected']:g}")
    if any(isinstance(g, dict) and g.get("kind") == "slack" for g in cfg.get("gates") or []):
        print(f"slack reads: {slack_reads(cfg)}")
    print(f"Page: {page_address(cfg)}")
    return 0


def slack_reads(cfg: dict) -> str:
    """How often the runner reads a Slack gate, in one line."""
    if slack_api.configured(cfg):
        return (f"through the bot token (no model call), new messages and changed threads every "
                f"{cfg.get('slack_api_poll_seconds', 10):g}s")
    def every(key: str) -> str:
        value = cfg.get(key)
        return f"every {value:g}s" if isinstance(value, (int, float)) and value > 0 else "every tick"
    return (f"new messages {every('slack_ingest_seconds')}; thread replies {every('slack_replies_seconds')} "
            f"({every('slack_replies_waiting_seconds')} for {config.ASKED_LATELY_SECONDS // 60} minutes after an "
            f"ask is posted)")


def claude_version() -> str | None:
    """The version that `claude --version` prints, or None when it cannot be run. No model call."""
    if shutil.which("claude") is None:
        return None
    try:
        done = subprocess.run(["claude", "--version"], capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    hit = re.search(r"\d+(?:\.\d+)+", done.stdout or "")
    return hit.group(0) if done.returncode == 0 and hit else None


def _version_tuple(text: str) -> tuple:
    return tuple(int(part) for part in text.split("."))


def doctor_lines() -> list[tuple[bool, str]]:
    """Each check as (passed, text). Makes no model call."""
    out: list[tuple[bool, str]] = []

    def check(ok: bool, what: str, why: str = "") -> None:
        out.append((ok, what if ok or not why else f"{what}: {why}"))

    version = ".".join(str(n) for n in sys.version_info[:3])
    check(sys.version_info[:2] >= MIN_PYTHON, f"python {version}", "EV needs 3.11 or newer")
    found = claude_version()
    tested = driver.TESTED_CLI
    if found is None:
        check(False, "claude CLI", "not found on PATH, or `claude --version` failed")
    elif _version_tuple(found) < _version_tuple(tested):
        check(False, f"claude CLI {found}", f"older than the tested {tested}; update it")
    elif found != tested:
        check(True, f"claude CLI {found} (newer than the tested {tested}; the stream format may differ)")
    else:
        check(True, f"claude CLI {found}")
    home = paths.home()
    if not home.is_dir():
        check(False, "state dir", f"{home} does not exist; run ev init")
    else:
        mode = stat.S_IMODE(home.stat().st_mode)
        check(mode == 0o700, f"state dir {home}", f"mode is {mode:o}, not 700")
    try:
        cfg = config.load()
        problems = config.validate(cfg)
    except (ValueError, OSError) as error:
        cfg, problems = None, None
        check(False, "config", str(error))
    if cfg is not None:
        repo_problems = [p for p in problems if p.startswith("repos[")]
        other = [p for p in problems if not p.startswith("repos[")]
        for problem in other:
            check(False, "config", problem)
        if not other:
            check(True, "config")
        repos = cfg.get("repos") if isinstance(cfg.get("repos"), list) else []
        if not repos:
            check(False, "repos", "none; run ev init --repo PATH")
        for index, repo in enumerate(repos):
            mine = [p for p in repo_problems if p.startswith(f"repos[{index}]")]
            check(not mine, f"repo {repo}", "; ".join(mine))
        slack_gates = [g for g in (cfg.get("gates") if isinstance(cfg.get("gates"), list) else [])
                       if isinstance(g, dict) and g.get("kind") == "slack"]
        if slack_gates:
            out.extend(slack_api.doctor_lines(cfg))
        for gate in slack_gates if not slack_api.configured(cfg) else []:
            what = f"slack gate {gate.get('channel', '')}"
            missing = slack_missing(cfg.get("slack"))
            check(not missing, what, f"{SLACK_NOT_SET} (missing: {', '.join(missing)}); "
                                     "manual ev item add still works")
        for entry in cfg.get("pi_plugins") if isinstance(cfg.get("pi_plugins"), list) else []:
            folder, why = config.resolve_plugin(entry)
            check(folder is not None, f"pi plugin {entry}" + (f" ({folder})" if folder else ""),
                  f"{why}; install it (claude plugin install) or fix pi_plugins with ev init --pi-plugin")
    bin_ev = ev.root() / "bin" / "ev"
    check(bin_ev.is_file() and os.access(bin_ev, os.X_OK), "bin/ev is executable", "missing or not executable")
    pi_prompt = ev.root() / "ev" / "prompts" / "pi.md"
    check(pi_prompt.is_file(), "ev/prompts/pi.md", "missing")
    for name, problems in (("asks", asks.check()), ("spend", spend.check()),
                           ("items", [f"bad line: {b['file']} line {b['line']} ({b['why']})"
                                      for b in items.bad_lines()]),
                           ("runner", [f"bad line: {b['file']} line {b['line']} ({b['why']})"
                                       for b in server.run_bad_lines()])):
        for problem in problems:
            check(False, name, problem)
        if not problems:
            check(True, f"{name} files")
    beat = server.runner_state(cfg if cfg is not None else dict(config.DEFAULTS))
    if beat["off"]:
        check(True, "runner: off (start it with ev start)")
    else:
        check(True, f"runner: on, heartbeat {beat['age_seconds']:g}s ago")
    return out


def cmd_doctor(args) -> int:
    lines = doctor_lines()
    for ok, text in lines:
        print(("pass  " if ok else "FAIL  ") + text)
    doctor_failed = any(not ok for ok, _ in lines)
    return 1 if doctor_failed else 0


def cmd_mcp(args) -> int:
    from ev import mcp
    return mcp.serve()


def cmd_ledger(args) -> int:
    """The rulings: one line per answered ask (or the rows as JSON), then the totals. Read only. A bad line of a
    file it read goes to stderr and the exit code is 1."""
    from ev import ledger
    found, bad = ledger.build(args.project or "")
    print(json.dumps(found, ensure_ascii=False, indent=2) if args.json else ledger.table(found))
    for line in bad:
        print(f"bad line: {line['file']} line {line['line']}: {line['why']}", file=sys.stderr)
    return 1 if bad else 0


# owner row commands

def cmd_item_add(args) -> int:
    if args.repo is not None:
        repo, why = items.resolve_repo(_load(), args.repo)
        if repo is None:
            raise Refused(why)
    item = {"gate": items.MANUAL, "ref": "", "author_id": "", "author": args.author, "text": args.text,
            "link": args.link}
    status, body = items.add_item_with_intake(item, budget_usd=args.budget)
    if status != 200:
        extra = f" (intake ask {body['ask_id']})" if isinstance(body, dict) and body.get("ask_id") else ""
        raise Refused(_why(body) + extra)
    print(f"Intake ask: {body['id']}")
    if args.repo is not None:
        print(f"Repo hint: {repo} (choose it when you accept)")
    return 0


def cmd_ask_add(args) -> int:
    status, body = items.raise_ask(_read_json_file(args.file), "cli", args.replaces or "")
    if status != 200:
        raise Refused(_why(body))
    print(f"Ask: {body['id']}")
    return 0


def _owner_only(command: str) -> None:
    """Refused when an EV agent runs an owner command (design 3.2, R5): its env holds EV_TOKEN or EV_DESK_TOKEN."""
    if os.environ.get("EV_TOKEN") or os.environ.get("EV_DESK_TOKEN"):
        raise Refused(f"{command}: only the owner runs this command; you are an EV agent (EV_TOKEN or EV_DESK_TOKEN "
                      "is set)")


def cmd_restart(args) -> int:
    """The owner restarts a done or stopped project (design 3.2, R4); the text is what is next."""
    _owner_only("ev restart")
    status, body = items.restart(args.project, args.text or "", "cli")
    if status != 200:
        raise Refused(_why(body))
    print(f"Restarted: {body['id']} is {body.get('state')}. The agent gets the text at its next turn.")
    return 0


def cmd_ask_withdraw(args) -> int:
    _owner_only("ev ask withdraw")
    status, body = rows.end_ask(args.id, "withdrawn", reason=args.reason, by="owner", via="cli")
    if status != 200:
        raise Refused(_why(body))
    print(f"Withdrawn: {args.id}")
    return 0


def cmd_ask_check(args) -> int:
    ask_problems = asks.check()
    for problem in ask_problems:
        print(problem)
    if ask_problems:
        return 1
    print("asks: no problems")
    return 0


def cmd_spend_add(args) -> int:
    status, body = spend.add({"project": args.project, "type": args.type, "usd": args.usd,
                              "source": args.source, "by": args.by})
    if status != 200:
        raise Refused(_why(body))
    print(f"Spend row: {body['project']} {body['type']} ${body['usd']:g}")
    return 0


def cmd_spend_check(args) -> int:
    spend_problems = spend.check()
    for problem in spend_problems:
        print(problem)
    if spend_problems:
        return 1
    print("spend: no problems")
    return 0


def cmd_finding_add(args) -> int:
    status, body = items.add_finding(args.project, args.text, args.sure, args.source, "owner")
    if status != 200:
        raise Refused(_why(body))
    print(f"Finding added to {body['project']}")
    return 0


# PI commands

def _pi_row(talk: bool = False) -> dict:
    """The project row of the calling agent: EV_PROJECT, checked against EV_TOKEN. Else Refused. A project in
    talk mode may only run the commands that pass `talk=True` (begin, answer)."""
    project = os.environ.get("EV_PROJECT", "")
    token = os.environ.get("EV_TOKEN", "")
    pi_row = items.project_by_token(project, token) if project and token else None
    if pi_row is None:
        raise Refused("EV_PROJECT, EV_TOKEN: missing or not the token of this project; only a PI that EV runs "
                      "may use ev pi")
    if pi_row.get("state") == items.TALK and not talk:
        raise Refused("talk mode: nothing has started; only ev pi begin, answer, collaborator and skip work before "
                      "the start")
    return pi_row


def pi_project() -> str:
    """The project of the calling PI: EV_PROJECT, checked against EV_TOKEN. Else Refused."""
    return _pi_row()["id"]


def cmd_pi_ask(args) -> int:
    project = pi_project()
    ask = _read_json_file(args.file)
    if ask.get("kind") == asks.INTAKE:
        raise Refused("kind: a PI cannot raise an intake ask")
    if ask.get("pick_by") not in (None, "", "pi", "none"):
        raise Refused("pick_by: a PI's pick is labelled pi, or none when there is no pick")
    ask["project"] = project
    ask["by"] = "pi"
    ask["pick_by"] = "pi" if ask.get("pick") else "none"
    if args.replaces:
        found, decisions, bad = rows.read_all()
        if bad:
            raise Refused("asks: bad lines; cannot tell what is live")
        own = [a["id"] for a in rows.live_asks(found, decisions) if a.get("project") == project]
        if args.replaces not in own:
            raise Refused(f"--replaces: {args.replaces} is not a live ask of this project")
    status, body = items.raise_ask(ask, items.AGENT, args.replaces or "")
    if status != 200:
        raise Refused(_why(body))
    print(f"Ask: {body['id']}")
    return 0


def cmd_pi_question(args) -> int:
    """One free-text follow-up question to the requester. The reply comes at a later turn."""
    project = pi_project()
    ask = asks.question_ask(project, args.ask, args.why, "pi")
    if args.scope:
        ask["scope"] = True
    status, body = items.raise_ask(ask, items.AGENT)
    if status != 200:
        raise Refused(_why(body))
    print(f"Question: {body['id']}. End the turn with status waiting; the reply comes at a later turn.")
    return 0


def cmd_pi_finding(args) -> int:
    """One finding. Its text keeps its line breaks; the cap is items.finding_cap (more room for a table)."""
    project = pi_project()
    text = str(args.text or "").strip()
    cap = items.finding_cap(text)
    if len(text) > cap:
        raise Refused(f"--text: a finding has at most {cap} characters ({items.MAX_FINDING_TABLE} when it holds a "
                      f"Markdown table); this one has {len(text)}")
    status, body = items.add_finding(project, text, args.sure, args.source, "pi")
    if status != 200:
        raise Refused(_why(body))
    print("Finding added.")
    return 0


def cmd_pi_note(args) -> int:
    project = pi_project()
    items.add_chat(project, "pi", "Note: " + str(args.text or "").strip())
    print("Note added.")
    return 0


def cmd_pi_spend(args) -> int:
    project = pi_project()
    if args.by is not None:
        raise Refused("--by: a PI's spend row is always by pi")
    if args.type == "grant":
        raise Refused("type: a PI cannot grant budget; only the owner can")
    status, body = spend.add({"project": project, "type": args.type, "usd": args.usd, "source": args.source,
                              "by": "pi"})
    if status != 200:
        raise Refused(_why(body))
    print(f"Spend row: {body['type']} ${body['usd']:g}")
    return 0


def _title(text) -> str:
    """A project title: one line, stripped, 1 to titles.MAX characters, no control character. Else Refused."""
    if not isinstance(text, str) or "\n" in text or "\r" in text:
        raise Refused("--title: must be one line")
    title = text.strip()
    if not 1 <= len(title) <= titles.MAX:
        raise Refused(f"--title: must be 1 to {titles.MAX} characters (it has {len(title)})")
    if any(ord(c) < 32 or ord(c) == 127 for c in title):
        raise Refused("--title: no control characters")
    return title


# The asks a collaborator's reply may answer (design section 21): the PI's direction asks and its follow-up
# questions. Every other kind (intake, budget, stopped, close, approve, demo, care) stays the owner's.
COLLABORATOR_KINDS = ("direction", asks.QUESTION)


def _owner_reply(row: dict, ref: str, ask: dict, collaborator_ok: bool = False) -> dict:
    """The owner's thread reply `ref` of this project, as EV stored it. Else Refused. The reply must be one EV
    read in this request's thread from the gate's owner (only those become owner chat rows with a ref), and,
    for an ask other than the intake ask, written after the ask was raised (`sent_at`, the channel's time of
    the reply, else the time EV stored it). With `collaborator_ok`, a reply of a current collaborator of the
    project counts too (section 21); otherwise a collaborator's reply is refused with who can do it."""
    ref = str(ref or "").strip()
    found = [m for m in items.chat(row["id"]) if ref and m.get("from") in items.STEER_FROM and m.get("ref") == ref
             and m.get("via") == row.get("gate")]
    if not ref or not found or not row.get("gate"):
        raise Refused(f"--reply: {ref!r} is not a reply of the owner in this request's thread that EV has read")
    reply = found[-1]
    if reply.get("from") == "collaborator":
        if reply.get("author_id") not in items.collaborators(row):
            raise Refused(f"--reply: {ref} is from {items.person_name(reply.get('author'))}, who is no longer a "
                          "collaborator of this project")
        if not collaborator_ok:
            what = ask.get("kind") if ask.get("kind") != asks.INTAKE else "start or drop"
            raise Refused(f"--reply: {ref} is from the collaborator {items.person_name(reply.get('author'))}; only "
                          f"the owner can answer a {what} ask (the start, budget, continue, close and stop are the "
                          "owner's). Tell them so in your reply.")
    if ask.get("kind") != asks.INTAKE:
        when = reply.get("sent_at") if isinstance(reply.get("sent_at"), (int, float)) else rows.epoch(reply.get("at"))
        if when < rows.epoch(ask.get("at")):
            raise Refused(f"--reply: {ref} was written before ask {ask['id']} was raised; it cannot answer it")
    return reply


def _repo_named(cfg: dict, name: str) -> str:
    """The configured repo whose path or last part is `name`. Else Refused."""
    given = str(name or "").strip()
    repos = [r for r in cfg.get("repos", []) if isinstance(r, str) and r]
    hits = [r for r in repos if given and (Path(r).name == given or str(Path(r).resolve()) == str(
        Path(given).expanduser().resolve()))]
    if len(hits) != 1:
        names = ", ".join(Path(r).name for r in repos) or "none"
        raise Refused(f"--repo: {given!r} is not one of the configured repos ({names})")
    return hits[0]


def _live_ask(ask_id: str) -> dict:
    found, decisions, bad = rows.read_all()
    if bad:
        raise Refused("asks: bad lines; cannot tell what is live")
    ask = next((a for a in rows.live_asks(found, decisions) if a["id"] == ask_id), None)
    if ask is None:
        first = next((d for d in decisions if d["ask_id"] == ask_id), None)
        if first is not None:
            raise Refused(f"ask {ask_id} already ended ({first.get('end')} {first.get('key', '')}, by "
                          f"{first.get('by')} via {first.get('via')}); the first answer stays")
        raise Refused(f"--ask: no live ask {ask_id}")
    return ask


def cmd_pi_begin(args) -> int:
    """The agent's reading of the owner's go: accept the request in a repo with a budget, citing the reply."""
    row = _pi_row(talk=True)
    if row.get("state") != items.TALK:
        raise Refused("begin: this project already started")
    cfg = _load()
    repo = _repo_named(cfg, args.repo)
    why = items.grant_problem(row["id"], args.budget, cfg)
    if why:
        raise Refused(why)
    title = _title(args.title)
    ask = _live_ask(str(row.get("ask_id", "")))
    reply = _owner_reply(row, args.reply, ask)
    usd = int(args.budget) if float(args.budget).is_integer() else args.budget
    status, body = items.end_ask(
        ask["id"], "answer", "accept", f"The agent read the owner's reply {reply['ref']} as the go.", by="agent",
        via=row["gate"], extra={"budget_usd": usd, "repo": repo, "title": title}, reply_ref=reply["ref"])
    if status != 200:
        raise Refused(_why(body))
    print(f"Recorded: it starts in {Path(repo).name} with a ${usd:g} budget. EV posts the start in the thread. "
          "End your turn.")
    return 0


def cmd_pi_answer(args) -> int:
    """The agent's reading of the owner's reply as the answer to one of its asks, citing the reply. A closing key
    (`close_project`, or `stop` on a runner ask) is refused: only the owner closes (design 3.1, C2)."""
    row = _pi_row(talk=True)
    ask = _live_ask(args.ask)
    if args.key == CLOSE_KEY or (args.key == STOP_KEY and ask.get("by") == "runner"):
        raise Refused(OWNER_CLOSES)
    talk = row.get("state") == items.TALK
    if ask.get("kind") == asks.INTAKE:
        if ask["id"] != row.get("ask_id"):
            raise Refused(f"--ask: {ask['id']} is not the intake ask of this project")
        if args.key == "accept":
            raise Refused("--key: a start is recorded with ev pi begin (it names the repo and the budget)")
        if args.key != "drop":
            raise Refused("--key: the intake ask takes drop here")
    elif talk or ask.get("project") != row["id"]:
        raise Refused(f"--ask: {ask['id']} is not an ask of this project")
    if args.budget is not None and ask.get("kind") != "budget":
        raise Refused("--budget: only the answer to a budget ask grants budget")
    reply = _owner_reply(row, args.reply, ask, collaborator_ok=ask.get("kind") in COLLABORATOR_KINDS)
    question = ask.get("kind") == asks.QUESTION
    if question and args.key:
        raise Refused("--key: a question takes no key; its answer is the reply's own text")
    if args.budget is not None:
        why = items.grant_problem(row["id"], args.budget, _load())
        if why:
            raise Refused(why)
    reason = str(args.reason or "").strip() or f"The agent read the owner's reply {reply['ref']} as: {args.key}."
    status, body = items.end_ask(ask["id"], "answer", "" if question else args.key, reason, by="agent",
                                 via=row["gate"], reply_ref=reply["ref"],
                                 text=str(reply.get("text", ""))[:rows.MAX_ANSWER_TEXT] if question else "")
    if status != 200:
        raise Refused(_why(body))
    if args.budget is not None:
        # The grant is the owner's (spend allows no other granter); the decision row says the agent read it.
        status, body = items.budget_grant(row["id"], args.budget)
        if status != 200:
            print(f"Answer recorded; the grant was refused: {_why(body)}", file=sys.stderr)
            return 1
    print(f"Answer recorded for {ask['id']}" + (f": {args.key}" if args.key else "") + ".")
    return 0


def spawn_selfupdate(ask_id: str) -> int:
    """Start `ev selfupdate --ask <id>` detached, in its own session (an `ev stop` of the runner and the turns does
    not reach it), with no agent token; its output goes to its log file. Returns its pid."""
    argv, env = launch("selfupdate")
    env = {k: v for k, v in env.items() if k not in ("EV_PROJECT", "EV_TOKEN", "EV_DESK_TOKEN")}
    with open(paths.private(paths.log_file("selfupdate")), "ab") as log:
        proc = subprocess.Popen(argv + ["--ask", ask_id], start_new_session=True, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=log, env=env, cwd=str(paths.home()))
    return proc.pid


def cmd_pi_update(args) -> int:
    """The PI starts the self-update the owner approved (design section 27): under the lock, refused unless the ask
    is this project's, carries `self_update`, was answered `update` by the owner less than 24 h ago, was never used,
    and the version is not installed yet. The gate event is written under the lock (single use); then the
    detached `ev selfupdate` does the merge, the update and the restart."""
    row = _pi_row()
    with rows.locked():
        ask, why = selfupdate.approval(args.ask, row["id"], time.time())
        if why:
            raise Refused(why)
        if selfupdate.used(args.ask):
            raise Refused(f"--ask: the self-update of {args.ask} was started already; an approval is used once")
        version = ask[asks.SELF_UPDATE]["version"]
        folder = selfupdate.cache_folder(version)
        if folder.exists():
            raise Refused(f"version: {version} is installed already ({folder}); a self-update installs a new version")
        items.add_event("", row["id"], selfupdate.EVENT, f"The owner approved the self-update to {version} "
                        f"(PR #{ask[asks.SELF_UPDATE]['pr']}); EV starts it.", items.RUNNER,
                        selfupdate.gate_ref(args.ask))
    try:
        spawn_selfupdate(args.ask)
    except OSError as error:
        print(f"The self-update could not start ({error.strerror or error}); the approval is used: raise a new ask.",
              file=sys.stderr)
        return 1
    print(f"Self-update to {version} started; EV posts each step in the thread and restarts itself. End your turn.")
    return 0


def cmd_selfupdate(args) -> int:
    """The detached self-update (`ev pi update` starts it). Refused for an EV agent: it runs only as EV's own
    process, and only after `ev pi update` wrote the gate event."""
    _owner_only("ev selfupdate")
    _log_setup()
    return selfupdate.run(args.ask)


def cmd_pi_reply(args) -> int:
    """The agent answers one of the owner's chat messages by its id: the answer is posted where the message came
    from (a Slack thread, or the page), and the message is `answered`. For a message that reached the agent in the
    middle of its work (section 19)."""
    row = _pi_row()
    text = str(args.text or "").strip()
    if not text:
        raise Refused("--text: an answer needs a text")
    message = next((m for m in items.chat(row["id"]) if m["id"] == str(args.chat or "").strip()), None)
    if message is None or message.get("from") not in items.STEER_FROM:
        raise Refused(f"--chat: {args.chat!r} is not a message of the owner or a collaborator to this project")
    if message.get("state") == "answered":
        raise Refused(f"--chat: {message['id']} is already answered")
    items.answer_chat(row["id"], [message["id"]], text[:items.MAX_CHAT])
    print(f"Answer recorded for {message['id']}; EV posts it where the message came from. Go on with the work.")
    return 0


def _collaborator(row: dict, args) -> int:
    """Add or remove a collaborator as the effect of the thread message `--reply` (items.change_collaborator holds
    every check: only the owner's message, or for an add a collaborator's, that mentions the person)."""
    status, body = items.change_collaborator(row["id"], args.change, args.user, args.reply)
    if status != 200:
        raise Refused(_why(body))
    if body["changed"]:
        print(f"Recorded. EV posts in the thread: {body['line']}")
    else:
        print(f"Nothing changed: {args.user} {'is already' if args.change == 'add' else 'is not'} a collaborator.")
    return 0


def cmd_pi_collaborator(args) -> int:
    """The talk agent or the PI records that the owner (or, for an add, a collaborator) named a collaborator."""
    return _collaborator(_pi_row(talk=True), args)


def cmd_desk_collaborator(args) -> int:
    """The front desk records that the owner (or, for an add, a collaborator) named a collaborator."""
    return _collaborator(_desk_row(), args)


def cmd_pi_skip(args) -> int:
    """The agent reads a thread message as meant for another person: it is marked answered with no reply, so EV
    posts nothing for it (section 21)."""
    row = _pi_row(talk=True)
    ref = str(args.reply or "").strip()
    message = next((m for m in items.chat(row["id"]) if ref and m.get("ref") == ref
                    and m.get("from") in items.STEER_FROM), None)
    if message is None:
        raise Refused(f"--reply: {ref!r} is not a thread message to this project that EV has read")
    if message.get("state") == "answered":
        raise Refused(f"--reply: {ref} is already answered")
    items.set_chat(row["id"], message["id"], "answered")
    print("Skipped: EV posts nothing for that message.")
    return 0


def cmd_desk_skip(args) -> int:
    """The front desk reads a thread message as meant for another person: it is `skipped`, EV posts nothing."""
    row = _desk_row()
    ref = str(args.reply or "").strip()
    message = next((m for m in items.desk(row["id"]) if ref and m.get("ref") == ref), None)
    if message is None:
        raise Refused(f"--reply: {ref!r} is not a message in this project's thread that EV has read")
    if message.get("state") != "queued":
        raise Refused(f"--reply: {ref} is already {message.get('state')}")
    items.set_desk(row["id"], message["id"], "skipped")
    print("Skipped: EV posts nothing for that message. End with one short line.")
    return 0


def cmd_pi_folder(args) -> int:
    """The agent names its experiment folder: the front desk may read it (owner ruling 2026-12-03)."""
    row = _pi_row()
    folder, why = desk.folder_problem(row, args.path, _load())
    if why:
        raise Refused(why)
    items.set_project(row["id"], folder=folder)
    print(f"Folder recorded: {folder}. The front desk may read it.")
    return 0


def _desk_row() -> dict:
    """The project of the calling front desk: EV_PROJECT, checked against EV_DESK_TOKEN. Else Refused."""
    project = os.environ.get("EV_PROJECT", "")
    token = os.environ.get("EV_DESK_TOKEN", "")
    row = items.projects().get(project) if project else None
    mine = row.get("desk_token") if row else None
    if not token or not isinstance(mine, str) or not mine or not hmac.compare_digest(mine.encode(), token.encode()):
        raise Refused("EV_PROJECT, EV_DESK_TOKEN: missing or not the desk token of this project; only a front desk "
                      "that EV runs may use ev desk")
    return row


def cmd_desk_forward(args) -> int:
    """The front desk forwards the owner's thread message to the PI (only the owner's: code checks it)."""
    row = _desk_row()
    status, body = items.desk_forward(row["id"], args.reply)
    if status != 200:
        raise Refused(_why(body))
    print("Forwarded to the PI. End with one short line; EV posts that it passed the message to the agent.")
    return 0


def cmd_desk_compact(args) -> int:
    """The front desk asks EV to compact its session after this message."""
    row = _desk_row()
    items.set_project(row["id"], desk_care="compact")
    print("Compact requested. EV compacts your session after this message.")
    return 0


def cmd_pi_compact(args) -> int:
    """The agent asks EV to compact its session after this turn (it decides when; EV only suggests)."""
    problems = care.request_compact(pi_project())
    if problems:
        raise Refused("; ".join(problems))
    print("Compact requested. End the turn now: EV compacts this session after it, then sends the regain prompt.")
    return 0


MAX_UPLOAD_TEXT = 300


def _upload_file(row: dict, cfg: dict, given: str) -> Path:
    """The file a PI may send (design 3.5, F4): the path resolved (symlinks followed) inside the project's repo
    or its hand-off folder, in no `blocked_parts` folder, a regular file of at most 20 MB. Else Refused, naming
    --file."""
    raw = Path(str(given or "")).expanduser()
    try:
        real = raw.resolve(strict=True)
    except (OSError, RuntimeError):
        raise Refused(f"--file: {given} does not exist") from None
    roots = [paths.handoff_dir(row["id"]).resolve()]
    if row.get("repo"):
        roots.append(Path(row["repo"]).resolve())
    if not guard._inside(real, roots):
        raise Refused(f"--file: {given} is outside the project's repo and its hand-off folder")
    blocked = cfg.get("blocked_parts") if isinstance(cfg.get("blocked_parts"), list) else []
    part = guard._blocked_part(real, roots, set(blocked or config.DEFAULTS["blocked_parts"]))
    if part:
        raise Refused(f"--file: {given} is in a blocked folder ({part}); files there are never sent")
    if not real.is_file():
        raise Refused(f"--file: {given} is not a regular file")
    size = real.stat().st_size
    if size > channels.base.MAX_FILE_BYTES:
        raise Refused(f"--file: {given} has {channels.base.size_text(size)}; at most "
                      f"{channels.base.size_text(channels.base.MAX_FILE_BYTES)} is sent")
    return real


def cmd_pi_upload(args) -> int:
    """The PI sends a file in the project's Slack thread (design 3.5, F4-F6), with an optional one-line text."""
    row = _pi_row()
    cfg = _load()
    path = _upload_file(row, cfg, args.file)
    text = str(args.text or "").strip()
    if "\n" in text or len(text) > MAX_UPLOAD_TEXT:
        raise Refused(f"--text: one line of at most {MAX_UPLOAD_TEXT} characters")
    item = next((i for i in items.items() if i.get("id") == row.get("item_id")), None)
    kind, _, channel_id = str((item or {}).get("gate") or "").partition(":")
    gate = config.find_gate(cfg, kind, channel_id) if channel_id else None
    if item is None or gate is None:
        raise Refused("--file: this project's request did not come from a gate thread; there is no thread to "
                      "send a file to")
    if not channels.make(gate, cfg, None).upload(item, path, path.name, text):
        print(f"Not sent: {path.name}. EV logged why; say in your reply where the file is.", file=sys.stderr)
        return 1
    print(f"Sent: {path.name} in the project's thread.")
    return 0


def cmd_pi_title(args) -> int:
    """Set or correct the project's short title."""
    row = _pi_row()
    items.set_project(row["id"], title=_title(args.text))
    print("Title set.")
    return 0


def cmd_pi_guard(args) -> int:
    if getattr(args, "desk", None) is not None:
        try:
            cfg = config.load()
        except (ValueError, OSError):
            cfg = config.DEFAULTS
        row = items.projects().get(args.desk)
        roots = [paths.desk_dir(args.desk)] if row is not None else []
        folder = desk.folder_of(row, cfg) if row is not None else ""
        if folder:
            roots.append(Path(folder))
        blocked = cfg.get("blocked_parts") if isinstance(cfg.get("blocked_parts"), list) else []
        guard_code, message = guard.desk_hook(sys.stdin.read(), roots, blocked or config.DEFAULTS["blocked_parts"])
        if message:
            print(message, file=sys.stderr)
        return guard_code
    if getattr(args, "checkpoint", None) is not None:
        try:
            cfg = config.load()
        except (ValueError, OSError):
            cfg = config.DEFAULTS
        from ev import checkpoint
        try:
            roots = checkpoint.guard_roots(args.checkpoint, cfg)
        except Exception:
            roots = None
        blocked = cfg.get("blocked_parts") if isinstance(cfg.get("blocked_parts"), list) else []
        blocked = blocked or config.DEFAULTS["blocked_parts"]
        if roots is None:
            refusal = lambda _data: "EV: no checkpoint review is running for this ask; refused."  # noqa: E731
        else:
            refusal = lambda data: guard.checkpoint_refusal(data, roots, blocked)  # noqa: E731
        guard_code, message = guard.read_hook(sys.stdin.read(), refusal)
        if message:
            print(message, file=sys.stderr)
        return guard_code
    if getattr(args, "slack_channel", None) is not None:
        guard_code, message = guard.slack_hook(sys.stdin.read(), list(args.slack_tool or []), args.slack_channel)
        if message:
            print(message, file=sys.stderr)
        return guard_code
    try:
        cfg = config.load()
    except (ValueError, OSError):
        cfg = config.DEFAULTS
    deploy = cfg.get("deploy_commands")
    if not isinstance(deploy, list):
        deploy = config.DEFAULTS["deploy_commands"]
    guard_code, message = guard.hook(sys.stdin.read(), deploy, talk=bool(getattr(args, "talk", False)))
    if message:
        print(message, file=sys.stderr)
    return guard_code


# argv

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ev", description="EV: research projects run by headless agents.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="set up the repos and the gates")
    p.add_argument("--repo", action="append", metavar="PATH")
    p.add_argument("--slack-channel", metavar="ID")
    p.add_argument("--slack-mention", metavar="TEXT")
    p.add_argument("--slack-owner-id", metavar="ID")
    p.add_argument("--slack-post", action="store_true")
    p.add_argument("--decision-skill", metavar="PATH")
    p.add_argument("--stash-skill", metavar="NAME")
    p.add_argument("--regain-skill", metavar="NAME")
    p.add_argument("--pi-plugin", action="append", metavar="ID_OR_PATH",
                   help="a plugin whose skills the agents get: an installed id (name@marketplace) or a folder")
    p.add_argument("--budget", type=float, metavar="USD")
    p.add_argument("--model", metavar="NAME")
    p.add_argument("--show", action="store_true")
    p.add_argument("--no-slack-probe", action="store_true")
    p.set_defaults(func=cmd_init)

    sub.add_parser("run", help="run the runner in this terminal").set_defaults(func=cmd_run)
    p = sub.add_parser("serve", help="run the page server in this terminal")
    p.add_argument("--port", type=int)
    p.set_defaults(func=cmd_serve)
    sub.add_parser("start", help="start the runner and the page server, detached").set_defaults(func=cmd_start)
    sub.add_parser("stop", help="stop them and every live turn").set_defaults(func=cmd_stop)
    sub.add_parser("status", help="what EV is doing").set_defaults(func=cmd_status)
    sub.add_parser("doctor", help="check the setup").set_defaults(func=cmd_doctor)

    sub.add_parser("mcp", help="serve EV's tools to a Claude session over stdio (MCP)").set_defaults(func=cmd_mcp)
    p = sub.add_parser("ledger", help="the answered asks: the owner's key against the picks, reasons, reviews")
    p.add_argument("--project", default="", help="only this project")
    p.add_argument("--json", action="store_true", help="print the rows as JSON")
    p.set_defaults(func=cmd_ledger)

    item = sub.add_parser("item", help="items").add_subparsers(dest="action", required=True)
    p = item.add_parser("add", help="add a research item by hand")
    p.add_argument("--text", required=True)
    p.add_argument("--author", default="owner")
    p.add_argument("--link", default="")
    p.add_argument("--budget", type=float, metavar="USD")
    p.add_argument("--repo", metavar="PATH")
    p.set_defaults(func=cmd_item_add)

    ask = sub.add_parser("ask", help="asks").add_subparsers(dest="action", required=True)
    p = ask.add_parser("add", help="add one ask from a JSON file")
    p.add_argument("file")
    p.add_argument("--replaces", metavar="ID")
    p.set_defaults(func=cmd_ask_add)
    p = ask.add_parser("withdraw", help="withdraw a live ask")
    p.add_argument("id")
    p.add_argument("--reason", default="")
    p.set_defaults(func=cmd_ask_withdraw)
    ask.add_parser("check", help="check the ask files").set_defaults(func=cmd_ask_check)

    sp = sub.add_parser("spend", help="spend rows").add_subparsers(dest="action", required=True)
    p = sp.add_parser("add", help="add a spend row")
    p.add_argument("--project", required=True)
    p.add_argument("--type", required=True, metavar="grant|spend|plan")
    p.add_argument("--usd", type=float, required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--by", default="owner")
    p.set_defaults(func=cmd_spend_add)
    sp.add_parser("check", help="check the spend file").set_defaults(func=cmd_spend_check)

    fd = sub.add_parser("finding", help="findings").add_subparsers(dest="action", required=True)
    p = fd.add_parser("add", help="add a finding as the owner")
    p.add_argument("--project", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--sure", required=True)
    p.add_argument("--source", required=True)
    p.set_defaults(func=cmd_finding_add)

    p = sub.add_parser("selfupdate", help="the detached self-update that ev pi update starts (EV's own process)")
    p.add_argument("--ask", required=True, metavar="ID")
    p.set_defaults(func=cmd_selfupdate)
    p = sub.add_parser("restart", help="restart a done or stopped project (same id, thread and session)")
    p.add_argument("project")
    p.add_argument("--text", default="", help="what is next; the agent gets it as owner chat")
    p.set_defaults(func=cmd_restart)

    pi = sub.add_parser("pi", help="the commands a PI may run").add_subparsers(dest="action", required=True)
    p = pi.add_parser("ask", help="raise an ask of this project from a JSON file")
    p.add_argument("file")
    p.add_argument("--replaces", metavar="ID")
    p.set_defaults(func=cmd_pi_ask)
    p = pi.add_parser("question", help="ask the requester one free-text follow-up question")
    p.add_argument("--ask", required=True, help="the question, one or two sentences")
    p.add_argument("--why", required=True, help="what the answer changes")
    p.add_argument("--scope", action="store_true",
                   help=f"the scope question: one live per project, at most {asks.MAX_SCOPE_ASK} characters")
    p.set_defaults(func=cmd_pi_question)
    p = pi.add_parser("finding", help="record a finding of this project")
    p.add_argument("--text", required=True)
    p.add_argument("--sure", required=True)
    p.add_argument("--source", required=True)
    p.set_defaults(func=cmd_pi_finding)
    p = pi.add_parser("note", help="record that the owner changed direction in chat")
    p.add_argument("--text", required=True)
    p.set_defaults(func=cmd_pi_note)
    p = pi.add_parser("spend", help="declare spend or planned spend of this project")
    p.add_argument("--usd", type=float, required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--type", default="spend", metavar="spend|plan")
    p.add_argument("--by", default=None)
    p.set_defaults(func=cmd_pi_spend)
    p = pi.add_parser("begin", help="record the owner's go from a thread reply: start in a repo with a budget")
    p.add_argument("--repo", required=True, help="a configured repo, by name or path")
    p.add_argument("--budget", type=float, required=True, metavar="USD")
    p.add_argument("--title", required=True, help=f"the project's short title, one line, at most {titles.MAX}")
    p.add_argument("--reply", required=True, metavar="REF", help="the owner's thread reply this rests on")
    p.set_defaults(func=cmd_pi_begin)
    p = pi.add_parser("answer", help="record the owner's thread reply as the answer to one of your asks")
    p.add_argument("--ask", required=True, metavar="ID")
    p.add_argument("--key", default="", help="the choice key; none for a question")
    p.add_argument("--reply", required=True, metavar="REF")
    p.add_argument("--reason", default="")
    p.add_argument("--budget", type=float, metavar="USD", help="for a budget ask: the grant the owner gave")
    p.set_defaults(func=cmd_pi_answer)
    p = pi.add_parser("folder", help="name the project's experiment folder (the front desk may read it)")
    p.add_argument("--path", required=True)
    p.set_defaults(func=cmd_pi_folder)
    p = pi.add_parser("reply", help="answer one of the owner's chat messages by its chat id")
    p.add_argument("--chat", required=True, metavar="ID")
    p.add_argument("--text", required=True)
    p.set_defaults(func=cmd_pi_reply)
    pi.add_parser("compact", help="ask EV to compact this session after the turn (hand-off written first)"
                  ).set_defaults(func=cmd_pi_compact)
    p = pi.add_parser("collaborator", help="add or remove a collaborator, as the owner's thread message says")
    p.add_argument("change", choices=("add", "remove"))
    p.add_argument("user", metavar="USER_ID", help="the Slack user id from the mention <@U...>")
    p.add_argument("--reply", required=True, metavar="REF", help="the thread message that says so")
    p.set_defaults(func=cmd_pi_collaborator)
    p = pi.add_parser("skip", help="post nothing for a thread message that is for another person")
    p.add_argument("--reply", required=True, metavar="REF")
    p.set_defaults(func=cmd_pi_skip)
    p = pi.add_parser("upload", help="send a file of the repo or the hand-off folder in the project's thread")
    p.add_argument("--file", required=True, metavar="PATH")
    p.add_argument("--text", default="", help="one line sent with the file")
    p.set_defaults(func=cmd_pi_upload)
    p = pi.add_parser("update", help="start the self-update of EV the owner approved (an approve ask with "
                                     "self_update, answered update)")
    p.add_argument("--ask", required=True, metavar="ID")
    p.set_defaults(func=cmd_pi_update)
    p = pi.add_parser("title", help="set the project's short title")
    p.add_argument("--text", required=True)
    p.set_defaults(func=cmd_pi_title)
    p = pi.add_parser("guard", help="the PreToolUse hook; reads the hook JSON on stdin")
    p.add_argument("--talk", action="store_true", help="talk mode: only Read, Glob, Grep and ev pi begin|answer")
    p.add_argument("--slack-channel", metavar="ID",
                   help="a Slack one-shot session: only the --slack-tool tools, only on this channel")
    p.add_argument("--slack-tool", action="append", metavar="NAME", help="a tool the Slack session may call")
    p.add_argument("--desk", metavar="PROJECT", help="the front desk of a project: read only, in its folders")
    p.add_argument("--checkpoint", metavar="ASK_ID",
                   help="the checkpoint review of an ask: read only, in its snapshot and the experiment folder")
    p.set_defaults(func=cmd_pi_guard)
    dk = sub.add_parser("desk", help="the commands a front desk may run").add_subparsers(dest="action", required=True)
    p = dk.add_parser("forward", help="forward the owner's thread message to the PI")
    p.add_argument("--reply", required=True, metavar="REF")
    p.set_defaults(func=cmd_desk_forward)
    dk.add_parser("compact", help="ask EV to compact the desk's session after this message"
                  ).set_defaults(func=cmd_desk_compact)
    p = dk.add_parser("collaborator", help="add or remove a collaborator, as the owner's thread message says")
    p.add_argument("change", choices=("add", "remove"))
    p.add_argument("user", metavar="USER_ID")
    p.add_argument("--reply", required=True, metavar="REF")
    p.set_defaults(func=cmd_desk_collaborator)
    p = dk.add_parser("skip", help="post nothing for a thread message that is for another person")
    p.add_argument("--reply", required=True, metavar="REF")
    p.set_defaults(func=cmd_desk_skip)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run one `ev` command. Returns the exit code."""
    try:
        args = _parser().parse_args(argv)
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 2
    try:
        return int(args.func(args) or 0)
    except Refused as refused:
        return refuse(refused)
    except ValueError as error:
        return refuse(error)
