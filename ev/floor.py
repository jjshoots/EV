"""Who answers an ask: the floor in code, then the proxy's pick.

route   code only: "owner" or "proxy". Never calls a model. Nothing acts on "proxy" yet. A follow-up
        question (kind `question`) is always "owner", and `pick` makes no call for it.
pick    the proxy call: one `driver.one_shot` per ask, when a decision skill is set. It always appends
        exactly one picks.jsonl row, also when the call fails, so it is tried once.
picks   {ask_id: the pick row}.
"""
import copy
import json
from pathlib import Path

from ev import asks, driver as driver_module, paths, rows, spend

PICK_NEED = ("ask_id", "at")
PICK_FIELDS = ("pick", "why", "would_change", "sure", "ask_instead")
MAX_TEXT = 600
PROMPT = Path(__file__).resolve().parent / "prompts" / "proxy.md"


def picks() -> dict:
    """{ask_id: the first pick row of that ask}."""
    found, _bad = rows.read_rows(paths.picks(), PICK_NEED)
    out: dict = {}
    for row in found:
        out.setdefault(row["ask_id"], row)
    return out


def _cost(choice: dict) -> float | None:
    """The dollar cost of a choice, or None when it is not a number."""
    usd = choice.get("usd") if isinstance(choice, dict) else None
    if isinstance(usd, bool) or not isinstance(usd, (int, float)):
        return None
    return float(usd)


def _yes(value) -> bool:
    return value is True or value == "yes"


def route(ask: dict, cfg: dict, spend_rows: list[dict]) -> str:
    """"owner" or "proxy", in code, in the order of the floor. Reads picks.jsonl; calls no model.
    A follow-up question (kind `question`) always goes to the owner or the requester, whatever the config says."""
    if ask.get("kind") == asks.QUESTION:
        return "owner"
    if ask.get("kind") not in (cfg.get("proxy_may_answer") or []):
        return "owner"
    if ask.get("level") == "interrupt":
        return "owner"
    if ask.get("reversible") != "yes":
        return "owner"
    if ask.get("touches") != "local":
        return "owner"
    choices = ask.get("choices") if isinstance(ask.get("choices"), list) else []
    costs = [_cost(c) for c in choices]
    if not costs or any(cost is None for cost in costs):
        return "owner"
    if max(costs) > spend.left(ask.get("project", ""), spend_rows):
        return "owner"
    row = picks().get(ask.get("id"))
    if row is None:
        return "owner"
    if _yes(row.get("ask_instead")):
        return "owner"
    if row.get("error"):
        return "owner"
    if row.get("pick") not in [c.get("key") for c in choices if isinstance(c, dict)]:
        return "owner"
    return "proxy"


def _ask_data(ask: dict) -> dict:
    """The ask as data for the prompt: without the copied source lines and their hashes."""
    data = copy.deepcopy(ask)
    items = data.get("rests_on") if isinstance(data.get("rests_on"), list) else []
    data["rests_on"] = [{k: v for k, v in item.items() if k not in ("copied", "sha256")}
                        if isinstance(item, dict) else item for item in items]
    return data


def prompt(ask: dict, skill: str) -> str:
    """The proxy prompt: the skill path and the ask as a fenced JSON block."""
    text = PROMPT.read_text(encoding="utf-8")
    ask_json = json.dumps(_ask_data(ask), ensure_ascii=False, indent=2).replace("```", "'''")
    return text.replace("{skill}", skill).replace("{ask_json}", ask_json)


def _object(text: str) -> dict | None:
    """The JSON object in the text: the first `{` to the last `}`. None when there is none."""
    first, last = text.find("{"), text.rfind("}")
    if first < 0 or last <= first:
        return None
    try:
        found = json.loads(text[first:last + 1])
    except json.JSONDecodeError:
        return None
    return found if isinstance(found, dict) else None


def parse(text: str, ask: dict) -> tuple[dict, str]:
    """(the pick fields, "") or ({}, the error). Every field is checked; nothing is guessed."""
    found = _object(text or "")
    if found is None:
        return {}, "reply: no JSON object"
    missing = [name for name in PICK_FIELDS if name not in found]
    if missing:
        return {}, "reply: missing " + ", ".join(missing)
    extra = [name for name in found if name not in PICK_FIELDS]
    if extra:
        return {}, "reply: unknown field " + ", ".join(sorted(extra))
    keys = [c.get("key") for c in ask.get("choices", []) if isinstance(c, dict)]
    if not isinstance(found["pick"], str) or (found["pick"] and found["pick"] not in keys):
        return {}, f"pick: {found['pick']!r} is not a choice key of the ask"
    for name in ("why", "would_change"):
        if not isinstance(found[name], str):
            return {}, f"{name}: must be a string"
    if found["sure"] not in asks.SURE:
        return {}, f"sure: {found['sure']!r} is not on the list ({', '.join(asks.SURE)})"
    ask_instead = found["ask_instead"]
    if ask_instead in ("yes", "no"):
        ask_instead = ask_instead == "yes"
    if not isinstance(ask_instead, bool):
        return {}, "ask_instead: must be true or false"
    return {"pick": found["pick"], "why": found["why"][:MAX_TEXT], "would_change": found["would_change"][:MAX_TEXT],
            "sure": found["sure"], "ask_instead": ask_instead}, ""


def pick(ask: dict, cfg: dict, driver) -> dict | None:
    """The pick row of an ask. Once per ask: an existing row comes back and nothing is called.
    No decision skill: None, nothing written. A follow-up question: None, nothing written and no call (the
    proxy never answers one). The model call runs outside the state-dir lock."""
    if ask.get("kind") == asks.QUESTION:
        return None
    ask_id = ask.get("id", "")
    with rows.locked():
        found = picks().get(ask_id)
    if found is not None:
        return found
    skill = cfg.get("decision_skill") or ""
    if not skill:
        return None
    turn = driver.one_shot(prompt(ask, skill), purpose=f"proxy:{ask_id}", opts=driver_module.proxy_opts(cfg))
    if turn.ok:
        fields, error = parse(turn.text, ask)
    else:
        fields, error = {}, "turn: " + (turn.error or "not ok")
    if error:
        fields = {"pick": "", "why": "", "would_change": "", "sure": "", "ask_instead": True}
    row = {"ask_id": ask_id, **fields, "skill": skill, "error": error, "at": rows.now()}
    with rows.locked():
        found = picks().get(ask_id)
        if found is not None:
            return found
        rows.append(paths.picks(), row)
    return row
