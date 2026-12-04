"""The ledger of rulings: one row per answered ask, derived from the state files. Read only; no file of its own.

ended   the first end row of each ask joined to its ask, in decision order (also the page's Answers list).
build   (rows, bad lines): one row per ask with an `answer` end, kind not intake or question; the owner's key
        against the agent's and the proxy's pick, the owner's own words as the reason, and the checkpoint review.
totals  the counts: answered asks, with an agent pick, overrides, overrides with a reason, reviews shown.
table   the rows as plain text lines, then the totals.

The reason is the owner's own text only: the decision's reason for a page or CLI answer by the owner; for an
answer recorded by the agent (`by: agent`) the text of the chat row named by `reply_ref` (the owner's, or a
collaborator's for the asks a collaborator may answer, design section 21; `reason_by` says whose), with the
agent's own line kept apart as `agent_note`. A review is `shown` when it has points, no error, and was written
before the answer time (the decision's `at`; for `by: agent` the reply's `sent_at`, else its `at`).
"""
from ev import items, paths, rows

SKIPPED_KINDS = ("intake", "question")
CHECKPOINT_FIELDS = ("points", "own_option", "open", "prompt_sha", "error", "at")
REASON_WIDTH = 60


def ended(found: list[dict], decisions: list[dict]) -> list[tuple[dict, dict]]:
    """[(ask, its first end row)] in decision order. An end row of an unknown ask is skipped."""
    by_id = {a["id"]: a for a in found}
    out, seen = [], set()
    for row in decisions:
        ask = by_id.get(row["ask_id"])
        if ask is None or row["ask_id"] in seen:
            continue
        seen.add(row["ask_id"])
        out.append((ask, row))
    return out


def _reply(project: str, ref: str, chats: dict, bad: list[dict]) -> dict | None:
    """The owner's or a collaborator's chat row of the project with this ref, or None. Reads each chat file once."""
    if project not in chats:
        try:
            found, bad_chat = rows.read_rows(paths.chat(project), ("id",))
        except ValueError:
            found, bad_chat = [], []
        bad += bad_chat
        chats[project] = list(rows.latest(found, "id").values())
    return next((m for m in chats[project] if m.get("from") in items.STEER_FROM and ref and m.get("ref") == ref),
                None)


def _answer_time(decision: dict, reply: dict | None) -> float | None:
    """The answer time in epoch seconds: the reply's sent_at (else at) for by: agent, else the decision's at."""
    if decision.get("by") == "agent":
        if reply is None:
            return None
        sent = reply.get("sent_at")
        if isinstance(sent, (int, float)) and not isinstance(sent, bool):
            return float(sent)
        return rows.epoch(reply.get("at"), None)
    return rows.epoch(decision.get("at"), None)


def _checkpoint(row: dict | None, answered: float | None) -> dict | None:
    if row is None:
        return None
    out = {name: row.get(name) for name in CHECKPOINT_FIELDS}
    at = rows.epoch(row.get("at"), None)
    out["shown"] = bool(row.get("points")) and not row.get("error") and at is not None and answered is not None \
        and at < answered
    return out


def _shown_pick(ask: dict, pick: dict | None) -> tuple[str, str]:
    """The pick the page card shows (queue.html shownPick): the proxy's when it has a pick of the ask's choices
    and no error, else the agent's. ("", "") when none."""
    keys = [c.get("key") for c in ask.get("choices") or [] if isinstance(c, dict)]
    if pick and pick.get("pick") and not pick.get("error") and pick.get("pick") in keys:
        return pick["pick"], "proxy"
    if ask.get("pick"):
        return ask["pick"], "agent"
    return "", ""


def _agrees(key: str, pick) -> bool | None:
    return None if not pick else key == pick


def build(project: str = "") -> tuple[list[dict], list[dict]]:
    """(one row per answered ask in answer order, the bad lines of every file read). `project` filters."""
    with rows.locked():
        found, decisions, bad = rows.read_all()
        picks, checkpoints = items.picks(), items.checkpoints()
        bad += rows.read_rows(paths.picks(), items.PICK_NEED)[1]
        bad += rows.read_rows(paths.checkpoints(), items.CHECKPOINT_NEED)[1]
        chats: dict = {}
        out = []
        for ask, end in ended(found, decisions):
            if end.get("end") != "answer" or ask.get("kind") in SKIPPED_KINDS:
                continue
            if project and ask.get("project") != project:
                continue
            key, by = end.get("key", ""), end.get("by", "")
            reply, agent_note = None, ""
            if by == "agent":
                reply = _reply(ask.get("project", ""), end.get("reply_ref", ""), chats, bad)
                reason = str((reply or {}).get("text", "")).strip()
                reason_by = f"{(reply or {}).get('from', 'owner')} reply" if reason else "none"
                agent_note = end.get("reason", "")
            else:
                reason = str(end.get("reason", "") or "").strip()
                reason_by = "owner" if reason else "none"
            pick = picks.get(ask["id"])
            shown, shown_by = _shown_pick(ask, pick)
            proxy = (pick or {}).get("pick") or None
            out.append({
                "ask_id": ask["id"], "project": ask.get("project", ""), "kind": ask.get("kind", ""),
                "level": ask.get("level", ""), "asked_at": ask.get("at", ""), "answered_at": end.get("at", ""),
                "via": end.get("via", ""), "by": by, "agent_pick": ask.get("pick") or None,
                "pick_by": ask.get("pick_by", ""), "shown_pick": shown or None, "shown_pick_by": shown_by,
                "proxy_pick": proxy, "proxy_error": (pick or {}).get("error", ""), "owner_key": key,
                "agrees_agent": _agrees(key, ask.get("pick")), "agrees_proxy": _agrees(key, proxy),
                "reason": reason, "reason_by": reason_by, "agent_note": agent_note,
                "checkpoint": _checkpoint(checkpoints.get(ask["id"]), _answer_time(end, reply)),
            })
    return out, bad


def totals(found: list[dict]) -> dict:
    """The counts of the ledger rows."""
    overrides = [r for r in found if r["agrees_agent"] is False]
    return {"answered": len(found),
            "with_agent_pick": sum(1 for r in found if r["agrees_agent"] is not None),
            "overrides": len(overrides),
            "overrides_with_reason": sum(1 for r in overrides if r["reason"]),
            # Against the pick the card showed (the proxy's when it had one): when the page asked for a reason.
            "card_overrides": sum(1 for r in found if r["shown_pick"] is not None and r["owner_key"] != r["shown_pick"]),
            "review_shown": sum(1 for r in found if (r["checkpoint"] or {}).get("shown"))}


def _cell(value) -> str:
    return "-" if value is None else ("yes" if value is True else "no" if value is False else str(value))


def table(found: list[dict]) -> str:
    """One line per row (ask, kind, agent pick, owner, agree, reason first 60 chars, review shown), then totals."""
    head = ("ask", "kind", "agent pick", "owner", "agree", "reason", "review shown")
    lines = [head] + [(r["ask_id"], r["kind"], _cell(r["agent_pick"]), r["owner_key"] or "-",
                       _cell(r["agrees_agent"]),
                       " ".join(r["reason"].split())[:REASON_WIDTH] or "-",
                       _cell(None if r["checkpoint"] is None else r["checkpoint"]["shown"])) for r in found]
    widths = [max(len(line[i]) for line in lines) for i in range(len(head) - 2)]
    text = ["  ".join([*(cell.ljust(w) for cell, w in zip(line, widths)), line[-2].ljust(REASON_WIDTH), line[-1]])
            .rstrip() for line in lines]
    count = totals(found)
    text.append("")
    text.append(f"{count['answered']} answered, {count['with_agent_pick']} with an agent pick, "
                f"{count['overrides']} overrides ({count['overrides_with_reason']} with a reason), "
                f"{count['review_shown']} with a review shown.")
    return "\n".join(text)
