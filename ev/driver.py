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
from ev import config, paths, rows

TESTED_CLI = "2.1.335"
KILL_WAIT_SECONDS = 3
PRECOMPACT_TEXT = "Keep the hand-off path and the next action."
EMPTY_MCP = '{"mcpServers":{}}'


@dataclass
class SessionOpts:
    """The options of one session. `tools`: None = the CLI default set, "" = no built-in tools."""
    model: str = ""
    permission_mode: str = "dontAsk"
    allowed_tools: tuple = ()
    disallowed_tools: tuple = ()
    system_prompt_file: str = ""
    add_dirs: tuple = ()
    settings_json: str = ""
    mcp: str = "none"
    env: dict = field(default_factory=dict)
    tools: str | None = None
    plugin_dirs: tuple = ()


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
        if kind != "one_shot" and config.repo_of(self.cfg, cwd) is None:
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
            "--output-format", "stream-json", "--verbose", "--permission-mode", opts.permission_mode]
    if opts.model:
        argv += ["--model", opts.model]
    if opts.allowed_tools:
        argv += ["--allowedTools", ",".join(opts.allowed_tools)]
    if opts.disallowed_tools:
        argv += ["--disallowedTools", *opts.disallowed_tools]
    if opts.system_prompt_file:
        prompt_file = Path(opts.system_prompt_file)
        if prompt_file.is_file():
            argv += ["--append-system-prompt", prompt_file.read_text(encoding="utf-8")]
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
        return Turn(session_id=session_id, ok=not error, text=stream.text(), tokens=stream.tokens,
                    compacted=stream.compacted, error=error, tool_results=stream.tool_results,
                    init=stream.init)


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
    merged: dict = {}
    for row in found:
        turn_id = row.get("turn_id")
        if not turn_id:
            continue
        merged.setdefault(turn_id, {}).update(row)
    return merged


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


def end_turn(turn_id: str, ok: bool, tokens: int = 0, compacted: bool = False, error: str = "") -> None:
    """Append the end row of a turn."""
    rows.append(paths.turns(), {"turn_id": turn_id, "ended": rows.now(), "ok": bool(ok), "tokens": int(tokens),
                                "compacted": bool(compacted), "error": str(error or "")})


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
    env = {"EV_PROJECT": project, "EV_TOKEN": str(project_row.get("token", "")), "EV_HOME": str(paths.home()),
           "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")}
    return SessionOpts(model=cfg.get("model", ""), permission_mode=cfg.get("pi_permission_mode", "dontAsk"),
                       allowed_tools=tuple(cfg.get("pi_allowed_tools", ())),
                       disallowed_tools=tuple(cfg.get("pi_disallowed_tools", ())),
                       system_prompt_file=str(ev.root() / "ev" / "prompts" / "pi.md"), add_dirs=(str(handoff),),
                       settings_json=json.dumps(settings), mcp="none", env=env,
                       plugin_dirs=tuple(str(folder) for _entry, folder in config.plugin_dirs(cfg)))


TALK_TOOLS = "Read,Glob,Grep,Skill,Bash"
TALK_COMMANDS = ("begin", "answer")


def talk_opts(cfg: dict, project_row: dict) -> SessionOpts:
    """The fixed talk option set, before a project starts: the built-in tools are only Read, Glob, Grep, Skill
    (a skill still has only these tools) and Bash; Bash is allowed only for `ev pi begin|answer`, and the guard hook in talk mode refuses every other
    command (a repo's own allow rules cannot widen it). No Edit, no Write, no MCP, no web. The session runs in
    the project's `talk_repo` and may read the other configured repos (`--add-dir`)."""
    project = project_row["id"]
    bin_dir = ev.root() / "bin"
    here = str(Path(project_row.get("talk_repo", "")).resolve())
    others = tuple(str(Path(r).resolve()) for r in cfg.get("repos", [])
                   if isinstance(r, str) and r and str(Path(r).resolve()) != here)
    settings = {"hooks": {"PreToolUse": [
        {"matcher": "*", "hooks": _hook(shlex.quote(str(bin_dir / "ev")) + " pi guard --talk")}]}}
    env = {"EV_PROJECT": project, "EV_TOKEN": str(project_row.get("token", "")), "EV_HOME": str(paths.home()),
           "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")}
    allowed = ("Read", "Glob", "Grep", "Skill") + tuple(f"Bash(ev pi {name}*)" for name in TALK_COMMANDS)
    return SessionOpts(model=cfg.get("model", ""), permission_mode="dontAsk", allowed_tools=allowed,
                       disallowed_tools=("Edit", "Write", "NotebookEdit", "Agent", "WebFetch", "WebSearch"),
                       system_prompt_file=str(ev.root() / "ev" / "prompts" / "talk.md"), add_dirs=others,
                       settings_json=json.dumps(settings), mcp="none", env=env, tools=TALK_TOOLS,
                       plugin_dirs=tuple(str(folder) for _entry, folder in config.plugin_dirs(cfg)))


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


def slack_read_opts(cfg: dict) -> SessionOpts:
    """The fixed Slack read set: no built-in tools, only the connector's read tools; never the send tool."""
    slack = cfg.get("slack", {})
    read_tools = tuple(slack.get("read_tools", ()))
    send = slack.get("send_tool", "")
    if send and send in read_tools:
        raise ValueError(f"slack.read_tools: holds the send tool {send!r}; the read set never sends")
    # The connector needs the owner's settings (measured: project-only settings drop it), so an allow rule in
    # those settings could add the send tool. A deny rule wins over any allow rule.
    return SessionOpts(model=cfg.get("model", ""), permission_mode="dontAsk", allowed_tools=read_tools,
                       disallowed_tools=(send,) if send else (), mcp="inherit", tools="")


def slack_post_opts(cfg: dict) -> SessionOpts:
    """The fixed Slack post set: no built-in tools, only the connector's send tool."""
    send = cfg.get("slack", {}).get("send_tool", "")
    if not isinstance(send, str) or not send.strip():
        raise ValueError("slack.send_tool: empty; the post set holds only the send tool")
    return SessionOpts(model=cfg.get("model", ""), permission_mode="dontAsk", allowed_tools=(send,),
                       mcp="inherit", tools="")


def records_opts(cfg: dict) -> SessionOpts:
    """The fixed records-helper set: no tools at all (no built-in tool, no allow rule), no MCP, project
    settings only. Its whole input is the prompt; it can read no file and send nothing."""
    return SessionOpts(model=cfg.get("model", ""), permission_mode="dontAsk", mcp="none", tools="")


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
