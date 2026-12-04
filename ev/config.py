"""Read, write and validate config.json. A config is a plain dict.

load      DEFAULTS overlaid with config.json (the `slack` dict merged key by key).
validate  every problem, one line each, each naming its field.
save      validate, then write; with any problem it writes nothing.
"""
import copy
import json
import logging
import math
import re
import subprocess
from pathlib import Path
from typing import Any

from ev import paths, rows

GATE_KINDS = ("slack",)
# A gate kind that was planned and removed, with the line that says so (owner ruling 2026-12-03, review call 11).
REMOVED_KINDS = {"linear": "the Linear gate is not built (it was an unfinished stub and is removed); use slack."}
PERMISSION_MODES = ("dontAsk", "acceptEdits", "default", "plan")
# Fields of an older config that load and are dropped: `channel_answerers` lost its meaning in 0.4 (owner ruling
# 2026-12-03: only the owner's thread replies reach the agent; nobody else steers).
RETIRED = ("channel_answerers",)
LIST_FIELDS = ("repos", "proxy_may_answer", "pi_allowed_tools", "pi_disallowed_tools", "deploy_commands",
               "blocked_parts", "pi_plugins")
_PLUGIN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9._-]*")
log = logging.getLogger("ev.config")
NUMBER_FIELDS = ("budget_default_usd", "budget_max_usd", "compact_at_tokens", "turn_limit_seconds", "tick_seconds")
TEXT_FIELDS = ("decision_skill", "model", "slack_bot_token_file", "front_desk_model")
# The ask kinds a checkpoint review may run on (a subset of asks.KINDS; config cannot import asks).
CHECKPOINT_KINDS = ("close", "direction", "budget", "approve", "demo", "care", "stopped")
MAX_CHECKPOINTS = 4
SKILL_FIELDS = ("stash_skill", "regain_skill")
READ_FIELDS = ("slack_ingest_seconds", "slack_replies_seconds", "slack_replies_waiting_seconds",
               "slack_api_poll_seconds")
MAX_TICK_SECONDS = 3600
MAX_READ_SECONDS = 86400
_SKILL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ASKED_LATELY_SECONDS = 900  # replies are read at slack_replies_waiting_seconds this long after an ask is posted

DEFAULTS: dict = {
    "repos": [],
    "gates": [],
    "decision_skill": "",
    "proxy_may_answer": [],
    "budget_default_usd": 5,
    "budget_max_usd": 20,
    "max_agents": 12,
    "compact_at_tokens": 300000,
    "turn_limit_seconds": 3600,
    "tick_seconds": 20,
    "slack_ingest_seconds": 0,
    "slack_replies_seconds": 300,
    "slack_replies_waiting_seconds": 60,
    "slack_bot_token_file": "",
    "slack_api_poll_seconds": 10,
    "front_desk": True,
    "front_desk_model": "sonnet",
    "front_desk_per_thread_per_hour": 20,
    "checkpoint_kinds": ["close", "direction", "budget"],
    "checkpoint_model": "opus",
    "checkpoint_max": 2,
    "stash_skill": "",
    "regain_skill": "",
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
    "pi_plugins": [],
    "port": 8765,
    "slack": {"server_key": "", "read_tools": [], "send_tool": ""},
}


def load() -> dict:
    """A deep copy of DEFAULTS overlaid with config.json. A missing file gives the defaults."""
    cfg = copy.deepcopy(DEFAULTS)
    data = rows.read_json(paths.config(), {})
    if not isinstance(data, dict):
        raise ValueError("config.json: not a JSON object")
    for key, value in data.items():
        if key in RETIRED:
            continue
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
    if isinstance(gate.get("kind"), str) and gate["kind"] in REMOVED_KINDS:
        problems.append(f"{name}.kind: {REMOVED_KINDS[gate['kind']]}")
    elif gate.get("kind") not in GATE_KINDS:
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
    if not _is_int(cfg.get("port")) or not 1024 <= cfg["port"] <= 65535:
        problems.append("port: must be a whole number from 1024 to 65535.")
    for key in NUMBER_FIELDS:
        if not _is_number(cfg.get(key)) or not cfg[key] > 0:
            problems.append(f"{key}: must be a finite number above 0.")
    if (_is_number(cfg.get("budget_default_usd")) and _is_number(cfg.get("budget_max_usd"))
            and cfg["budget_default_usd"] > cfg["budget_max_usd"]):
        problems.append("budget_default_usd: must not be above budget_max_usd.")
    if not isinstance(cfg.get("front_desk"), bool):
        problems.append("front_desk: must be true or false.")
    if not _is_int(cfg.get("front_desk_per_thread_per_hour")) or not 1 <= cfg["front_desk_per_thread_per_hour"] <= 1000:
        problems.append("front_desk_per_thread_per_hour: must be a whole number from 1 to 1000.")
    kinds = cfg.get("checkpoint_kinds")
    if not _strings(kinds) or any(k not in CHECKPOINT_KINDS for k in kinds):
        problems.append(f"checkpoint_kinds: must be a list of ask kinds from: {', '.join(CHECKPOINT_KINDS)} "
                        f"(empty turns the checkpoint review off).")
    if not isinstance(cfg.get("checkpoint_model"), str) or not cfg["checkpoint_model"].strip():
        problems.append("checkpoint_model: must be a model name.")
    if not _is_int(cfg.get("checkpoint_max")) or not 1 <= cfg["checkpoint_max"] <= MAX_CHECKPOINTS:
        problems.append(f"checkpoint_max: must be a whole number from 1 to {MAX_CHECKPOINTS}.")
    if _is_number(cfg.get("tick_seconds")) and cfg["tick_seconds"] > MAX_TICK_SECONDS:
        problems.append(f"tick_seconds: must be {MAX_TICK_SECONDS} or less.")
    for key in READ_FIELDS:
        if not _is_number(cfg.get(key)) or not 0 <= cfg[key] <= MAX_READ_SECONDS:
            problems.append(f"{key}: must be a number of seconds from 0 (every tick) to {MAX_READ_SECONDS}.")
    for key in TEXT_FIELDS:
        if not isinstance(cfg.get(key), str):
            problems.append(f"{key}: must be a string.")
    for key in SKILL_FIELDS:
        if not isinstance(cfg.get(key), str) or (cfg[key] and not _SKILL_NAME.fullmatch(cfg[key])):
            problems.append(f"{key}: must be empty or a skill name (letters, digits, '.', '_', '-'; at most 64; "
                            f"no space or slash).")
    if _strings(cfg.get("pi_plugins")):
        for entry in cfg["pi_plugins"]:
            if not (_PLUGIN_ID.fullmatch(entry) or Path(entry).is_absolute()):
                problems.append(f"pi_plugins: {entry!r} is neither an installed plugin id (name@marketplace) nor "
                                f"an absolute folder path.")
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


def installed_plugins_file() -> Path:
    """The CLI's record of installed plugins (`CLAUDE_CONFIG_DIR`, else ~/.claude)."""
    return paths.claude_dir() / "plugins" / "installed_plugins.json"


def resolve_plugin(entry: str) -> tuple[Path | None, str]:
    """(the plugin's folder, "") or (None, why). An id `name@marketplace` is looked up in the CLI's record of
    installed plugins at each call (the install path carries the version, so it moves on update): the
    user-scope entry, the newest by lastUpdated. An absolute path is taken as it is. The folder must exist and
    hold `.claude-plugin/plugin.json` or a `skills/` folder."""
    if not isinstance(entry, str) or not entry:
        return None, "not a text"
    if Path(entry).is_absolute():
        folder = Path(entry)
    elif _PLUGIN_ID.fullmatch(entry):
        try:
            record = json.loads(installed_plugins_file().read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            return None, f"cannot read {installed_plugins_file()} ({type(error).__name__})"
        found = (record.get("plugins") or {}).get(entry) if isinstance(record, dict) else None
        found = [r for r in found or [] if isinstance(r, dict) and r.get("scope") == "user"
                 and isinstance(r.get("installPath"), str)]
        if not found:
            return None, f"{entry} is not installed at user scope"
        folder = Path(max(found, key=lambda r: str(r.get("lastUpdated") or ""))["installPath"])
    else:
        return None, "neither a plugin id nor an absolute path"
    if not folder.is_dir():
        return None, f"{folder} is not a folder"
    if not (folder / ".claude-plugin" / "plugin.json").is_file() and not (folder / "skills").is_dir():
        return None, f"{folder} has no .claude-plugin/plugin.json and no skills/ folder"
    return folder, ""


def plugin_dirs(cfg: dict) -> list[tuple[str, Path]]:
    """The resolved `pi_plugins` as (entry, folder). An entry that does not resolve is skipped with one log
    error: the turn still runs."""
    out = []
    for entry in cfg.get("pi_plugins") or []:
        folder, why = resolve_plugin(entry)
        if folder is None:
            log.error("pi_plugins: %s skipped: %s", entry, why)
        else:
            out.append((entry, folder))
    return out


def plugin_name(entry: str, folder: Path) -> str:
    """The prefix of a plugin's skills: the name in its manifest, else the id's name, else the folder name."""
    try:
        name = json.loads((Path(folder) / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")).get("name")
    except (OSError, ValueError, AttributeError):
        name = None
    if isinstance(name, str) and name.strip():
        return name.strip()
    return entry.split("@", 1)[0] if _PLUGIN_ID.fullmatch(entry) else Path(folder).name
