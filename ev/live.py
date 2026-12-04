"""One long-lived `claude` process per PI session, so that the owner's messages reach a busy PI.

Owner (2026-12-03, verbatim): "PIs should be able to answer Slack in between turns as long as they are idle, such
as when waiting for subagents". Measured with CLI 2.1.336 (docs/e2e.md, the spike of 2026-12-03):
`claude -p --input-format stream-json --output-format stream-json --verbose --replay-user-messages` with stdin
kept open takes one JSON user line at a time; a line sent while a turn runs is taken in at the next tool round; a
line sent while idle starts a new turn; each turn starts with `system/init` and ends with one `result`; the CLI
starts a turn by itself when a background subagent finishes; `total_cost_usd` is a running total of the process;
each line taken in is echoed once as a user event with `isReplay: true` (in the order sent; a slash command such
as `/compact` is echoed with other text); closing stdin ends the process after the turn and the background agents.

LiveDriver   a ClaudeCliDriver. `start` and `send` with `opts.live` (the PI option set) go to the project's live
             session; every other call is a per-turn process as before. It keeps the driver's promises in its own
             path: the cwd check, the session lock (held for the life of the process), the agent_sessions row before
             a new session starts, one start row and one end row per turn, the turn limit.
             `send` writes one line and waits for the result of the turn that took it in. `steer` writes a line
             and does not wait (owner chat while the PI is busy; a forwarded steer). A process is opened on demand
             (`--resume` when the session is known) and closed when its options change, at `close`, at the turn
             limit, and when `after_turn` says so (the budget is spent).
LiveSession  the process: a reader thread splits the stream into turns. `system/init` opens a turn row (its purpose
             is that of the oldest line not yet taken in, or `wake` when the CLI started it); a replayed user event
             marks the oldest pending line delivered; `result` closes the turn row with `cost_usd` (the difference
             of the running totals) and ends the waiters of the lines it took in. EOF ends any open turn
             `ok: false` and every waiter.
"""
import collections
import fcntl
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Callable

from ev import config, pause, paths, rows
from ev.driver import ClaudeCliDriver, SessionOpts, Turn, _refused, _Stream, end_turn, kill_group, option_args, \
    stream_turn

# How long a closing process may take to finish its turn and its background agents before it is killed.
CLOSE_WAIT_SECONDS = 120
WAKE = "wake"
log = logging.getLogger("ev.live")


def live_args(claude: str, session_id: str, opts: SessionOpts, resume: bool) -> list[str]:
    """The argv of a live process: stream-json in and out, the user lines echoed, the session's options."""
    return [claude, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--replay-user-messages", "--resume" if resume else "--session-id", session_id, *option_args(opts)]


def _key(cwd: Path, opts: SessionOpts) -> str:
    """What fixes a process: its folder and its options. A change needs a close and a resume."""
    return json.dumps([str(cwd), option_args(opts), sorted(opts.env.items())])


class Line:
    """One user line written to a live process."""

    def __init__(self, text: str, purpose: str, kind: str, keys: tuple = (), on_delivered: Callable | None = None,
                 on_finish: Callable | None = None) -> None:
        self.text, self.purpose, self.kind, self.keys = text, purpose, kind, tuple(keys)
        self.on_delivered, self.on_finish = on_delivered, on_finish
        self.opened = False  # the line started its turn (it was the oldest pending line at `system/init`)
        self.turn: Turn | None = None
        self.done = threading.Event()

    def delivered(self) -> None:
        if self.on_delivered is not None:
            try:
                self.on_delivered()
            except Exception:
                log.exception("live: delivered hook of %s failed", self.purpose)

    def finish(self, turn: Turn) -> None:
        self.turn = turn
        self.done.set()
        if self.on_finish is not None:
            try:
                self.on_finish(turn, self.opened)
            except Exception:
                log.exception("live: finish hook of %s failed", self.purpose)


class LiveSession:
    """One `claude` process of one project's session."""

    def __init__(self, driver: "LiveDriver", project: str, session_id: str, cwd: Path, opts: SessionOpts,
                 resume: bool) -> None:
        self.driver, self.project, self.session_id, self.cwd, self.opts = driver, project, session_id, cwd, opts
        self.key = _key(cwd, opts)
        self.lock = threading.RLock()
        self.pending: collections.deque[Line] = collections.deque()
        self.keys: set[str] = set()
        self.turn: dict | None = None
        self.total: float | None = None
        self.dead = False
        self.closing = False
        self.timed_out = False
        self.handle = open(paths.session_lock(session_id), "a")
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.handle.close()
            raise
        if not resume:
            rows.append(paths.agent_sessions(), {"session_id": session_id, "project": project, "purpose": "live",
                                                 "at": rows.now()})
        self.err = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
        try:
            self.proc = subprocess.Popen(live_args(driver.claude, session_id, opts, resume), cwd=str(cwd),
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err, text=True,
                                         start_new_session=True, env={**os.environ, **opts.env})
        except Exception:
            self.handle.close()
            self.err.close()
            raise
        rows.write_json(paths.live_record(project), {"pid": self.proc.pid, "session_id": session_id,
                                                     "at": rows.now()})
        self.timer: threading.Timer | None = None
        self.reader = threading.Thread(target=self._read, name=f"ev-live-{project}", daemon=True)
        self.reader.start()

    # writing

    def submit(self, line: Line) -> bool:
        """Write the line to stdin. False when the process is gone or closing (nothing was written)."""
        with self.lock:
            if self.dead or self.closing:
                return False
            try:
                self.proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": line.text}})
                                      + "\n")
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                log.error("live %s: the process does not take lines any more", self.project)
                return False
            self.pending.append(line)
            self.keys.update(line.keys)
            return True

    def waiting(self) -> bool:
        """True when a line that waits for its result (a turn line) is not finished."""
        with self.lock:
            return any(line.kind == "turn" for line in self.pending) or bool(
                self.turn and any(line.kind == "turn" for line in self.turn["lines"]))

    def close(self, wait: float | None = None) -> None:
        """Close stdin: the CLI ends the turn and lets its background agents finish, then exits. With `wait`, wait
        up to that many seconds, then kill the process group."""
        with self.lock:
            self.closing = True
            try:
                self.proc.stdin.close()
            except (OSError, ValueError):
                pass
        if wait is not None:
            self.reader.join(wait)
            if self.reader.is_alive():
                log.error("live %s: the process did not end in %ss after its stdin closed; killed", self.project,
                          wait)
                kill_group(self.proc.pid)
                self.reader.join(KILL_JOIN_SECONDS)

    # reading

    def _open_turn(self) -> dict:
        purpose = self.pending[0].purpose if self.pending else WAKE
        if self.pending:
            self.pending[0].opened = True
        turn = {"turn_id": uuid.uuid4().hex, "purpose": purpose, "lines": [], "stream": _Stream(self.session_id)}
        rows.append(paths.turns(), {"turn_id": turn["turn_id"], "project": self.project,
                                    "session_id": self.session_id, "purpose": purpose, "pid": self.proc.pid,
                                    "started": rows.now()})
        self.timer = threading.Timer(float(self.driver.cfg.get("turn_limit_seconds", 3600)), self._over_limit)
        self.timer.daemon = True
        self.timer.start()
        self.turn = turn
        return turn

    def _over_limit(self) -> None:
        log.error("live %s: a turn passed turn_limit_seconds; stdin closed, killed after %ss", self.project,
                  CLOSE_WAIT_SECONDS)
        self.timed_out = True
        self.close()
        killer = threading.Timer(CLOSE_WAIT_SECONDS, lambda: (not self.dead) and kill_group(self.proc.pid))
        killer.daemon = True
        killer.start()

    def _close_turn(self, error: str = "", result: dict | None = None) -> None:
        turn = self.turn
        if turn is None:
            return
        self.turn = None
        if self.timer is not None:
            self.timer.cancel()
        stream = turn["stream"]
        if result is not None:
            stream.result = result
        done = stream_turn(stream)
        if error:
            done = replace(done, ok=False, error=error)
        extra = {}
        total = result.get("total_cost_usd") if isinstance(result, dict) else None
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            extra["cost_usd"] = round(max(0.0, total - (self.total or 0.0)), 6)
            self.total = float(total)
        carried = next((line.purpose for line in turn["lines"] if line.kind == "turn"), "")
        if turn["purpose"] == WAKE and carried:
            extra["purpose"] = carried
        end_turn(turn["turn_id"], done.ok, done.tokens, done.compacted, done.error, **extra)
        done = replace(done, session_id=self.session_id, turn_id=turn["turn_id"])
        for line in turn["lines"]:
            line.finish(done)
        if result is not None and self.driver.after_turn is not None and not self.closing:
            try:
                if self.driver.after_turn(self.project, done):
                    log.warning("live %s: closed after a turn (after_turn said so)", self.project)
                    self.close()
            except Exception:
                log.exception("live %s: after_turn failed", self.project)

    def _event(self, event: dict) -> None:
        kind = event.get("type")
        with self.lock:
            if kind == "system" and event.get("subtype") == "init":
                if self.turn is None:
                    self._open_turn()
                self.turn["stream"].event(event)
                return
            if kind == "user" and event.get("isReplay") is True and event.get("parent_tool_use_id") is None:
                turn = self.turn or self._open_turn()
                if self.pending:
                    line = self.pending.popleft()
                    turn["lines"].append(line)
                    line.delivered()
                    if line.kind == "turn" and self.driver.delivered_hook is not None:
                        try:
                            self.driver.delivered_hook(self.project, line.purpose)
                        except Exception:
                            log.exception("live %s: delivered hook failed", self.project)
                return
            if kind == "result":
                if self.turn is None:
                    self._open_turn()
                self._close_turn(result=event)
                return
            if self.turn is not None:
                self.turn["stream"].event(event)

    def _read(self) -> None:
        try:
            for raw in self.proc.stdout:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    event = json.loads(raw)
                except ValueError:
                    event = None
                if not isinstance(event, dict):
                    with self.lock:
                        if self.turn is not None:
                            self.turn["stream"].bad = True
                    continue
                try:
                    self._event(event)
                except Exception:
                    log.exception("live %s: event not handled", self.project)
        finally:
            self._ended()

    def _ended(self) -> None:
        code = self.proc.wait()
        for stream in (self.proc.stdout, self.proc.stdin):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        try:
            self.err.seek(0)
            tail = self.err.read()[-300:].strip()
        except (OSError, ValueError):
            tail = ""
        with self.lock:
            self.dead = True
            why = "turn limit" if self.timed_out else f"process ended (exit {code})" + (f": {tail}" if tail else "")
            if self.turn is not None:
                self._close_turn(error=why)
            failed = Turn(ok=False, session_id=self.session_id, error=why)
            while self.pending:
                self.pending.popleft().finish(failed)
        try:
            self.handle.close()
            self.err.close()
        except OSError:
            pass
        try:
            record = rows.read_json(paths.live_record(self.project), {})
            if isinstance(record, dict) and record.get("pid") == self.proc.pid:
                paths.live_record(self.project).unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
        self.driver._forget(self)
        if code != 0 and not self.closing:
            log.error("live %s: the process ended with exit code %s", self.project, code)


KILL_JOIN_SECONDS = 5


class LiveDriver(ClaudeCliDriver):
    """A ClaudeCliDriver whose PI turns go to one live process per project (see the module text)."""

    def __init__(self, cfg: dict, claude: str = "claude") -> None:
        super().__init__(cfg, claude)
        self._sessions: dict[tuple[str, str], LiveSession] = {}
        self._lock = threading.Lock()
        # Set by the runner: after_turn(project, turn) -> True closes the session (the budget is spent);
        # delivered_hook(project, purpose) is called when a turn line is taken in.
        self.after_turn: Callable | None = None
        self.delivered_hook: Callable | None = None

    def _name(self, project: str) -> tuple[str, str]:
        return str(paths.home()), project

    def session(self, project: str) -> LiveSession | None:
        with self._lock:
            found = self._sessions.get(self._name(project))
        return found if found is not None and not found.dead else None

    def alive(self, project: str) -> bool:
        return self.session(project) is not None

    def _forget(self, session: LiveSession) -> None:
        with self._lock:
            name = self._name(session.project)
            if self._sessions.get(name) is session:
                del self._sessions[name]

    def _open(self, project: str, session_id: str, cwd: Path, opts: SessionOpts, resume: bool) -> LiveSession:
        """The project's live session for this session id and these options; a session with others is closed
        first (waiting for it), then a new process starts (`--resume` when `resume`)."""
        found = self.session(project)
        if found is not None and (found.session_id != session_id or found.key != _key(cwd, opts)):
            log.info("live %s: options or session changed; the process is closed and resumed", project)
            found.close(CLOSE_WAIT_SECONDS)
            found = None
        if found is None:
            found = LiveSession(self, project, session_id, cwd, opts, resume)
            with self._lock:
                self._sessions[self._name(project)] = found
        return found

    def start(self, project: str, session_id: str, cwd: Path, prompt: str, purpose: str, opts: SessionOpts) -> Turn:
        if not opts.live:
            return super().start(project, session_id, cwd, prompt, purpose, opts)
        return self._live(project, session_id, cwd, prompt, purpose, opts, resume=False)

    def send(self, project: str, session_id: str, cwd: Path, prompt: str, purpose: str, opts: SessionOpts) -> Turn:
        if not opts.live:
            return super().send(project, session_id, cwd, prompt, purpose, opts)
        return self._live(project, session_id, cwd, prompt, purpose, opts, resume=True)

    def _live(self, project: str, session_id: str, cwd: Path, prompt: str, purpose: str, opts: SessionOpts,
              resume: bool) -> Turn:
        """Write one turn line to the project's live session and wait for the result of the turn that took it in.
        Refused (no row): a cwd outside the configured repos, a session lock held elsewhere, a turn line that
        still waits, and every turn while EV is paused on the Claude limit (section 22)."""
        if pause.current() is not None:
            return _refused(session_id, pause.REFUSED)
        if config.repo_of(self.cfg, cwd) is None:
            return _refused(session_id, f"cwd: {cwd} is not inside a configured repo")
        try:
            paths.safe_name(session_id, "session_id")
            paths.ensure()
            session = self._open(project, session_id, Path(cwd), opts, resume)
        except BlockingIOError:
            return _refused(session_id, "session busy")
        except ValueError as error:
            return _refused(session_id, str(error))
        except OSError as error:
            return Turn(session_id=session_id, ok=False, error=f"{type(error).__name__}: {error}")
        if session.waiting():
            return _refused(session_id, "session busy")
        line = Line(prompt, purpose, "turn")
        if not session.submit(line):
            return Turn(session_id=session_id, ok=False, error="the live process does not take lines")
        limit = float(self.cfg.get("turn_limit_seconds", 3600)) + CLOSE_WAIT_SECONDS + 30
        if not line.done.wait(limit):
            return Turn(session_id=session_id, ok=False, error="no result from the live process")
        return line.turn

    def steer(self, project: str, keys: tuple, prompt: str, purpose: str, on_delivered: Callable | None = None,
              on_finish: Callable | None = None) -> bool:
        """Write a line to the project's live session without waiting: it reaches the agent at its next tool
        round, or starts a turn when it is idle. `on_finish(turn, opened)` runs when the turn that took it in ends
        (`opened`: the line started that turn). False when there is no live session, it is closing, or a line with
        one of these keys was already written to this process, or EV is paused on the Claude limit."""
        session = self.session(project)
        if session is None or session.closing or pause.current() is not None:
            return False
        with session.lock:
            if any(key in session.keys for key in keys):
                return False
            return session.submit(Line(prompt, purpose, "steer", keys, on_delivered, on_finish))

    def steered(self, project: str, key: str) -> bool:
        """True when a line with this key was written to the project's live process."""
        session = self.session(project)
        return session is not None and key in session.keys

    def close(self, project: str, wait: float | None = None) -> bool:
        """Close the project's live session (see LiveSession.close). False when it has none."""
        session = self.session(project)
        if session is None:
            return False
        session.close(wait)
        return True

    def close_all(self, wait: float = CLOSE_WAIT_SECONDS) -> None:
        """Close every live session and wait for each (in parallel) up to `wait`, then kill what is left."""
        with self._lock:
            found = list(self._sessions.values())
        for session in found:
            session.close()
        deadline = time.monotonic() + wait
        for session in found:
            session.reader.join(max(0.0, deadline - time.monotonic()))
            if session.reader.is_alive():
                log.error("live %s: not ended after %ss; killed", session.project, wait)
                kill_group(session.proc.pid)
                session.reader.join(KILL_JOIN_SECONDS)


def leftover() -> list[dict]:
    """The live process records left by a runner that is gone: [{project, pid, session_id}]."""
    out = []
    for path in paths.live_records():
        try:
            record = rows.read_json(path, {})
        except ValueError:
            record = {}
        project = path.stem[len("live-"):]
        out.append({"project": project, "pid": record.get("pid") if isinstance(record, dict) else 0,
                    "session_id": record.get("session_id", "") if isinstance(record, dict) else "", "path": path})
    return out


__all__ = ["CLOSE_WAIT_SECONDS", "LiveDriver", "LiveSession", "WAKE", "leftover", "live_args"]
