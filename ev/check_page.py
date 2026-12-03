"""Load the queue page in a headless browser and check what it shows.

Run:  python3 -m ev.check_page
It sets EV_HOME to a temp folder, makes a temp git repo, starts the server on a spare port (port 0), loads the
page for each scene and reads the page after its script ran. It never touches the real state dir.
Exit 0 when every check passes; 1 when one fails or no browser is found.
"""
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from ev import asks, config, items, paths, rows, server

NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "brave-browser",
         "microsoft-edge")
MAC_APPS = (("Google Chrome.app", "Google Chrome"), ("Chromium.app", "Chromium"),
            ("Brave Browser.app", "Brave Browser"), ("Microsoft Edge.app", "Microsoft Edge"))
SOURCE = "# Tide tables\nHigh tide at the north pier came 12 minutes late.\nThe gauge was read twice a day.\n"
ITEM = {"gate": "slack:tides", "author_id": "U0007", "author": "Robin",
        "text": "Is the north pier tide table still right after the dredging?", "link": "https://example.org/thread/7"}
PLANNED = {
    "kind": "close", "level": "planned",
    "ask": "Close the tide round or read one more week?", "why_now": "The gauge check ran today.",
    "question": "Is the north pier tide late?", "answer_so_far": "Probably yes, by 12 minutes.", "sure": "moderate",
    "reversible": "yes", "touches": "local",
    "choices": [
        {"key": "Close", "text": "Close the round.", "consequence": "The work stops here.", "usd": 0},
        {"key": "Continue", "text": "Read one more week.", "consequence": "You get one more week.", "usd": 2.5},
        {"key": "Look", "text": "Look for the cause.", "consequence": "You learn the cause.", "usd": "not known",
         "note": "No price is on record."},
    ],
    "pick": "Continue", "why": "One more week settles it.", "would_change": "A cost above the budget.",
    "pick_sure": "moderate", "pick_by": "pi",
    "rests_on": [
        {"type": "claim", "text": "The tide came late.", "path": "notes/tides.md", "lines": "2-3",
         "gloss": "12 minutes late, read twice a day.", "sure": "strong"},
        {"type": "open", "text": "The cause of the delay is not known."},
    ],
    "by": "pi",
}
failures: list[str] = []


def expect(ok: bool, what: str) -> None:
    print(("ok    " if ok else "FAIL  ") + what)
    if not ok:
        failures.append(what)


def find_browser() -> str | None:
    """A Chromium-family browser: on PATH, else in the usual macOS app folders."""
    for name in NAMES:
        found = shutil.which(name)
        if found:
            return found
    for folder in (Path("/Applications"), Path.home() / "Applications"):
        for app, binary in MAC_APPS:
            path = folder / app / "Contents" / "MacOS" / binary
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    return None


def dump(browser: str, port: int, hash_part: str = "") -> str:
    """The page's DOM after its script ran."""
    with tempfile.TemporaryDirectory() as profile:
        out = subprocess.run(
            [browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
             f"--user-data-dir={profile}", "--virtual-time-budget=4000", "--window-size=1600,1000", "--dump-dom",
             f"http://127.0.0.1:{port}/" + (f"#{hash_part}" if hash_part else "")],
            capture_output=True, text=True, timeout=90)
    return html.unescape(out.stdout)


def words(dom: str) -> str:
    """The text of the page as drawn: no script, no style, no tags, single spaces."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)[\s\S]*?</\1>", "", dom))).strip()


def body(dom: str) -> str:
    """The DOM before the page script."""
    return dom.split("<script>")[0]


def chip(kind: str, text: str) -> re.Pattern:
    """A chip of one kind with this text (tokens.css 3.12)."""
    return re.compile(rf'<span class="chip {kind}"[^>]*>(?:<span class="cells"[\s\S]*?</span>)?(?:<span class="t">)?{re.escape(text)}<')


def is_hidden(dom: str, element_id: str) -> bool:
    tag = re.search(rf'<[a-z]+[^>]*\bid="{element_id}"[^>]*>', dom)
    return bool(tag) and " hidden" in tag.group(0)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
                   cwd=repo, check=True, capture_output=True)


class Scene:
    """One temp state dir, one temp git repo, one server on a spare port."""

    def __enter__(self) -> "Scene":
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.old_home = os.environ.get("EV_HOME")
        os.environ["EV_HOME"] = str(root / "home")
        self.repo = root / "tide-repo"
        (self.repo / "notes").mkdir(parents=True)
        (self.repo / "notes" / "tides.md").write_text(SOURCE)
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.name", "Check")
        _git(self.repo, "config", "user.email", "check@example.org")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "first")
        cfg = config.load()
        cfg["repos"] = [str(self.repo)]
        problems = config.save(cfg)
        assert not problems, problems
        self.cfg = config.load()
        self.httpd = server.make_server(0)
        self.port = self.httpd.server_port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *args) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.old_home is None:
            os.environ.pop("EV_HOME", None)
        else:
            os.environ["EV_HOME"] = self.old_home
        self.tmp.cleanup()

    def intake(self, ref: str) -> dict:
        status, ask = items.add_item_with_intake({**ITEM, "ref": ref})
        assert status == 200, ask
        return ask

    def project(self) -> dict:
        ask = self.intake("seed")
        status, answer = rows.end_ask(ask["id"], "answer", "accept", "", by="owner", via="page")
        assert status == 200, answer
        status, project = items.accept(ask, answer, self.cfg)
        assert status == 200, project
        return project

    def add(self, ask: dict) -> dict:
        status, row = asks.add(ask)
        assert status == 200, row
        return row


def check_scene(browser: str) -> None:
    page = (Path(server.__file__).resolve().parent / "web" / "queue.html").read_text()
    expect(not re.search(r"innerHTML|insertAdjacentHTML|outerHTML|document\.write", page), "the page source builds the DOM only")

    print("A scene: an intake, a planned ask with a proxy pick, an interrupt, no runner:")
    with Scene() as scene:
        project = scene.project()
        intake = scene.intake("1700.07")
        planned = scene.add({**PLANNED, "project": project["id"]})
        stop = scene.add(asks.runner_ask(project["id"], "stopped", "The agent wrote no status.",
                                         "No status after the last turn."))
        agent = scene.add({**PLANNED, "project": project["id"], "kind": "direction",
                           "ask": "Read the south pier too?"})
        rows.append(paths.picks(), {"ask_id": planned["id"], "pick": "Look", "why": "The cause decides the table.",
                                    "would_change": "A price for the survey.", "sure": "weak", "ask_instead": "no",
                                    "skill": "decide", "error": "", "at": rows.now()})
        items.add_finding(project["id"], "The north pier tide runs 12 minutes late.", "strong", "notes/tides.md:2", "pi")

        dom = dump(browser, scene.port)
        expect(not is_hidden(dom, "app") and is_hidden(dom, "calm"), "the three panes show, and no empty state")
        expect(bool(chip("stop", "1 stopped").search(dom)) and bool(chip("need", "3 waiting").search(dom)),
               "the queue counts asks by level: 1 stopped, 3 waiting")
        expect(stop["ask"] in body(dom) and '<span class="req">needed</span>' in dom, "the interrupt is first and needs a reason")
        expect(bool(chip("runner-off", "runner off").search(dom)), "the bar says runner off with no heartbeat")

        dom = dump(browser, scene.port, f"ask={planned['id']}")
        fields = {
            "the ask": PLANNED["ask"], "why now": "Why now: </b>" + PLANNED["why_now"], "the question": PLANNED["question"],
            "so far": PLANNED["answer_so_far"], "the proxy pick label": chip("who proxy", "Proxy pick"),
            "the proxy's pick": "<h3>Look</h3>", "the proxy's reason": "Why: </b>The cause decides the table.",
            "the pick marked on its choice": re.compile(r'data-key="Look"[\s\S]*?<span class="chip who proxy"[^>]*><span class="t">Proxy pick<'),
            "a claim": chip("src", "Claim"), "the copied line": "High tide at the north pier came 12 minutes late.",
            "an open point": chip("unknown", "Not known"), "a cost": chip("cost", "$2.50"),
            "a cost not known": chip("unknown", "not known"),
        }
        for name, text in fields.items():
            expect(bool(text.search(dom)) if isinstance(text, re.Pattern) else text in dom, f"planned card: {name}")
        expect("Agent pick" not in words(body(dom)), "the proxy pick replaces the agent pick")
        expect(is_hidden(dom, "chat-body") and "Chat" in words(body(dom)), "the chat is there and collapsed")

        dom = dump(browser, scene.port, f"ask={planned['id']}&chat")
        expect(not is_hidden(dom, "chat-body") and "No agent yet" in words(body(dom)), "the chat says No agent yet")
        expect(bool(re.search(r'<textarea id="chat-text"[^>]*disabled', dom)), "the chat box is disabled with no agent")

        dom = dump(browser, scene.port, f"ask={agent['id']}")
        expect(bool(chip("who pi", "Agent pick").search(dom)) and "Proxy pick" not in words(body(dom)),
               "an agent's own pick is labelled Agent pick")

        dom = dump(browser, scene.port, f"ask={intake['id']}")
        expect(ITEM["text"] in dom and bool(re.search(r'<blockquote id="request-text">', dom)), "intake card: the request, quoted")
        expect("From Robin" in words(body(dom)) and f'href="{ITEM["link"]}"' in dom, "intake card: author and link")
        expect(bool(re.search(r'<input[^>]*id="budget"[^>]*value="5"', dom)), "intake card: the budget, prefilled")
        expect(is_hidden(dom, "repo-field"), "intake card: no repo choice with one repo")
        expect('id="pick"' not in body(dom), "intake card: no pick line")
        expect('id="chat"' not in body(dom), "intake card: no chat")

        status, question = items.raise_ask(asks.question_ask(
            project["id"], "Which pier does the request mean: north or south?",
            "The two piers have different gauges.", "pi"), items.AGENT)
        assert status == 200, question
        dom = dump(browser, scene.port, f"ask={question['id']}")
        expect('id="question-card"' in dom and "Which pier does the request mean: north or south?" in dom,
               "question card: the question")
        expect("Why: </b>The two piers have different gauges." in dom, "question card: the why")
        expect(bool(re.search(r'<textarea id="reply"', dom)) and bool(re.search(r'<button[^>]*id="record"', dom)),
               "question card: a reply box and Record")
        expect('id="reason"' not in body(dom) and 'id="choices"' not in body(dom),
               "question card: no reason box and no choices")
        status, intake_question = items.raise_ask(asks.question_ask(
            "intake", "Which year of tide tables?", "The tables change each year.", "runner",
            item_id=intake["item_id"]), items.RUNNER)
        assert status == 200, intake_question
        dom = dump(browser, scene.port, f"ask={intake_question['id']}")
        expect("Which year of tide tables?" in dom and 'id="chat"' not in body(dom),
               "question card of an item that is not accepted: the question, no chat")

        rows.write_json(paths.heartbeat(), {"at": rows.now(), "tick": 1, "pid": 1})
        rows.append(paths.agent_sessions(), {"session_id": project["session_id"], "project": project["id"],
                                             "purpose": "start", "at": rows.now()})
        items.add_chat(project["id"], "owner", "Why the north pier first?")
        dom = dump(browser, scene.port, f"ask={planned['id']}&chat")
        expect("runner off" not in words(body(dom)), "no runner off with a fresh heartbeat")
        expect("No agent yet" not in words(body(dom)) and bool(chip("state queued", "queued").search(dom)),
               "with a session the chat is open and shows a queued message")
        expect("Why the north pier first?" in dom, "the chat message shows")
        items.add_event("", project["id"], "chat", "Reply in Slack from Robin.", ITEM["gate"], "reply:1700.09")
        items.add_event("", project["id"], "chat", items.CHAT_MIRROR, items.PAGE)
        dom = dump(browser, scene.port, f"ask={planned['id']}&chat")
        expect(bool(re.search(r'<li class="cm-ev"[^>]*>\s*<span class="chip src"[^>]*><span class="t">Slack<', dom))
               and "Reply in Slack from Robin." in dom, "the chat shows an event line with the surface it came from")
        expect(items.CHAT_MIRROR not in dom, "an event that came from the page is no line on the page")

        dom = dump(browser, scene.port, "answers")
        expect(not is_hidden(dom, "answersview") and "<h1>Answers</h1>" in dom, "the answers view opens (key a)")
        expect(bool(re.search(r"<b>accept</b>", dom)) and "via page" in words(body(dom)), "an answer row: key and via")
        dom = dump(browser, scene.port, "findings")
        expect(not is_hidden(dom, "findingsview") and "The north pier tide runs 12 minutes late." in dom,
               "the findings view opens (key f)")
        dom = dump(browser, scene.port, "spend")
        expect(not is_hidden(dom, "spendview") and "<h1>Spend and agents</h1>" in dom, "the spend view opens (key s)")

        with paths.asks().open("a") as out:
            out.write("{not json\n")
        dom = dump(browser, scene.port)
        expect("Cannot tell what needs you: asks.jsonl line 8" in dom, "the bad-line state names the file and the line")
        expect("Nothing in the asks" not in body(dom) and is_hidden(dom, "app"), "the bad-line state shows no empty state")

    print("No ask:")
    with Scene() as scene:
        dom = dump(browser, scene.port)
        expect('<h1 id="empty">Nothing in the asks.</h1>' in dom and is_hidden(dom, "app"), "the empty state")


def main() -> int:
    browser = find_browser()
    if browser is None:
        print("No browser found: page checks skipped.")
        return 1
    check_scene(browser)
    print(f"\n{len(failures)} failed" if failures else "\nEvery page check passed.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
