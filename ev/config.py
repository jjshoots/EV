"""Read, write and validate config.json. A config is a plain dict.

load      DEFAULTS overlaid with config.json (the `slack` dict merged key by key).
validate  every problem, one line each, each naming its field.
save      validate, then write; with any problem it writes nothing.
"""
import copy
import math
import subprocess
from pathlib import Path
from typing import Any

from ev import paths, rows

GATE_KINDS = ("slack", "linear")
PERMISSION_MODES = ("dontAsk", "acceptEdits", "default", "plan")
ANSWERERS = ("everyone", "owner")
LIST_FIELDS = ("repos", "proxy_may_answer", "pi_allowed_tools", "pi_disallowed_tools", "deploy_commands",
               "blocked_parts")
NUMBER_FIELDS = ("budget_default_usd", "compact_at_tokens", "turn_limit_seconds", "tick_seconds")
TEXT_FIELDS = ("decision_skill", "model")
MAX_TICK_SECONDS = 3600

DEFAULTS: dict = {
    "repos": [],
    "gates": [],
    "decision_skill": "",
    "proxy_may_answer": [],
    "budget_default_usd": 5,
    "max_agents": 12,
    "compact_at_tokens": 300000,
    "turn_limit_seconds": 3600,
    "tick_seconds": 20,
    "model": "",
    "pi_permission_mode": "dontAsk",
    "pi_allowed_tools": ["Read", "Edit", "Write", "Glob", "Grep", "Bash", "Agent", "Skill", "TodoWrite",
                         "NotebookEdit", "WebSearch", "WebFetch"],
    "pi_disallowed_tools": ["Bash(gh pr merge*)", "Bash(gh release*)", "Bash(gh workflow run*)",
                            "Bash(git push --force*)", "Bash(git push -f*)", "Bash(git push * --force*)",
                            "Bash(git push * -f *)", "Bash(git push --mirror*)", "Bash(git push --all*)"],
    "deploy_commands": ["vercel", "netlify deploy", "fly deploy", "flyctl deploy", "kubectl apply",
                        "kubectl delete", "terraform apply", "terraform destroy", "pulumi up", "pulumi destroy",
                        "helm install", "helm upgrade", "docker push", "npm publish", "pnpm publish",
                        "yarn publish", "twine upload", "firebase deploy", "gcloud app deploy",
                        "gcloud run deploy", "serverless deploy", "cdk deploy"],
    "blocked_parts": ["data", "data_raw", "data_processed", "demo_data"],
    "port": 8765,
    "channel_answerers": "everyone",
    "slack": {"server_key": "", "read_tools": [], "send_tool": ""},
}


def load() -> dict:
    """A deep copy of DEFAULTS overlaid with config.json. A missing file gives the defaults."""
    cfg = copy.deepcopy(DEFAULTS)
    data = rows.read_json(paths.config(), {})
    if not isinstance(data, dict):
        raise ValueError("config.json: not a JSON object")
    for key, value in data.items():
        if key == "slack" and isinstance(value, dict):
            cfg["slack"].update(copy.deepcopy(value))
        else:
            cfg[key] = copy.deepcopy(value)
    return cfg


def _is_number(value: Any) -> bool:
    """A finite int or float, not a bool."""
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _is_int(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int)


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _repo_problem(entry: Any) -> str:
    """Why a repos entry is refused, or ""."""
    if not isinstance(entry, str) or not entry:
        return "not a path string"
    path = Path(entry)
    if not path.is_absolute():
        return "not an absolute path"
    if not path.is_dir():
        return "not an existing folder"
    try:
        done = subprocess.run(["git", "-C", str(path), "rev-parse", "--show-toplevel"],
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return "git could not be run"
    if done.returncode != 0:
        return "not a git work tree"
    if Path(done.stdout.strip()).resolve() != path.resolve():
        return "not the top level of a git work tree"
    return ""


def _gate_problems(index: int, gate: Any) -> list[str]:
    name = f"gates[{index}]"
    if not isinstance(gate, dict):
        return [f"{name}: must be an object."]
    problems = []
    if gate.get("kind") not in GATE_KINDS:
        problems.append(f"{name}.kind: {gate.get('kind')!r} is not on the list ({', '.join(GATE_KINDS)}).")
    if not isinstance(gate.get("owner_user_id"), str) or not gate.get("owner_user_id", "").strip():
        problems.append(f"{name}.owner_user_id: a gate needs the owner's user id.")
    if not isinstance(gate.get("channel"), str) or not gate.get("channel", "").strip():
        problems.append(f"{name}.channel: a gate needs a channel.")
    if "mention" in gate and not isinstance(gate["mention"], str):
        problems.append(f"{name}.mention: must be a string.")
    if not isinstance(gate.get("post", False), bool):
        problems.append(f"{name}.post: must be true or false.")
    return problems


def validate(cfg: dict) -> list[str]:
    """Every problem of a config, one line each, each naming its field. [] means good.
    Runs git for each repo; never call it while holding the state-dir lock."""
    if not isinstance(cfg, dict):
        return ["config: must be an object."]
    problems = []
    for key in cfg:
        if key not in DEFAULTS:
            problems.append(f"{key}: not a known config field.")
    for key in LIST_FIELDS:
        if not _strings(cfg.get(key)):
            problems.append(f"{key}: must be a list of strings.")
    if _strings(cfg.get("repos")):
        for index, entry in enumerate(cfg["repos"]):
            why = _repo_problem(entry)
            if why:
                problems.append(f"repos[{index}]: {entry!r} is {why}.")
    gates = cfg.get("gates")
    if not isinstance(gates, list):
        problems.append("gates: must be a list.")
    else:
        for index, gate in enumerate(gates):
            problems.extend(_gate_problems(index, gate))
    if not _is_int(cfg.get("max_agents")) or not 1 <= cfg["max_agents"] <= 19:
        problems.append("max_agents: must be a whole number from 1 to 19.")
    if cfg.get("pi_permission_mode") not in PERMISSION_MODES:
        problems.append(f"pi_permission_mode: {cfg.get('pi_permission_mode')!r} is not on the list "
                        f"({', '.join(PERMISSION_MODES)}).")
    if cfg.get("channel_answerers") not in ANSWERERS:
        problems.append(f"channel_answerers: {cfg.get('channel_answerers')!r} is not on the list "
                        f"({', '.join(ANSWERERS)}).")
    if not _is_int(cfg.get("port")) or not 1024 <= cfg["port"] <= 65535:
        problems.append("port: must be a whole number from 1024 to 65535.")
    for key in NUMBER_FIELDS:
        if not _is_number(cfg.get(key)) or not cfg[key] > 0:
            problems.append(f"{key}: must be a finite number above 0.")
    if _is_number(cfg.get("tick_seconds")) and cfg["tick_seconds"] > MAX_TICK_SECONDS:
        problems.append(f"tick_seconds: must be {MAX_TICK_SECONDS} or less.")
    for key in TEXT_FIELDS:
        if not isinstance(cfg.get(key), str):
            problems.append(f"{key}: must be a string.")
    if _strings(cfg.get("pi_allowed_tools")):
        for name in cfg["pi_allowed_tools"]:
            if name.startswith("mcp__"):
                problems.append(f"pi_allowed_tools: {name!r} is a connector tool; a PI gets no connector.")
    slack = cfg.get("slack")
    if not isinstance(slack, dict):
        problems.append("slack: must be an object.")
    else:
        for key in ("server_key", "send_tool"):
            if not isinstance(slack.get(key), str):
                problems.append(f"slack.{key}: must be a string.")
        if not _strings(slack.get("read_tools")):
            problems.append("slack.read_tools: must be a list of strings.")
    return problems


def save(cfg: dict) -> list[str]:
    """Validate, then overwrite config.json. With any problem nothing is written and the problems come back."""
    problems = validate(cfg)
    if problems:
        return problems
    rows.write_json(paths.config(), cfg)
    return []


def repo_of(cfg: dict, path: Any) -> Path | None:
    """The configured repo (resolved) that is `path` or holds it, else None. Symlinks are resolved first."""
    target = Path(path).resolve()
    for entry in cfg.get("repos", []):
        root = Path(entry).resolve()
        if target == root or root in target.parents:
            return root
    return None


def find_gate(cfg: dict, kind: str, channel: str) -> dict | None:
    """The gate with this kind and channel, else None."""
    for gate in cfg.get("gates", []):
        if isinstance(gate, dict) and gate.get("kind") == kind and gate.get("channel") == channel:
            return gate
    return None
