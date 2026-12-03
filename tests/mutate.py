"""Prove that each refusal test fails when its refusal is switched off.

`tests/mutations.json` is a list of `{test, file, find, replace}`. For each entry this script changes one
copy of the code (never the working tree), runs the one test there, and expects it to FAIL.
Run: `python3 tests/mutate.py` (add `-k text` to run the entries whose test name holds the text).
It prints one line per survivor and a count, and exits 1 when any mutation survives.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COPIED = ("ev", "tests", "bin", ".claude-plugin")
WORKERS = 6


def run_test(copy: Path, test: str) -> int:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("EV_HOME", None)
    done = subprocess.run([sys.executable, "-B", "-m", "unittest", test], cwd=copy, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
    return done.returncode


def check(entries: list[dict]) -> list[str]:
    """Run a share of the entries in one private copy. Returns the problems."""
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "copy"
        copy.mkdir()
        for name in COPIED:
            if (ROOT / name).exists():
                shutil.copytree(ROOT / name, copy / name, ignore=shutil.ignore_patterns("__pycache__"))
        for entry in entries:
            target = copy / entry["file"]
            clean = target.read_text(encoding="utf-8")
            if clean.count(entry["find"]) != 1:
                problems.append(f"{entry['test']}: `find` occurs {clean.count(entry['find'])} times in {entry['file']}")
                continue
            target.write_text(clean.replace(entry["find"], entry["replace"]), encoding="utf-8")
            try:
                if run_test(copy, entry["test"]) == 0:
                    problems.append(f"{entry['test']}: SURVIVED the mutation of {entry['file']}")
            finally:
                target.write_text(clean, encoding="utf-8")
            if run_test(copy, entry["test"]) != 0:
                problems.append(f"{entry['test']}: fails with no mutation")
    return problems


def main(argv: list[str]) -> int:
    entries = json.loads((ROOT / "tests" / "mutations.json").read_text(encoding="utf-8"))
    if len(argv) == 2 and argv[0] == "-k":
        entries = [entry for entry in entries if argv[1] in entry["test"]]
    shares = [entries[n::WORKERS] for n in range(WORKERS)]
    with ThreadPoolExecutor(WORKERS) as pool:
        problems = [line for found in pool.map(check, shares) for line in found]
    for line in problems:
        print(line)
    tests = {entry["test"] for entry in entries}
    print(f"{len(entries)} mutations over {len(tests)} refusal tests: {len(entries) - len(problems)} killed, {len(problems)} problems.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
