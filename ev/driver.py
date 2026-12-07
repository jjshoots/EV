"""The driver: runs one agent turn at a time through the installed `claude` CLI.

Driver           the base. `start`, `send` and `one_shot` hold every promise (session lock, rows,
                 wall-clock limit, cwd check). Subclasses override only `_run`.
ClaudeCliDriver  `_run` starts `claude -p ... --output-format stream-json` and parses the stream.
FakeDriver       `_run` replays a script and records each call. For tests.

Rows: `agent_sessions.jsonl` (one row per session id started) and `turns.jsonl` (a start row before
the process starts, a pid row when the pid is known, an end row always). The state-dir lock is
never held while a turn runs: each row append takes and releases it.
"""
import copy
import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

import ev
from ev import config, pause, paths, rows

TESTED_CLI = "2.1.335"
KILL_WAIT_SECONDS = 3
PRECOMPACT_TEXT = "Keep the hand-off path and the next action."
EMPTY_MCP = '{"mcpServers":{}}'
# One source for the scope scout's brief (design 3.4, S1/S5): appended to the talk and PI system prompts.
SCOUT_BRIEF = ev.root() / "ev" / "prompts" / "scope.md"
SCOUT_HEADING = ("## The scout's brief\n\nGive the scope subagent the text below, as written, as its prompt; then the "
                 "request.\n\n")


@dataclass
class SessionOpts:
    """The options of one session. `tools`: None = the CLI default set, "" = no built-in tools."""
    model: str = ""
    permission_mode: str = "dontAsk"
    allowed_tools: tuple = ()
    disallowed_tools: tuple = ()
    system_prompt_file: str = ""
    scout_brief: bool = False  # append ev/prompts/scope.md to the system prompt, under SCOUT_HEADING
    add_dirs: tuple = ()
    settings_json: str = ""
    mcp: str = "none"
    env: dict = field(default_factory=dict)
    tools: str | None = None
    plugin_dirs: tuple = ()
    live: bool = False  # one long-lived process per session (ev/live.py); a per-turn driver ignores it


@dataclass
class Turn:
    """The result of one turn."""
    session_id: str = ""
    ok: bool = False
    text: str = ""
    tokens: int = 0
    compacted: bool = False
    error: str = ""
    tool_results: list = field(default_factory=list)
    init: dict = field(default_factory=dict)
    turn_id: str = ""
    refused: bool = False


def _refused(session_id: str, why: str) -> Turn:
    return Turn(session_id=session_id, ok=False, refused=True, error=why)


class Driver:
    """The base. Public methods hold the promises; `_run` is the hook."""

    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self._local = threading.local()

    def start(self, project: str, session_id: str, cwd: Path, prompt: str, purpose: str,
              opts: SessionOpts) -> Turn:
        """A new session with this id, in `cwd` (inside a configured repo)."""
        return self._turn("start", project, session_id, cwd, prompt, purpose, opts, resume=False)

    def send(self, project: str, session_id: str, cwd: Path, prompt: str, purpose: str,
             opts: SessionOpts) -> Turn:
        """One more turn of an existing session."""
        return self._turn("send", project, session_id, cwd, prompt, purpose, opts, resume=True)

    def one_shot(self, prompt: str, purpose: str, opts: SessionOpts) -> Turn:
        """One turn of a new session in a new empty temp dir that is removed afterwards. Project ""."""
        folder = Path(tempfile.mkdtemp(prefix="ev-one-shot-")).resolve()
        try:
            return self._turn("one_shot", "", str(uuid.uuid4()), folder, prompt, purpose, opts,
                              resume=False)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def _run(self, session_id: str, cwd: Path, prompt: str, opts: SessionOpts, resume: bool,
             on_pid: Callable[[int], None]) -> Turn:
        """The hook: run one turn; call `on_pid(pid)` as soon as the process exists."""
        raise NotImplementedError

    def _turn(self, kind: str, project: str, session_id: str, cwd: Path, prompt: str, purpose: str,
              opts: SessionOpts, resume: bool) -> Turn:
        if purpose != pause.PROBE and pause.current() is not None:
            return _refused(session_id, pause.REFUSED)
        if kind != "one_shot" and config.repo_of(self.cfg, cwd) is None and not in_desk(cwd):
            return _refused(session_id, f"cwd: {cwd} is not inside a configured repo")
        try:
            lock_path = paths.session_lock(session_id)
        except ValueError as error:
            return _refused(session_id, str(error))
        paths.ensure()
        handle = open(lock_path, "a")
        try:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return _refused(session_id, "session busy")
            return self._locked_turn(kind, project, session_id, Path(cwd), prompt, purpose, opts, resume)
        finally:
            handle.close()

    def _locked_turn(self, kind: str, project: str, session_id: str, cwd: Path, prompt: str, purpose: str,
                     opts: SessionOpts, resume: bool) -> Turn:
        turn_id = uuid.uuid4().hex
        if not resume:
            rows.append(paths.agent_sessions(), {"session_id": session_id, "project": project,
                                                 "purpose": purpose, "at": rows.now()})
        rows.append(paths.turns(), {"turn_id": turn_id, "project": project, "session_id": session_id,
                                    "purpose": purpose, "pid": 0, "started": rows.now()})
        state = {"pid": 0, "timed_out": False}
        guard = threading.Lock()

        def on_pid(pid: int) -> None:
            with guard:
                state["pid"] = pid
                late = state["timed_out"]
            rows.append(paths.turns(), {"turn_id": turn_id, "pid": pid})
            if late:
                kill_group(pid)

        def over_limit() -> None:
            with guard:
                state["timed_out"] = True
                pid = state["pid"]
            if pid:
                kill_group(pid)

        self._local.call = {"kind": kind, "project": project, "session_id": session_id, "cwd": cwd,
                            "prompt": prompt, "purpose": purpose, "opts": opts}
        timer = threading.Timer(float(self.cfg.get("turn_limit_seconds", 3600)), over_limit)
        timer.daemon = True
        timer.start()
        try:
            turn = self._run(session_id, cwd, prompt, opts, resume, on_pid)
        except Exception as error:
            turn = Turn(ok=False, error=f"{type(error).__name__}: {error}")
        finally:
            timer.cancel()
            self._local.call = None
        turn = replace(turn, session_id=session_id, turn_id=turn_id, refused=False)
        if state["timed_out"]:
            turn = replace(turn, ok=False, error="turn limit")
        end_turn(turn_id, turn.ok, turn.tokens, turn.compacted, turn.error)
        return turn


def _stream_args(session_id: str, prompt: str, opts: SessionOpts, resume: bool, claude: str) -> list[str]:
    """The argv of one CLI turn."""
    argv = [claude, "-p", prompt, "--resume" if resume else "--session-id", session_id,
            "--output-format", "stream-json", "--verbose"]
    return argv + option_args(opts)


def scout_brief(opts: SessionOpts) -> str:
    """The text appended after the system prompt file: the scout's brief (scope.md without its title line) under
    SCOUT_HEADING, when `opts.scout_brief` and the file exists; else ""."""
    if not opts.scout_brief or not SCOUT_BRIEF.is_file():
        return ""
    lines = SCOUT_BRIEF.read_text(encoding="utf-8").splitlines()
    body = "\n".join(lines[1:] if lines and lines[0].startswith("# ") else lines).strip()
    return "\n\n" + SCOUT_HEADING + body + "\n"


def option_args(opts: SessionOpts) -> list[str]:
    """The argv of a session's options (permission mode, model, tools, prompt, folders, settings, MCP, plugins)."""
    argv = ["--permission-mode", opts.permission_mode]
    if opts.model:
        argv += ["--model", opts.model]
    if opts.allowed_tools:
        argv += ["--allowedTools", ",".join(opts.allowed_tools)]
    if opts.disallowed_tools:
        argv += ["--disallowedTools", *opts.disallowed_tools]
    if opts.system_prompt_file:
        prompt_file = Path(opts.system_prompt_file)
        if prompt_file.is_file():
            argv += ["--append-system-prompt", prompt_file.read_text(encoding="utf-8") + scout_brief(opts)]
    for folder in opts.add_dirs:
        argv += ["--add-dir", str(folder)]
    if opts.settings_json:
        argv += ["--settings", opts.settings_json]
    if opts.mcp == "none":
        argv += ["--strict-mcp-config", "--mcp-config", EMPTY_MCP, "--setting-sources", "project"]
    elif opts.mcp != "inherit":
        raise ValueError(f"mcp: {opts.mcp!r} is not on the list (none, inherit)")
    if opts.tools is not None:
        argv += ["--tools", opts.tools]
    for folder in opts.plugin_dirs:
        argv += ["--plugin-dir", str(folder)]
    return argv


class _Stream:
    """What one stream-json stdout says."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.bad = False
        self.mismatch = False
        self.init: dict = {}
        self.result: dict | None = None
        self.last_text = ""
        self.tokens = 0
        self.compacted = False
        self.uses: dict = {}
        self.tool_results: list = []

    def line(self, text: str) -> None:
        text = text.strip()
        if not text or self.bad:
            return
        try:
            event = json.loads(text)
        except json.JSONDecodeError:
            self.bad = True
            return
        if not isinstance(event, dict):
            self.bad = True
            return
        self.event(event)

    def event(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "system":
            if event.get("subtype") == "init":
                self.init = event
                if event.get("session_id") != self.session_id:
                    self.mismatch = True
            elif event.get("subtype") == "compact_boundary":
                self.compacted = True
        elif kind == "assistant":
            self.assistant(event)
        elif kind == "user":
            self.user(event)
        elif kind == "result":
            self.result = event

    def assistant(self, event: dict) -> None:
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        content = message.get("content") if isinstance(message.get("content"), list) else []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                self.uses[block.get("id")] = block
        if event.get("parent_tool_use_id") is not None:
            return
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                self.last_text = block["text"]
        usage = message.get("usage")
        if isinstance(usage, dict):
            self.tokens = sum(int(usage.get(key) or 0) for key in
                              ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))

    def user(self, event: dict) -> None:
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        content = message.get("content")
        if not isinstance(content, list):
            return
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                use = self.uses.get(block.get("tool_use_id"), {})
                self.tool_results.append({**copy.deepcopy(block), "tool_name": use.get("name", ""),
                                          "tool_input": copy.deepcopy(use.get("input", {}))})

    def text(self) -> str:
        if self.result is not None and isinstance(self.result.get("result"), str):
            return self.result["result"]
        return self.last_text


def stream_turn(stream: "_Stream", code: int = 0, stderr_tail: str = "") -> Turn:
    """The Turn that a parsed stream says: ok only with a result event that is not an error and exit code 0."""
    if stream.bad:
        error = "stream not JSON"
    elif stream.mismatch:
        error = "session id mismatch"
    elif stream.result is None:
        error = "no result event" + (f": {stderr_tail}" if stderr_tail else "")
    elif stream.result.get("is_error") is not False:
        error = "result is_error: " + str(stream.result.get("result", ""))[:300]
    elif code != 0:
        error = f"exit code {code}" + (f": {stderr_tail}" if stderr_tail else "")
    else:
        error = ""
    return Turn(session_id=stream.session_id, ok=not error, text=stream.text(), tokens=stream.tokens,
                compacted=stream.compacted, error=error, tool_results=stream.tool_results, init=stream.init)


class ClaudeCliDriver(Driver):
    """Runs each turn with the installed `claude` CLI, headless."""

    def __init__(self, cfg: dict, claude: str = "claude") -> None:
        super().__init__(cfg)
        self.claude = claude

    def _run(self, session_id: str, cwd: Path, prompt: str, opts: SessionOpts, resume: bool,
             on_pid: Callable[[int], None]) -> Turn:
        argv = _stream_args(session_id, prompt, opts, resume, self.claude)
        stream = _Stream(session_id)
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as err:
            proc = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=err, text=True, start_new_session=True,
                                    env={**os.environ, **opts.env})
            on_pid(proc.pid)
            try:
                for line in proc.stdout:
                    stream.line(line)
            finally:
                proc.stdout.close()
                code = proc.wait()
            err.seek(0)
            stderr_tail = err.read()[-300:].strip()
        return stream_turn(stream, code, stderr_tail)


class FakeDriver(Driver):
    """Replays a script of Turns or callables(call) -> Turn. Records each call in `.calls`. Reports no pid."""

    def __init__(self, cfg: dict, script: Any = ()) -> None:
        super().__init__(cfg)
        self.script = list(script)
        self.calls: list[dict] = []
        self._calls_lock = threading.Lock()

    def _run(self, session_id: str, cwd: Path, prompt: str, opts: SessionOpts, resume: bool,
             on_pid: Callable[[int], None]) -> Turn:
        call = dict(self._local.call)
        with self._calls_lock:
            self.calls.append(call)
            entry = self.script.pop(0) if self.script else Turn(ok=True, text="ok")
        turn = entry(call) if callable(entry) else entry
        return replace(turn, session_id=session_id)


def turns() -> dict:
    """{turn_id: merged row}: the start row, its pid row and its end row folded in file order."""
    found, _bad = rows.read_rows(paths.turns())
    return rows.merged_turns(found)


def live_turns() -> list[dict]:
    """Merged turns with no end row."""
    return [row for row in turns().values() if "ended" not in row]


def last_turn(project: str) -> dict | None:
    """The merged row of the project's turn whose end row came last, else None."""
    merged = turns()
    found, _bad = rows.read_rows(paths.turns())
    last = None
    for row in found:
        turn_id = row.get("turn_id")
        if "ended" in row and merged.get(turn_id, {}).get("project") == project:
            last = merged[turn_id]
    return last


def end_turn(turn_id: str, ok: bool, tokens: int = 0, compacted: bool = False, error: str = "", **extra) -> None:
    """Append the end row of a turn. `extra` (a live turn's `cost_usd`, or a `purpose` that names what the turn
    turned out to carry) is merged in. A turn that failed on the Claude usage limit enters EV's pause (section 22):
    every kind of turn ends here, so none is missed."""
    rows.append(paths.turns(), {"turn_id": turn_id, "ended": rows.now(), "ok": bool(ok), "tokens": int(tokens),
                                "compacted": bool(compacted), "error": str(error or ""), **extra})
    if not ok:
        pause.note(error)


def kill_group(pid: int) -> None:
    """SIGTERM to the process group of pid, up to 3 s, then SIGKILL. A missing group is fine.
    Never pid <= 1, never the caller's own group."""
    if not isinstance(pid, int) or pid <= 1:
        return
    try:
        group = os.getpgid(pid) or pid
    except (ProcessLookupError, PermissionError):
        return
    if group <= 1 or group == os.getpgrp():
        return
    try:
        os.killpg(group, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.monotonic() + KILL_WAIT_SECONDS
    while time.monotonic() < deadline:
        try:
            os.killpg(group, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.05)
    try:
        os.killpg(group, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _hook(command: str) -> list:
    return [{"type": "command", "command": command}]


def _pi_env(project_row: dict) -> dict:
    """The env of a PI or talk session: the project, its token, the state dir, and EV's bin first on PATH."""
    return {"EV_PROJECT": project_row["id"], "EV_TOKEN": str(project_row.get("token", "")),
            "EV_HOME": str(paths.home()), "PATH": str(ev.root() / "bin") + os.pathsep + os.environ.get("PATH", "")}


def _plugin_dirs(cfg: dict) -> tuple:
    """The folders of the configured plugins, for --plugin-dir."""
    return tuple(str(folder) for _entry, folder in config.plugin_dirs(cfg))


def pi_opts(cfg: dict, project_row: dict) -> SessionOpts:
    """The fixed PI option set: no MCP, project settings only, allow and deny lists, guard and PreCompact hooks."""
    project = project_row["id"]
    handoff = paths.handoff_dir(project)
    handoff.mkdir(parents=True, exist_ok=True)
    bin_dir = ev.root() / "bin"
    keep = _hook("echo " + shlex.quote(PRECOMPACT_TEXT))
    settings = {"hooks": {
        "PreToolUse": [{"matcher": "Bash", "hooks": _hook(shlex.quote(str(bin_dir / "ev")) + " pi guard")}],
        "PreCompact": [{"matcher": "auto", "hooks": keep}, {"matcher": "manual", "hooks": copy.deepcopy(keep)}],
    }}
    return SessionOpts(model=cfg.get("model", ""), permission_mode=cfg.get("pi_permission_mode", "dontAsk"),
                       allowed_tools=tuple(cfg.get("pi_allowed_tools", ())),
                       disallowed_tools=tuple(cfg.get("pi_disallowed_tools", ())),
                       system_prompt_file=str(ev.root() / "ev" / "prompts" / "pi.md"), scout_brief=True,
                       add_dirs=(str(handoff),),
                       settings_json=json.dumps(settings), mcp="none", env=_pi_env(project_row),
                       plugin_dirs=_plugin_dirs(cfg), live=True)


TALK_TOOLS = "Read,Glob,Grep,Skill,Bash,Agent"
TALK_COMMANDS = ("begin", "answer", "collaborator", "skip")


def talk_opts(cfg: dict, project_row: dict) -> SessionOpts:
    """The fixed talk option set, before a project starts: the built-in tools are only Read, Glob, Grep, Skill
    (a skill still has only these tools), Agent (the one scope subagent, in the foreground: a talk turn is not a
    live session; design 3.4, S1) and Bash; Bash is allowed only for `ev pi begin|answer|collaborator|skip`, and
    the guard hook in talk mode refuses every other command (a repo's own allow rules cannot widen it). No Edit,
    no Write, no MCP, no web. The session runs in the project's `talk_repo` and may read the other configured
    repos (`--add-dir`). The system prompt is talk.md plus the scout's brief."""
    bin_dir = ev.root() / "bin"
    here = str(Path(project_row.get("talk_repo", "")).resolve())
    others = tuple(str(Path(r).resolve()) for r in cfg.get("repos", [])
                   if isinstance(r, str) and r and str(Path(r).resolve()) != here)
    settings = {"hooks": {"PreToolUse": [
        {"matcher": "*", "hooks": _hook(shlex.quote(str(bin_dir / "ev")) + " pi guard --talk")}]}}
    allowed = ("Read", "Glob", "Grep", "Skill", "Agent") + tuple(f"Bash(ev pi {name}*)" for name in TALK_COMMANDS)
    return SessionOpts(model=cfg.get("model", ""), permission_mode="dontAsk", allowed_tools=allowed,
                       disallowed_tools=("Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch"),
                       system_prompt_file=str(ev.root() / "ev" / "prompts" / "talk.md"), scout_brief=True,
                       add_dirs=others,
                       settings_json=json.dumps(settings), mcp="none", env=_pi_env(project_row), tools=TALK_TOOLS,
                       plugin_dirs=_plugin_dirs(cfg))


def proxy_opts(cfg: dict) -> SessionOpts:
    """The fixed proxy option set: the Read tool only, on the decision skill's folder; no MCP."""
    add_dirs: tuple = ()
    allowed: tuple = ()
    skill = cfg.get("decision_skill", "")
    if skill:
        path = Path(skill).expanduser().resolve()
        folder = path if path.is_dir() else path.parent
        add_dirs = (str(folder),)
        # A bare `Read` rule lets the CLI read any path (measured). `//` starts an absolute path in a rule.
        allowed = (f"Read(/{folder}/**)",)
    return SessionOpts(model=cfg.get("model", ""), permission_mode="dontAsk", allowed_tools=allowed,
                       add_dirs=add_dirs, mcp="none", tools="Read")


def slack_lock(tools: tuple, channel: str) -> str:
    """The settings JSON of a Slack one-shot session: a PreToolUse hook on every tool, `ev pi guard
    --slack-channel <channel> --slack-tool <tool>...`, that refuses any tool but these and any channel but the
    gate's (owner ruling 2026-12-03, review call 4). The session inherits the owner's settings and MCP servers,
    so an allow rule added there later cannot widen it."""
    words = [str(ev.root() / "bin" / "ev"), "pi", "guard", "--slack-channel", str(channel or "")]
    for tool in tools:
        words += ["--slack-tool", str(tool)]
    command = " ".join(shlex.quote(word) for word in words)
    return json.dumps({"hooks": {"PreToolUse": [{"matcher": "*", "hooks": _hook(command)}]}})


def slack_read_opts(cfg: dict, channel: str) -> SessionOpts:
    """The fixed Slack read set: no built-in tools, only the connector's read tools, only on the gate's
    channel (the lock hook); never the send tool."""
    slack = cfg.get("slack", {})
    read_tools = tuple(slack.get("read_tools", ()))
    send = slack.get("send_tool", "")
    if send and send in read_tools:
        raise ValueError(f"slack.read_tools: holds the send tool {send!r}; the read set never sends")
    # The connector needs the owner's settings (measured: project-only settings drop it), so an allow rule in
    # those settings could add the send tool. A deny rule wins over any allow rule; the lock hook refuses the rest.
    return SessionOpts(model=cfg.get("model", ""), permission_mode="dontAsk", allowed_tools=read_tools,
                       disallowed_tools=(send,) if send else (), mcp="inherit", tools="",
                       settings_json=slack_lock(read_tools, channel))


def slack_post_opts(cfg: dict, channel: str) -> SessionOpts:
    """The fixed Slack post set: no built-in tools, only the connector's send tool, only on the gate's channel
    (the lock hook)."""
    send = cfg.get("slack", {}).get("send_tool", "")
    if not isinstance(send, str) or not send.strip():
        raise ValueError("slack.send_tool: empty; the post set holds only the send tool")
    return SessionOpts(model=cfg.get("model", ""), permission_mode="dontAsk", allowed_tools=(send,),
                       mcp="inherit", tools="", settings_json=slack_lock((send,), channel))


DESK_TOOLS = "Read,Glob,Grep,Bash"
# The tools a locked read-only session (the front desk, the checkpoint review) never has.
READ_ONLY_DISALLOWED = ("Edit", "Write", "NotebookEdit", "Agent", "WebFetch", "WebSearch", "Skill")
DESK_COMMANDS = ("forward", "compact", "collaborator", "skip")


def in_desk(cwd) -> bool:
    """True when `cwd` is a front desk's own folder under the state dir (`desk/<project>`): the one place outside
    the configured repos where a session may run; it holds only EV's snapshot of the project's records."""
    try:
        target = Path(cwd).resolve()
        root = (paths.home() / "desk").resolve()
    except (OSError, ValueError):
        return False
    return target.parent == root and target.name != ""


def desk_opts(cfg: dict, project_row: dict, folder: str = "") -> SessionOpts:
    """The fixed front-desk set (owner ruling 2026-12-03: "One front desk per PI"): Read, Glob, Grep, and Bash only
    for `ev desk forward|compact`; a guard hook on every tool (`ev pi guard --desk <project>`) allows paths only in
    the desk folder (the snapshot of EV's records) and the project's experiment folder, and refuses blocked parts;
    no Edit, Write, Agent, web, MCP or skill. Model `front_desk_model`. The env names the project and the desk's
    own token, never the PI's."""
    project = project_row["id"]
    bin_dir = ev.root() / "bin"
    settings = {"hooks": {"PreToolUse": [
        {"matcher": "*", "hooks": _hook(shlex.quote(str(bin_dir / "ev")) + " pi guard --desk " + shlex.quote(project))}]}}
    allowed = ("Read", "Glob", "Grep") + tuple(f"Bash(ev desk {name}*)" for name in DESK_COMMANDS)
    env = {"EV_PROJECT": project, "EV_DESK_TOKEN": str(project_row.get("desk_token", "")), "EV_HOME": str(paths.home()),
           "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")}
    return SessionOpts(model=cfg.get("front_desk_model", "sonnet"), permission_mode="dontAsk", allowed_tools=allowed,
                       disallowed_tools=READ_ONLY_DISALLOWED,
                       system_prompt_file=str(ev.root() / "ev" / "prompts" / "desk.md"),
                       add_dirs=(folder,) if folder else (), settings_json=json.dumps(settings), mcp="none", env=env,
                       tools=DESK_TOOLS)


CHECKPOINT_TOOLS = "Read,Glob,Grep"


def checkpoint_opts(cfg: dict, roots, ask_id: str) -> SessionOpts:
    """The fixed checkpoint review set (design section 5.3, 10.1): Read, Glob and Grep only, on its roots (the
    project's experiment folder and the ask's snapshot folder); a guard hook on every tool (`ev pi guard
    --checkpoint <ask_id>`) allows paths only in those roots and refuses blocked parts; no Bash, Edit, Write, Agent,
    web, MCP or skill. Model `checkpoint_model`. The frozen prompt is the turn's prompt, so no system prompt file."""
    bin_dir = ev.root() / "bin"
    command = shlex.quote(str(bin_dir / "ev")) + " pi guard --checkpoint " + shlex.quote(str(ask_id))
    settings = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": _hook(command)}]}}
    return SessionOpts(model=cfg.get("checkpoint_model", "opus"), permission_mode="dontAsk",
                       allowed_tools=("Read", "Glob", "Grep"), disallowed_tools=READ_ONLY_DISALLOWED + ("Bash",),
                       add_dirs=tuple(str(r) for r in roots if r), settings_json=json.dumps(settings), mcp="none",
                       env={"EV_HOME": str(paths.home())}, tools=CHECKPOINT_TOOLS)


def probe_opts(cfg: dict) -> SessionOpts:
    """The init probe set (`ev init` learns the Slack connector): no built-in tools, the owner's MCP servers."""
    return SessionOpts(model=cfg.get("model", ""), mcp="inherit", tools="")


def is_turn_process(pid: int) -> bool:
    """True when this pid is alive, leads its own process group (a turn is started in a new session) and its
    command line runs `claude`. A recorded pid can be reused by another program after a crash or a reboot:
    nothing is killed unless this holds."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
        return False
    try:
        if os.getpgid(pid) != pid:
            return False
        done = subprocess.run(["ps", "-p", str(pid), "-o", "command="], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(re.search(r"(^|[\s/])claude(\s|$)", done.stdout.strip()))
