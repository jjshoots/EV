"""EV: a runner, a page and a set of files that move research projects and their asks."""
import json
from pathlib import Path

__all__ = ["root", "version"]


def root() -> Path:
    """The folder of the plugin: it holds `ev/`, `bin/` and `.claude-plugin/`."""
    return Path(__file__).resolve().parent.parent


def version() -> str:
    """The version in `.claude-plugin/plugin.json`, read at each call. "unknown" when it cannot be read."""
    try:
        data = json.loads((root() / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unknown"
    found = data.get("version") if isinstance(data, dict) else None
    return found if isinstance(found, str) and found else "unknown"
