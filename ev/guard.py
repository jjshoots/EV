"""The PreToolUse guard for a PI's Bash tool (ruling D12).

A PI may push a branch that is not the default branch and open a pull request. It may not push to
the default branch, force push, delete a remote branch, merge, release, run a workflow, write
through `gh api`, or deploy. The guard reads the command in code and fails closed by shape: when
the text names a risky word (`push`, `gh`, or a deploy command) and any part of it is a shape the
guard cannot read word for word (an expansion, a glob, a quoted command name, a command that runs
other commands, an unknown command that names the risky word), the command is refused.

Accepted limit: interpreters and build tools (`python`, `node`, `make`, `npm`, ...) are allowed even
when an argument holds the word push, because research work must run code. A script can still run
`git push` inside; the deny rules and this guard only see the command line.

Standard library and `ev.paths` only; the deploy list comes in as an argument. The read-only sessions (the
front desk, the checkpoint review) share `read_refusal` and `read_hook`.
"""
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from ev import paths

_OPS = ";&|()<>\n"
_KEYWORDS = {"{", "}", "!", "if", "then", "else", "elif", "do", "while", "until", "fi", "done"}
_NOT_GLOBS = {"{", "}", "[", "]", "[[", "]]"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
_ASSIGN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\+?=")
_DECLARE = {"export", "declare", "typeset", "readonly", "local"}
_DEFAULTS = {"main", "master"}
_EXEC_HEADS = {"xargs", "parallel", "watch", "caffeinate", "script", "source", ".", "eval"}
_FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}
_READ_ONLY = {
    "grep", "rg", "cat", "ls", "head", "tail", "wc", "less", "echo", "printf", "true", "false", "test", "[",
    "[[", "pwd", "which", "type", "diff", "sort", "uniq", "cut", "tr", "jq", "mkdir", "touch", "cp", "mv",
    "rm", "stat", "file", "basename", "dirname", "realpath", "date", "sleep", "tee",
    "python", "python3", "node", "pytest", "make", "npm", "pnpm", "yarn", "uv", "cargo", "go",
}
_INTERPRETER = re.compile(r"python3?(\.\d+)?")
_WRAPPERS = {
    "sudo": ({"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T", "--user", "--group", "--host",
              "--prompt", "--chdir", "--role", "--type", "--other-user", "--command-timeout"}, 0),
    "command": (set(), 0),
    "time": (set(), 0),
    "exec": ({"-a"}, 0),
    "nice": ({"-n", "--adjustment"}, 0),
    "timeout": ({"-s", "-k", "--signal", "--kill-after"}, 1),
    "stdbuf": ({"-i", "-o", "-e", "--input", "--output", "--error"}, 0),
}
_GIT_KNOWN = {
    "add", "am", "annotate", "apply", "archive", "bisect", "blame", "branch", "bundle", "cat-file",
    "check-ignore", "checkout", "cherry", "cherry-pick", "clean", "clone", "commit", "config", "describe",
    "diff", "difftool", "fetch", "for-each-ref", "format-patch", "fsck", "gc", "grep", "help", "init",
    "log", "ls-files", "ls-remote", "ls-tree", "merge", "merge-base", "mv", "notes", "pull", "push",
    "range-diff", "rebase", "reflog", "remote", "reset", "restore", "rev-list", "rev-parse", "revert",
    "rm", "shortlog", "show", "show-ref", "sparse-checkout", "stash", "status", "submodule", "switch",
    "symbolic-ref", "tag", "update-index", "update-ref", "version", "worktree", "lfs",
}
_GIT_KEEPS_BRANCH = {
    "add", "annotate", "blame", "cat-file", "check-ignore", "cherry", "cherry-pick", "clean", "commit",
    "config", "describe", "diff", "fetch", "for-each-ref", "grep", "help", "log", "ls-files", "ls-remote",
    "ls-tree", "merge", "merge-base", "mv", "notes", "pull", "push", "range-diff", "reflog", "remote",
    "reset", "restore", "rev-list", "rev-parse", "revert", "rm", "shortlog", "show", "show-ref", "stash",
    "status", "tag", "version", "lfs",
}
_PROTECTED_KEY = re.compile(r"(alias\..+|remote\..+\.(push|mirror)|push\.default|branch\..+\.merge)", re.I)
_PUSH_LONG_OK = {"--set-upstream", "--tags", "--follow-tags", "--verbose", "--quiet", "--progress", "--dry-run",
                 "--porcelain", "--atomic", "--push-option", "--recurse-submodules", "--no-recurse-submodules",
                 "--thin", "--no-thin"}
_PUSH_SHORT_OK = set("uvqn46o")
_FORCE_OPTS = ("--force", "--force-with-lease", "--force-if-includes")
_DELETE_OPTS = ("--delete", "--mirror", "--all", "--branches", "--prune")
_GH_KNOWN = {
    "agent-task", "alias", "api", "attestation", "auth", "browse", "cache", "codespace", "completion",
    "config", "copilot", "extension", "gist", "gpg-key", "help", "issue", "label", "org", "pr", "preview",
    "project", "release", "repo", "ruleset", "run", "search", "secret", "ssh-key", "status", "variable",
    "version", "workflow",
}
_RUNNERS = (("npx",), ("bunx",), ("pnpm", "dlx"), ("pnpm", "exec"), ("yarn", "dlx"), ("yarn", "exec"),
            ("npm", "exec"))
_VALUE_GLOBALS = {"-n", "--namespace", "--context", "--kubeconfig", "-chdir", "--prefix", "-C", "--project",
                  "--region", "--profile"}

UNSAFE = "EV: cannot read this command safely and it may push, call gh or deploy; split it into plain commands."
DEFAULT_PUSH = "EV: a push to the default branch needs an ask."
FORCE_PUSH = "EV: a force push needs an ask."
DELETE_PUSH = "EV: deleting a remote branch, a mirror push or an all-branches push needs an ask."
PUSH_OPTION = "EV: this push option is not on the allowed list; it needs an ask."
UNKNOWN_BRANCH = "EV: a push whose target branch cannot be read needs an ask."
CONFIG = "EV: changing git settings or refs that decide where a push goes needs an ask."
PR_MERGE = "EV: merging a pull request needs an ask."
RELEASE = "EV: a gh release needs an ask."
WORKFLOW = "EV: running a workflow needs an ask."
API_WRITE = "EV: a gh api call with a write method needs an ask."
GH_UNKNOWN = "EV: an unknown gh command (an alias or extension) cannot be read safely; use the plain gh command."
DEPLOY = "EV: a deploy command needs an ask."


class _Refuse(Exception):
    """Carries a refusal sentence out of the parse."""


class _Word:
    """One shell word: its value after quote removal, its raw text, and how it was written."""

    __slots__ = ("value", "raw", "plain", "glob")

    def __init__(self, value: str, raw: str, plain: bool = True, glob: bool = False):
        self.value, self.raw, self.plain, self.glob = value, raw, plain, glob


def _base(word: str) -> str:
    return os.path.basename(word)


def _mentions_risk(text: str, deploy: list[str]) -> bool:
    """True when text names push (anywhere), gh (as a word) or a deploy command's first word.

    Quotes and backslashes are removed first, so `pu''sh` counts as push."""
    for form in (text, re.sub(r"[\\'\"]", "", text.replace("\\\n", ""))):
        low = form.lower()
        if "push" in low:
            return True
        words = set(re.findall(r"[a-z0-9_.-]+", low))
        if "gh" in words or any(entry.split() and _base(entry.split()[0]).lower() in words for entry in deploy):
            return True
    return False


def _unreadable(text: str) -> bool:
    return bool(re.search(r"\$|`|<<|<\(|>\(", text)) or bool(re.search(r"(^|[\s;&|(])eval\b", text))


def _lex(text: str) -> list:
    """Operators as str, words as _Word. ValueError on an unterminated quote or a trailing backslash."""
    out: list = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r":
            i += 1
            continue
        if ch in _OPS:
            j = i
            while j < n and text[j] in _OPS:
                j += 1
            out.append(text[i:j])
            i = j
            continue
        start, value, plain, glob = i, [], True, False
        while i < n and text[i] not in " \t\r" and text[i] not in _OPS:
            ch = text[i]
            if ch == "\\":
                if i + 1 >= n:
                    raise ValueError("trailing backslash")
                if text[i + 1] != "\n":
                    value.append(text[i + 1])
                plain = False
                i += 2
            elif ch == "'":
                end = text.find("'", i + 1)
                if end < 0:
                    raise ValueError("unterminated quote")
                value.append(text[i + 1:end])
                plain = False
                i = end + 1
            elif ch == '"':
                j = i + 1
                while True:
                    if j >= n:
                        raise ValueError("unterminated quote")
                    if text[j] == '"':
                        break
                    if text[j] == "\\" and j + 1 < n and text[j + 1] in '"\\$`\n':
                        if text[j + 1] != "\n":
                            value.append(text[j + 1])
                        j += 2
                        continue
                    value.append(text[j])
                    j += 1
                plain = False
                i = j + 1
            else:
                if ch in "*?[]{}" or (ch == "=" and i == start):
                    glob = True
                value.append(ch)
                i += 1
        raw = text[start:i]
        out.append(_Word("".join(value), raw, plain, glob and raw not in _NOT_GLOBS))
    return out


def _simple_commands(text: str) -> list[list[_Word]]:
    """Split text into simple commands, dropping redirections. ValueError when it cannot be read."""
    commands: list[list[_Word]] = []
    current: list[_Word] = []
    tokens = _lex(text)
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if isinstance(tok, str):
            if "<" in tok or ">" in tok:
                if current and current[-1].value.isdigit():
                    current.pop()
                i += 2
                continue
            if current:
                commands.append(current)
            current = []
            i += 1
            continue
        current.append(tok)
        i += 1
    if current:
        commands.append(current)
    return commands


def _git(cwd: Path | None, *args: str) -> str | None:
    """Stdout of a read-only git command, stripped; None when it fails."""
    if cwd is None:
        return None
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    try:
        done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=10,
                              stdin=subprocess.DEVNULL, env=env)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip()


def _is_default(dst: str, defaults: set[str]) -> bool:
    """True when a push destination is, or could resolve to, a default branch."""
    name = re.sub(r"/+", "/", dst).strip("/")
    name = name.removeprefix("refs/heads/").removeprefix("heads/")
    names = {d.lower() for d in defaults}
    low = name.lower()
    return low in names or low.rsplit("/", 1)[-1] in names


def _subsequence(needle: list[str], hay: list[str]) -> bool:
    it = iter(hay)
    return all(any(word == want for word in it) for want in needle)


def _non_option(words: list[str]) -> list[str]:
    out, i = [], 0
    while i < len(words):
        word = words[i]
        if word.startswith("-"):
            i += 2 if word in _VALUE_GLOBALS else 1
            continue
        out.append(word)
        i += 1
    return out


class _Reader:
    def __init__(self, cwd: Path | None, deploy: list[str]):
        self.cwd = cwd
        self.deploy = [entry.split() for entry in deploy if entry.split()]
        self.deploy_raw = list(deploy)
        self.depth = 0
        self.risky: bool | None = None
        self.branch_changed = False

    def unsafe_if_risky(self) -> None:
        if self.risky:
            raise _Refuse(UNSAFE)

    def text(self, text: str) -> None:
        if self.risky is None:
            self.risky = _mentions_risk(text, self.deploy_raw)
        if "\\\n" in text or _unreadable(text):
            self.unsafe_if_risky()
            return
        try:
            commands = _simple_commands(text)
        except ValueError:
            self.unsafe_if_risky()
            return
        for words in commands:
            self.command(words)

    def command(self, words: list[_Word]) -> None:
        while words:
            first = words[0]
            if first.plain and first.value in _KEYWORDS:
                words = words[1:]
                continue
            match = _ASSIGN.match(first.raw)
            if match:
                if match.group(1).upper().startswith("GIT_"):
                    self.unsafe_if_risky()
                words = words[1:]
                continue
            break
        if not words:
            return
        head = words[0]
        if head.glob:
            raise _Refuse(UNSAFE)
        if not head.plain:
            self.unsafe_if_risky()
        name = _base(head.value)
        values = [w.value for w in words]
        self.deploy_check(values)
        if name in _DECLARE:
            if any(v.upper().startswith("GIT_") for v in values[1:]):
                self.unsafe_if_risky()
            return
        if name in _WRAPPERS or name in ("env", "nohup"):
            self.wrapper(name, words)
            return
        if name in ("cd", "pushd"):
            self.cd(values[1:])
            return
        if name in _SHELLS:
            self.shell(words)
            return
        if name == "git":
            self.git(words[1:], self.cwd, 0)
            return
        if name == "gh":
            self.gh(words[1:])
            return
        if name in _EXEC_HEADS or (name == "find" and _FIND_EXEC & set(values)):
            self.unsafe_if_risky()
            return
        if name == "find" or (name == "sed" and "-n" in values and not any(v.startswith("-i") for v in values)):
            return
        if name in _READ_ONLY or _INTERPRETER.fullmatch(name):
            return
        later = words[1:]
        if any(w.glob for w in later) or _mentions_risk(" ".join(w.raw + " " + w.value for w in later),
                                                         self.deploy_raw):
            self.unsafe_if_risky()

    def wrapper(self, name: str, words: list[_Word]) -> None:
        """Strip a wrapper and its options, then read the command it runs."""
        values = [w.value for w in words]
        if name == "command" and any(v in ("-v", "-V") for v in values[1:2]):
            return
        value_opts, skip = _WRAPPERS.get(name, (set(), 0))
        i = 1
        while i < len(words):
            word = values[i]
            if word == "--":
                i += 1
                break
            if not word.startswith("-") or word == "-":
                if name == "env" and _ASSIGN.match(words[i].raw):
                    if _ASSIGN.match(words[i].raw).group(1).upper().startswith("GIT_"):
                        self.unsafe_if_risky()
                    i += 1
                    continue
                break
            if name == "nohup":
                self.unsafe_if_risky()
            if name == "env":
                if word in ("-S", "--split-string") or word.startswith(("-S", "--split-string=")):
                    self.unsafe_if_risky()
                    return
                if word in ("-C", "--chdir") or word.startswith("--chdir="):
                    self.cwd = None
                if word in ("-u", "--unset", "-C", "--chdir", "-P"):
                    i += 2
                    continue
                i += 1
                continue
            i += 2 if word in value_opts else 1
        i += skip
        if i < len(words):
            self.command(words[i:])

    def cd(self, args: list[str]) -> None:
        args = [a for a in args if a not in ("-L", "-P", "--")]
        if not args or args[0] == "-" or args[0].startswith("~") or self.cwd is None:
            self.cwd = None
            return
        self.cwd = self.cwd / args[0]

    def shell(self, words: list[_Word]) -> None:
        """Read the text of `sh -c TEXT` (the -c anywhere among the options); a script or stdin is unreadable."""
        has_c = False
        i = 1
        while i < len(words):
            word = words[i].value
            if word == "--":
                i += 1
                break
            if word in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
                i += 2
                continue
            if word[:1] in ("-", "+") and len(word) > 1:
                if not word.startswith("--") and "c" in word[1:]:
                    has_c = True
                i += 1
                continue
            break
        if not has_c or i >= len(words):
            self.unsafe_if_risky()
            return
        self.depth += 1
        if self.depth > 5:
            raise _Refuse(UNSAFE)
        self.text(words[i].value)
        self.depth -= 1

    def deploy_check(self, values: list[str]) -> None:
        candidates = [values]
        for runner in _RUNNERS:
            if len(values) > len(runner) and _base(values[0]) == runner[0] and tuple(values[1:len(runner)]) == runner[1:]:
                rest = values[len(runner):]
                while rest and rest[0].startswith("-"):
                    rest = rest[1:]
                candidates.append(rest)
        for cand in candidates:
            if not cand:
                continue
            later = _non_option(cand[1:])
            for entry in self.deploy:
                if _base(cand[0]) == _base(entry[0]) and _subsequence(entry[1:], later):
                    raise _Refuse(DEPLOY)

    def git(self, args: list[_Word], cwd: Path | None, resolved: int) -> None:
        extra: list[str] = []
        i = 0
        while i < len(args):
            word = args[i].value
            if args[i].glob:
                self.unsafe_if_risky()
            if word == "-C":
                if i + 1 >= len(args):
                    return
                target = Path(args[i + 1].value)
                if target.is_absolute():
                    cwd = target
                elif cwd is not None:
                    cwd = cwd / target
                i += 2
            elif word == "-c":
                if i + 1 < len(args):
                    if _PROTECTED_KEY.fullmatch(args[i + 1].value.partition("=")[0]):
                        raise _Refuse(CONFIG)
                    extra += ["-c", args[i + 1].value]
                i += 2
            elif word.startswith("--config-env"):
                raise _Refuse(CONFIG)
            elif word in ("--git-dir", "--work-tree", "--namespace", "--exec-path"):
                extra += [w.value for w in args[i:i + 2]]
                i += 2
            elif word.startswith("-"):
                if word.startswith(("--git-dir=", "--work-tree=", "--namespace=")):
                    extra.append(word)
                i += 1
            else:
                break
        if i >= len(args):
            return
        sub_word, rest = args[i], args[i + 1:]
        if sub_word.glob:
            raise _Refuse(UNSAFE)
        if not sub_word.plain:
            self.unsafe_if_risky()
        sub = sub_word.value
        values = [w.value for w in rest]
        if sub == "push":
            if any(w.glob for w in rest):
                self.unsafe_if_risky()
            self.push(values, cwd, extra)
            return
        if sub == "config":
            self.git_config(values)
        elif sub == "remote" and values[:1] == ["set-head"]:
            raise _Refuse(CONFIG)
        elif sub == "symbolic-ref" and (len([v for v in values if not v.startswith("-")]) >= 2
                                        or "-d" in values or "--delete" in values):
            raise _Refuse(CONFIG)
        elif ((sub == "submodule" and "foreach" in values) or (sub == "bisect" and "run" in values)
              or (sub == "rebase" and any(v in ("-x", "--exec") or v.startswith(("--exec=", "-x")) for v in values))):
            self.unsafe_if_risky()
        if sub in _GIT_KNOWN:
            if sub not in _GIT_KEEPS_BRANCH:
                self.branch_changed = True
            return
        self.branch_changed = True
        alias = _git(cwd, *extra, "config", "--get", f"alias.{sub}")
        if not alias:
            self.unsafe_if_risky()
            return
        if resolved >= 1:
            raise _Refuse(UNSAFE)
        if alias.startswith("!"):
            if _mentions_risk(alias, self.deploy_raw):
                raise _Refuse(UNSAFE)
            return
        try:
            words = [_Word(w, w) for w in shlex.split(alias)]
        except ValueError:
            raise _Refuse(UNSAFE)
        self.git(words + rest, cwd, resolved + 1)

    def git_config(self, values: list[str]) -> None:
        """Refuse a `git config` write of a key that decides where a push goes."""
        if not any(_PROTECTED_KEY.fullmatch(v) for v in values):
            return
        reads = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l"}
        writes = {"--unset", "--unset-all", "--add", "--replace-all", "--rename-section", "--remove-section",
                  "--edit", "-e"}
        positional, i = [], 0
        while i < len(values):
            word = values[i]
            if word in ("--file", "-f", "--blob", "--type", "--default", "--comment", "--value"):
                i += 2
                continue
            if not word.startswith("-"):
                positional.append(word)
            i += 1
        if reads & set(values) or positional[:1] in (["get"], ["list"]):
            return
        if len(positional) == 1 and not writes & set(values):
            return
        raise _Refuse(CONFIG)

    def defaults(self, cwd: Path | None, extra: list[str]) -> set[str]:
        names = set(_DEFAULTS)
        refs = _git(cwd, *extra, "for-each-ref", "--format=%(refname) %(symref)", "refs/remotes/")
        for line in (refs or "").splitlines():
            ref, _, sym = line.partition(" ")
            if ref.endswith("/HEAD") and sym:
                prefix = ref[: -len("HEAD")]
                if sym.startswith(prefix):
                    names.add(sym[len(prefix):])
        init = _git(cwd, *extra, "config", "--get", "init.defaultBranch")
        if init:
            names.add(init)
        return names

    def push_option(self, word: str) -> int:
        """How many words an allowed push option takes (1 or 2); refuses any other option."""
        if word.startswith("--"):
            name = word.split("=", 1)[0]
            if name in _PUSH_LONG_OK:
                return 2 if name == "--push-option" and "=" not in word else 1
            if any(full.startswith(name) for full in _FORCE_OPTS):
                raise _Refuse(FORCE_PUSH)
            if any(full.startswith(name) for full in _DELETE_OPTS):
                raise _Refuse(DELETE_PUSH)
            raise _Refuse(PUSH_OPTION)
        letters = word[1:]
        if "f" in letters:
            raise _Refuse(FORCE_PUSH)
        if "d" in letters:
            raise _Refuse(DELETE_PUSH)
        for at, letter in enumerate(letters):
            if letter not in _PUSH_SHORT_OK:
                raise _Refuse(PUSH_OPTION)
            if letter == "o":
                return 2 if at == len(letters) - 1 else 1
        return 1

    def push(self, args: list[str], cwd: Path | None, extra: list[str]) -> None:
        positional: list[str] = []
        tags = False
        i = 0
        while i < len(args):
            word = args[i]
            if word == "--":
                positional += args[i + 1:]
                break
            if word.startswith("-") and len(word) > 1:
                tags = tags or word == "--tags"
                i += self.push_option(word)
                continue
            positional.append(word)
            i += 1
        remote = positional.pop(0) if positional else None
        refspecs = positional
        if remote and (_git(cwd, *extra, "config", "--get-all", f"remote.{remote}.push")
                       or _git(cwd, *extra, "config", "--get", f"remote.{remote}.mirror")):
            raise _Refuse(UNKNOWN_BRANCH)
        defaults = self.defaults(cwd, extra)
        for spec in refspecs:
            if spec.startswith("+"):
                raise _Refuse(FORCE_PUSH)
            if "*" in spec:
                raise _Refuse(UNKNOWN_BRANCH)
            src, colon, dst = spec.partition(":")
            if colon and not src:
                raise _Refuse(DELETE_PUSH)
            if not dst:
                dst = src
            if re.sub(r"/+", "/", dst).startswith("refs/tags/"):
                continue
            if dst in ("HEAD", "@"):
                dst = self.current(cwd, extra)
            if _is_default(dst, defaults):
                raise _Refuse(DEFAULT_PUSH)
        if refspecs or tags:
            return
        current = self.current(cwd, extra)
        if current in defaults:
            raise _Refuse(DEFAULT_PUSH)
        if (_git(cwd, *extra, "config", "--get", "push.default") or "").lower() == "matching":
            raise _Refuse(DEFAULT_PUSH)
        merge = _git(cwd, *extra, "config", "--get", f"branch.{current}.merge")
        if merge and _is_default(merge, defaults):
            raise _Refuse(DEFAULT_PUSH)

    def current(self, cwd: Path | None, extra: list[str]) -> str:
        """The current branch; refused when it cannot be read or an earlier command may have changed it."""
        if self.branch_changed:
            raise _Refuse(UNKNOWN_BRANCH)
        name = _git(cwd, *extra, "rev-parse", "--abbrev-ref", "HEAD")
        if not name or name == "HEAD":
            raise _Refuse(UNKNOWN_BRANCH)
        return name

    def gh(self, args: list[_Word]) -> None:
        words: list[str] = []
        i = 0
        while i < len(args):
            word = args[i].value
            if args[i].glob:
                self.unsafe_if_risky()
            if word in ("-R", "--repo"):
                i += 2
                continue
            if word.startswith("--repo=") or (word.startswith("-R") and not word.startswith("--")):
                i += 1
                continue
            if not word.startswith("-") and not args[i].plain and len([w for w in words if not w.startswith("-")]) < 2:
                self.unsafe_if_risky()
            words.append(word)
            i += 1
        plain = [w for w in words if not w.startswith("-")]
        if not plain:
            return
        sub = plain[0]
        second = plain[1] if len(plain) > 1 else ""
        if sub not in _GH_KNOWN:
            raise _Refuse(GH_UNKNOWN)
        if sub == "pr" and second == "merge":
            raise _Refuse(PR_MERGE)
        if sub == "release":
            raise _Refuse(RELEASE)
        if sub == "workflow" and second == "run":
            raise _Refuse(WORKFLOW)
        if sub == "api":
            self.gh_api(words)

    def gh_api(self, words: list[str]) -> None:
        method = None
        fields: list[str] = []
        i = 0
        while i < len(words):
            word = words[i]
            if word in ("-X", "--method"):
                method = words[i + 1] if i + 1 < len(words) else ""
                i += 2
                continue
            if word in ("-f", "-F", "--field", "--raw-field", "--input"):
                fields.append(words[i + 1] if i + 1 < len(words) else "")
                i += 2
                continue
            if word.startswith("--method="):
                method = word.split("=", 1)[1]
            elif word.startswith("-X"):
                method = word[2:]
            elif word.startswith(("--field=", "--raw-field=", "--input=")):
                fields.append(word.split("=", 1)[1])
            elif word[:2] in ("-f", "-F") and len(word) > 2:
                fields.append(word[2:])
            i += 1
        if "graphql" in words and any("mutation" in f.lower() or "@" in f for f in fields):
            raise _Refuse(API_WRITE)
        if method is not None:
            if method.upper() != "GET":
                raise _Refuse(API_WRITE)
            return
        if fields:
            raise _Refuse(API_WRITE)


def refusal(command: str, cwd: Path, deploy_commands: list[str] = ()) -> str:
    """"" when the Bash command is allowed, else one sentence that starts with "EV: " and names the rule."""
    try:
        if not isinstance(command, str):
            return UNSAFE
        reader = _Reader(Path(cwd) if cwd else None, list(deploy_commands or ()))
        reader.text(command)
        return ""
    except _Refuse as refused:
        return str(refused)
    except Exception as error:
        return f"EV: the guard failed ({type(error).__name__}), so the command is refused."


TALK_COMMANDS = ("begin", "answer", "collaborator", "skip")
# A talk turn is not a live session, so its one scope subagent runs in the foreground (design 3.4, S1). The CLI
# names that tool Agent (Task in older versions); the scout's own tool calls meet this same guard.
TALK_SUBAGENT_TOOLS = ("Agent", "Task")
TALK_TOOLS = ("Bash", "Read", "Glob", "Grep", "Skill", "Agent")
_TALK_UNSAFE = set(";&|()<>\n\r`$\\{}*?![]~#")


def talk_refusal(command: str) -> str:
    """Talk mode (before a project starts): the one allowed shape is `ev pi begin|answer|collaborator|skip <words>`,
    with no
    shell operator, expansion, redirect or glob anywhere in the text. "" when allowed, else the message."""
    text = str(command or "").strip()
    bad = sorted({c for c in text if c in _TALK_UNSAFE})
    if bad:
        return ("EV: talk mode allows only `ev pi begin|answer|collaborator|skip ...`, with no shell characters "
                f"({' '.join(repr(c) for c in bad)}). The command is refused.")
    try:
        words = shlex.split(text)
    except ValueError:
        return "EV: talk mode could not read the command, so it is refused."
    if len(words) < 3 or words[0] != "ev" or words[1] != "pi" or words[2] not in TALK_COMMANDS:
        return ("EV: talk mode allows only `ev pi begin|answer|collaborator|skip ...`: you can read the repos and "
                "talk, not change anything. The command is refused.")
    return ""


def talk_subagent(tool_input) -> tuple[int, str]:
    """The talk's one scope subagent runs in the foreground, in the talk's own folder (design 3.4, S1): (0, "") for
    an input with no `run_in_background: true` and no `isolation`, else (2, a message that names the field)."""
    if not isinstance(tool_input, dict):
        return 2, "EV: the subagent input is not an object, so it is refused."
    if tool_input.get("run_in_background") is True:
        return 2, ("EV: run_in_background: a talk turn runs its scope subagent in the foreground, so the call is "
                   "refused.")
    if "isolation" in tool_input:
        return 2, "EV: isolation: a talk turn's scope subagent runs with no isolation, so the call is refused."
    return 0, ""


def slack_hook(stdin_text: str, tools: list[str], channel: str) -> tuple[int, str]:
    """The PreToolUse hook of a Slack one-shot session (owner ruling 2026-12-03, review call 4: "yes"): (0, "")
    only for a tool of the session's own set (`tools`: the read tools, or the send tool) called with
    `channel_id` equal to the gate's channel; every other call, and any input that cannot be read, is
    (2, message)."""
    try:
        data = json.loads(stdin_text)
    except (ValueError, TypeError):
        return 2, "EV: the hook input is not JSON, so the call is refused."
    try:
        if not isinstance(data, dict):
            return 2, "EV: the hook input is not a JSON object, so the call is refused."
        allowed = {t for t in tools or () if isinstance(t, str) and t}
        name = data.get("tool_name")
        if name not in allowed:
            return 2, f"EV: this Slack session has no tool {name!r}, so it is refused."
        tool_input = data.get("tool_input")
        given = tool_input.get("channel_id") if isinstance(tool_input, dict) else None
        if not isinstance(channel, str) or not channel or given != channel:
            return 2, f"EV: this Slack session may use only the gate's channel, not {given!r}; refused."
        return 0, ""
    except Exception as error:
        return 2, f"EV: the guard failed ({type(error).__name__}), so the call is refused."


def hook(stdin_text: str, deploy_commands: list[str] = (), talk: bool = False) -> tuple[int, str]:
    """(0, "") to allow the tool call, (2, message) to refuse it. Reads the PreToolUse JSON input. With `talk`,
    any tool but Read, Glob, Grep, Skill and the subagent tool (Agent, or Task; in the foreground and with no
    isolation) is refused, and Bash only runs `ev pi begin|answer|collaborator|skip`."""
    try:
        data = json.loads(stdin_text)
    except (ValueError, TypeError):
        return 2, "EV: the hook input is not JSON, so the command is refused."
    try:
        if not isinstance(data, dict):
            return 2, "EV: the hook input is not a JSON object, so the command is refused."
        if talk and data.get("tool_name") in TALK_SUBAGENT_TOOLS:
            return talk_subagent(data.get("tool_input"))
        if talk and data.get("tool_name") not in TALK_TOOLS:
            return 2, f"EV: talk mode has no tool {data.get('tool_name')!r}, so it is refused."
        if data.get("tool_name") != "Bash":
            return 0, ""
        tool_input = data.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if not isinstance(command, str):
            return 2, "EV: the Bash input has no command string, so it is refused."
        if talk:
            refused = talk_refusal(command)
            return (2, refused) if refused else (0, "")
        cwd = data.get("cwd")
        message = refusal(command, Path(cwd) if isinstance(cwd, str) and cwd else Path.cwd(), deploy_commands)
        return (2, message) if message else (0, "")
    except Exception as error:
        return 2, f"EV: the guard failed ({type(error).__name__}), so the command is refused."


DESK_TOOLS = ("Read", "Glob", "Grep", "Bash")
DESK_COMMANDS = ("forward", "compact", "collaborator", "skip")
MAX_WALK = 20000


def _inside(path: Path, roots: list[Path]) -> bool:
    return any(path == root or root in path.parents for root in roots)


def _blocked_part(path: Path, roots: list[Path], blocked: set[str]) -> str:
    """The first blocked part in the path below its root (or in the root itself), or ""."""
    return next((part for part in path.parts if part in blocked), "")


def _blocked_below(folder: Path, blocked: set[str]) -> str:
    """A blocked folder somewhere under `folder` (a search there would read it), "" when none; "?" when the walk
    is too large to tell (fail closed)."""
    count = 0
    for here, dirs, files in os.walk(folder):
        count += len(dirs) + len(files)
        if count > MAX_WALK:
            return "?"
        hit = next((d for d in dirs if d in blocked), "")
        if hit:
            return str(Path(here) / hit)
    return ""


def read_refusal(data: dict, roots: list[Path], blocked: list[str], who: str) -> str:
    """The read part of a locked read-only session's PreToolUse rule (the front desk, the checkpoint review): ""
    when allowed, else the message, which names `who`. Read, Glob and Grep only on paths inside `roots` (symlinks
    resolved), with no blocked part, and a search only in a folder with no blocked folder under it. A path in EV's
    state dir is refused unless it is inside a root that is itself in the state dir; the CLI's config folder is
    always refused, and so is a search in a folder that holds either. The caller checks the tool name first."""
    name = data.get("tool_name")
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    roots = [Path(r).resolve() for r in roots if r]
    blocked_set = {str(b) for b in blocked or () if b}
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) and data.get("cwd") else ""
    key = "file_path" if name == "Read" else "path"
    given = tool_input.get(key)
    if name == "Read" and not (isinstance(given, str) and given):
        return "EV: Read needs a file_path."
    if not isinstance(given, str) or not given:
        given = cwd
    if not given:
        return f"EV: {name} needs a path inside the folders {who} may read."
    target = Path(given) if Path(given).is_absolute() else Path(cwd or "/nonexistent") / given
    try:
        target = target.resolve()
    except (OSError, RuntimeError):
        return "EV: the path cannot be read, so it is refused."
    try:
        home, config_dir = paths.home().resolve(), paths.claude_dir().resolve()
    except (OSError, RuntimeError):
        return "EV: the state dir cannot be read, so the call is refused."
    if not _inside(target, roots):
        return f"EV: {target} is outside the folders {who} may read; refused."
    if _inside(target, [config_dir]):
        return f"EV: {target} is in the CLI's config folder; refused."
    if _inside(target, [home]) and not _inside(target, [r for r in roots if _inside(r, [home])]):
        return f"EV: {target} is in EV's state dir, outside the folders {who} may read; refused."
    part = _blocked_part(target, roots, blocked_set)
    if part:
        return f"EV: {target} is in a blocked folder ({part}); refused."
    for field in ("pattern", "glob") if name in ("Glob", "Grep") else ():
        value = tool_input.get(field)
        if name == "Grep" and field == "pattern":
            continue
        if isinstance(value, str) and (value.startswith(("/", "~")) or ".." in value
                                       or any(b in re.split(r"[/\\]", value) for b in blocked_set)):
            return f"EV: the {field} {value!r} may leave the folder or name a blocked folder; refused."
    if name in ("Glob", "Grep") and target.is_dir():
        if any(target in inner.parents for inner in (home, config_dir)):
            return f"EV: {target} holds EV's state dir or the CLI's config folder; search a narrower folder."
        below = _blocked_below(target, blocked_set)
        if below:
            return (f"EV: {target} holds a blocked folder ({below}); search a narrower folder."
                    if below != "?" else f"EV: {target} is too large to check for blocked folders; search a "
                                         "narrower folder.")
    return ""


def read_hook(stdin_text: str, refusal, who: str = "") -> tuple[int, str]:
    """(0, "") to allow, (2, message) to refuse one tool call of a locked session: `refusal(data) -> str` decides;
    input that cannot be read, and a refusal that fails, refuse the call (fail closed). `who` names the session in
    the message for input that is not JSON."""
    try:
        data = json.loads(stdin_text)
    except (ValueError, TypeError):
        return 2, (f"EV: the hook input is not JSON; {who} call is refused." if who
                   else "EV: the hook input is not JSON, so the call is refused.")
    try:
        if not isinstance(data, dict):
            return 2, "EV: the hook input is not a JSON object, so the call is refused."
        message = refusal(data)
        return (0, "") if not message else (2, message)
    except Exception as error:
        return 2, f"EV: the guard failed ({type(error).__name__}), so the call is refused."


def desk_refusal(data: dict, roots: list[Path], blocked: list[str]) -> str:
    """The front desk's PreToolUse rule (owner ruling 2026-12-03: the same read access for everyone: EV records and
    the project's experiment folder, read-only; `blocked_parts` stay closed). "" when allowed, else the message.
    Read, Glob and Grep as `read_refusal` (the desk folder and the experiment folder); Bash only
    `ev desk forward|compact|collaborator|skip <words>` with no shell character. Every other tool is refused."""
    name = data.get("tool_name")
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    if name not in DESK_TOOLS:
        return f"EV: the front desk has no tool {name!r}; it only reads the records and the experiment folder."
    if name == "Bash":
        command = tool_input.get("command")
        text = str(command or "").strip()
        bad = sorted({c for c in text if c in _TALK_UNSAFE})
        try:
            words = shlex.split(text) if not bad else []
        except ValueError:
            words = []
        if bad or len(words) < 3 or words[:2] != ["ev", "desk"] or words[2] not in DESK_COMMANDS:
            return ("EV: the front desk may run only `ev desk forward|skip --reply <ref>`, "
                    "`ev desk collaborator add|remove <user id> --reply <ref>` or `ev desk compact`.")
        return ""
    return read_refusal(data, roots, blocked, "the front desk")


def desk_hook(stdin_text: str, roots: list[Path], blocked: list[str]) -> tuple[int, str]:
    """(0, "") to allow, (2, message) to refuse a front-desk tool call; input that cannot be read is refused."""
    return read_hook(stdin_text, lambda data: desk_refusal(data, roots, blocked), "the front desk")


CHECKPOINT_TOOLS = ("Read", "Glob", "Grep")


def checkpoint_refusal(data: dict, roots: list[Path], blocked: list[str]) -> str:
    """The checkpoint review's PreToolUse rule (design section 5.4, 10.1): Read, Glob and Grep only, as
    `read_refusal` on its roots (the experiment folder and its snapshot folder). Every other tool, Bash too, is
    refused."""
    name = data.get("tool_name")
    if name not in CHECKPOINT_TOOLS:
        return f"EV: the checkpoint review has no tool {name!r}; it only reads its snapshot and the experiment folder."
    return read_refusal(data, roots, blocked, "the checkpoint review")
