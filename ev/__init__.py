"""EV: a runner, a page and a set of files that move research projects and their asks."""
import json
from pathlib import Path

__all__ = ["manifest", "root", "version"]


def root() -> Path:
    """The folder of the plugin: it holds `ev/`, `bin/` and `.claude-plugin/`."""
    return Path(__file__).resolve().parent.parent


def manifest(folder: Path) -> dict:
    """The `.claude-plugin/plugin.json` of a plugin folder; {} when it cannot be read or is not an object."""
    try:
        data = json.loads((Path(folder) / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def version(folder: Path | None = None) -> str:
    """The version in the manifest of `folder` (default: this EV), read at each call. "unknown" when it has none."""
    found = manifest(folder or root()).get("version")
    return found if isinstance(found, str) and found else "unknown"
