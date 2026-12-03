"""Shared test helpers: a base case with a temp state dir and a temp git repo, and valid asks."""
import copy
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

FINDINGS = "High tide at the north pier came 12 minutes late.\nThe gauge was read twice a day.\nThe south pier has no gauge.\n"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True,
    )


def make_repo(parent: Path, name: str) -> Path:
    """A git work tree `<parent>/<name>` with one committed file, notes/findings.md."""
    repo = Path(parent) / name
    (repo / "notes").mkdir(parents=True)
    (repo / "notes" / "findings.md").write_text(FINDINGS, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.org")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "first")
    return repo


class EvCase(unittest.TestCase):
    """A temp state dir in EV_HOME and a temp git repo in self.repo."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        old = os.environ.get("EV_HOME")
        self.addCleanup(self._restore_home, old)
        self.home = self.tmp / "home"
        os.environ["EV_HOME"] = str(self.home)
        self.repo = make_repo(self.tmp, "repo")

    @staticmethod
    def _restore_home(old: str | None) -> None:
        if old is None:
            os.environ.pop("EV_HOME", None)
        else:
            os.environ["EV_HOME"] = old

    def lines(self, path: Path) -> list[str]:
        """The non-empty lines of a file; [] when it is missing."""
        path = Path(path)
        if not path.exists():
            return []
        return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def good_ask(level: str = "planned", **changes) -> dict:
    """A valid non-intake ask, without id and at."""
    ask = {
        "project": "tide-tables", "kind": "close", "level": level,
        "ask": "Close the round or continue?", "why_now": "The gauge check ran.",
        "question": "Is the north pier tide late?", "answer_so_far": "Probably yes.", "sure": "moderate",
        "reversible": "yes", "touches": "local",
        "choices": [
            {"key": "Close", "text": "Close the round.", "consequence": "The work stops.", "usd": 0},
            {"key": "Continue", "text": "Read one more week.", "consequence": "You get one more week of readings.", "usd": 2.5},
            {"key": "Look", "text": "Look for the cause.", "consequence": "You learn the cause.", "usd": "not known",
             "note": "No price is on record."},
        ],
        "pick": "Continue", "why": "One more week settles it.", "would_change": "A cost above the budget.",
        "pick_sure": "moderate", "pick_by": "pi",
        "rests_on": [
            {"type": "claim", "text": "The tide came late.", "path": "notes/findings.md", "lines": "1-2",
             "gloss": "12 minutes late, read twice a day."},
        ],
        "by": "pi",
    }
    ask.update(copy.deepcopy(changes))
    return ask


def good_intake(**changes) -> dict:
    """A valid intake ask, without id and at."""
    ask = {
        "project": "intake", "kind": "intake", "level": "planned",
        "ask": "Start this research?", "why_now": "A new request came in.",
        "question": "Are the bridge loads within the limit?", "answer_so_far": "Not started.", "sure": "weak",
        "reversible": "yes", "touches": "local",
        "choices": [
            {"key": "accept", "text": "Start it.", "consequence": "A PI starts with this budget.", "usd": 20},
            {"key": "drop", "text": "Do not start it.", "consequence": "Nothing runs.", "usd": 0},
        ],
        "pick": "", "rests_on": [],
        "request": {"text": "Are the bridge loads within the limit?", "author": "Sam", "author_id": "U0001",
                    "link": "https://example.org/thread/1"},
        "by": "runner",
    }
    ask.update(copy.deepcopy(changes))
    return ask
