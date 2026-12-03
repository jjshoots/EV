#!/usr/bin/env python3
"""A fake `claude` for the live-session tests: stream-json in, stream-json out, like CLI 2.1.336 (docs/e2e.md).

Each stdin line is one user message. A message while idle starts a turn: `system/init`, its replay (`isReplay`),
the work, one assistant text and one `result` with a running `total_cost_usd` (+0.01 a turn). Words in the text:
  WORK<n>   n tool rounds of 0.1 s; a message that comes in meanwhile is replayed after the next tool result
  WAKE      after the result, a turn the "CLI" starts by itself (a background agent finished), 0.3 s later
  DIE       the process exits 3 right after the replay
  HANG      the turn never ends (for the turn limit)
  /compact  a `compact_boundary` event; the replay text is `<local-command-stdout>Compacted </local-command-stdout>`
Closing stdin ends the process after the current turn and any wake turn, exit 0. Env FAKE_CLAUDE_LOG names a
JSONL file that gets the argv and each line read.
"""
import json
import os
import queue
import re
import sys
import threading
import time

LOG = os.environ.get("FAKE_CLAUDE_LOG", "")
args = sys.argv[1:]
session = next((args[i + 1] for i, a in enumerate(args) if a in ("--session-id", "--resume") and i + 1 < len(args)),
               "")
lines: "queue.Queue" = queue.Queue()
total = [0.0]
out_lock = threading.Lock()


def note(data: dict) -> None:
    if LOG:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(data) + "\n")


def emit(event: dict) -> None:
    with out_lock:
        sys.stdout.write(json.dumps({**event, "session_id": session}) + "\n")
        sys.stdout.flush()


def replay(text: str) -> None:
    shown = "<local-command-stdout>Compacted </local-command-stdout>" if text.startswith("/compact") else text
    emit({"type": "user", "isReplay": True, "parent_tool_use_id": None,
          "message": {"role": "user", "content": shown}})


def result(text: str, origin: dict | None = None) -> None:
    total[0] = round(total[0] + 0.01, 6)
    emit({"type": "assistant", "parent_tool_use_id": None,
          "message": {"content": [{"type": "text", "text": text}],
                      "usage": {"input_tokens": 100, "cache_read_input_tokens": 900}}})
    event = {"type": "result", "subtype": "success", "is_error": False, "result": text,
             "total_cost_usd": total[0], "num_turns": 1}
    if origin:
        event["origin"] = origin
    emit(event)


def read_stdin() -> None:
    for raw in sys.stdin:
        raw = raw.strip()
        if raw:
            note({"line": json.loads(raw)})
            lines.put(json.loads(raw)["message"]["content"])
    lines.put(None)


def turn(text: str) -> bool:
    """One turn started by `text`. False when the process must exit."""
    emit({"type": "system", "subtype": "init", "model": "fake"})
    if text.startswith("/compact"):
        emit({"type": "system", "subtype": "compact_boundary", "compact_metadata": {"trigger": "manual"}})
    replay(text)
    if "DIE" in text:
        os._exit(3)
    if "HANG" in text:
        while True:
            time.sleep(1)
    hit = re.search(r"WORK(\d+)", text)
    taken = []
    for n in range(int(hit.group(1)) if hit else 0):
        emit({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
            {"type": "tool_use", "id": f"t{n}", "name": "Bash", "input": {"command": "sleep"}}]}})
        time.sleep(0.1)
        emit({"type": "user", "parent_tool_use_id": None,
              "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{n}", "content": "ok"}]}})
        while True:
            try:
                extra = lines.get_nowait()
            except queue.Empty:
                break
            if extra is None:
                lines.put(None)
                break
            replay(extra)
            taken.append(extra)
    result("" if text.startswith("/compact") else f"reply to: {text[:40]}")
    return True


def main() -> None:
    note({"argv": sys.argv[1:]})
    threading.Thread(target=read_stdin, daemon=True).start()
    wake_at = None
    while True:
        timeout = None if wake_at is None else max(0.0, wake_at - time.monotonic())
        try:
            text = lines.get(timeout=timeout)
        except queue.Empty:
            text = ""
        if wake_at is not None and time.monotonic() >= wake_at:
            wake_at = None
            emit({"type": "system", "subtype": "init", "model": "fake"})
            result("the background agent finished", {"kind": "task-notification"})
        if text is None:
            if wake_at is not None:
                time.sleep(max(0.0, wake_at - time.monotonic()))
                emit({"type": "system", "subtype": "init", "model": "fake"})
                result("the background agent finished", {"kind": "task-notification"})
            sys.exit(0)
        if text:
            turn(text)
            if "WAKE" in text:
                wake_at = time.monotonic() + 0.3


if __name__ == "__main__":
    main()
