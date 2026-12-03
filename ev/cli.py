"""The `ev` commands. Each prints short plain lines and returns 0, or 1 on a refusal or a failed check.

A refusal prints `Refused, nothing was written: <why>` to stderr. No command prints a token or a session id.
Every write goes through the row writers; this module builds no state path of its own.

Owner commands: init, run, serve, start, stop, status, doctor, item add, ask add|withdraw|check,
spend add|check, finding add, mcp (the MCP server over stdio; see ev/mcp.py). PI commands:
pi ask|question|finding|note|spend (checked against EV_PROJECT and EV_TOKEN) and pi guard (the PreToolUse hook; it needs
no token).
"""
import argparse
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
from collections import Counter
from pathlib import Path

import ev
from ev import asks, config, driver, guard, items, paths, rows, server, spend
from ev.channels import slack as slack_channel

PREFIX = "Refused, nothing was written: "
PROBE_PROMPT = "Reply with the one word: ok"
SLACK_NOT_SET = "Slack is not set up: ingest and replies are off; run ev init"
DAEMONS = ("run", "serve")
MIN_PYTHON = (3, 11)
_OURS = re.compile(r"(^|\s)-m ev(\s|$)")
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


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
    opts = driver.SessionOpts(model=cfg.get("model", ""), mcp="inherit", tools="")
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
    with open(paths.log_file(name), "ab") as log:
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


def cmd_stop(args) -> int:
    for name in DAEMONS:
        pid = recorded_pid(name)
        if pid > 1 and is_ours(pid):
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
    print(f"live turns: {len(driver.live_turns())}")
    spend_rows, bad_spend = rows.read_rows(paths.spend(), spend.SPEND_NEED)
    if bad_spend:
        print("spend: cannot tell (bad lines; run ev doctor)")
    else:
        total = spend.totals(spend_rows, live)["total"]
        print(f"spend: budget ${total['budget']:g}, current ${total['current']:g}, "
              f"projected {'at least ' if total['at_least'] else ''}${total['projected']:g}")
    print(f"Page: {page_address(cfg)}")
    return 0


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
        for gate in cfg.get("gates") if isinstance(cfg.get("gates"), list) else []:
            if isinstance(gate, dict) and gate.get("kind") == "slack":
                what = f"slack gate {gate.get('channel', '')}"
                missing = slack_missing(cfg.get("slack"))
                check(not missing, what, f"{SLACK_NOT_SET} (missing: {', '.join(missing)}); "
                                         "manual ev item add still works")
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


def cmd_ask_withdraw(args) -> int:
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

def pi_project() -> str:
    """The project of the calling PI: EV_PROJECT, checked against EV_TOKEN. Else Refused."""
    project = os.environ.get("EV_PROJECT", "")
    token = os.environ.get("EV_TOKEN", "")
    pi_row = items.project_by_token(project, token) if project and token else None
    if pi_row is None:
        raise Refused("EV_PROJECT, EV_TOKEN: missing or not the token of this project; only a PI that EV runs "
                      "may use ev pi")
    return project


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
    status, body = items.raise_ask(asks.question_ask(project, args.ask, args.why, "pi"), items.AGENT)
    if status != 200:
        raise Refused(_why(body))
    print(f"Question: {body['id']}. End the turn with status waiting; the reply comes at a later turn.")
    return 0


def cmd_pi_finding(args) -> int:
    status, body = items.add_finding(pi_project(), args.text, args.sure, args.source, "pi")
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


def cmd_pi_guard(args) -> int:
    try:
        cfg = config.load()
    except (ValueError, OSError):
        cfg = config.DEFAULTS
    deploy = cfg.get("deploy_commands")
    if not isinstance(deploy, list):
        deploy = config.DEFAULTS["deploy_commands"]
    guard_code, message = guard.hook(sys.stdin.read(), deploy)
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

    pi = sub.add_parser("pi", help="the commands a PI may run").add_subparsers(dest="action", required=True)
    p = pi.add_parser("ask", help="raise an ask of this project from a JSON file")
    p.add_argument("file")
    p.add_argument("--replaces", metavar="ID")
    p.set_defaults(func=cmd_pi_ask)
    p = pi.add_parser("question", help="ask the requester one free-text follow-up question")
    p.add_argument("--ask", required=True, help="the question, one or two sentences")
    p.add_argument("--why", required=True, help="what the answer changes")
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
    pi.add_parser("guard", help="the PreToolUse hook for Bash; reads the hook JSON on stdin").set_defaults(
        func=cmd_pi_guard)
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
