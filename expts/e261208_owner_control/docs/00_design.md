# EV 0.4.4 "owner control": close, restart, tables, scope — design

v3 (2026-12-08) — owner ask 5 added mid-build (files in Slack threads, section 3.5); talk scout runs in the
foreground and `driver.talk_opts` must allow the Agent tool (found by the prompt builder).
v2 (2026-12-08) — after the design review (`01_design_review.md`) and the second round of owner
rulings: owner words handled by code, scope moved into the talk, `scope` ask kind / `ev pi close` /
finding-table field / `closed_thread_days` / `restarts` counter / scope gate / `tables.py` deleted.
v1 (2026-12-08) — first draft.

Four owner asks, 2026-12-08:

1. EV must not be able to close a research project.
2. A closed project can be restarted.
3. Results can be printed as tables in Slack.
4. EV clears all unknowns with the owner early, with a subagent that scopes them, so the research
   runs broadly autonomous once it starts.

Code base read: EV 0.4.3 = commit `51d3617` (branch `p7-rulings-main`, worktree
`/Users/jet/Projects/EV-p7`), which is what runs (`~/.claude/plugins/cache/ev-market/ev/0.4.3`,
byte-identical `ev/`). All `file:line` anchors are in that tree.

**Threat model (stated because the review asked).** EV guards against an agent that is *mistaken*
(misreads a reply, decides the work is finished), not one that is *hostile*. A PI runs as the
owner's OS user with Bash: it can read `~/.ev/page_token`, fetch the page, or write the row files.
That is unchanged and out of scope here; it is recorded in the ledger as an accepted limit.

## 0. Repo facts (Phase 0)

| fact | value | anchor |
|---|---|---|
| live version | 0.4.3, runner alive 2026-12-08 | `~/.ev/heartbeat.json` |
| `main` | 0.4.2 (`3758d81`); 0.4.3 is 2 commits ahead on `p7-rulings-main` | `git log main..p7-rulings-main` |
| `p5-readable-text` (`4ea8ba4`) | based on 0.4.1, unmerged, owner-approved text; adds `mrkdwn()` on the API path and the prompt line "no tables" | p5 `ev/channels/slack_api.py:185`, p5 `ev/prompts/pi.md:13` |
| merge p7 + p5 | 6 conflicts: `README.md`, `docs/00_design.md`, `ev/prompts/desk.md`, `ev/prompts/talk.md`, `ev/runner.py`, `ev/web/queue.html` | `git merge-tree --write-tree p7-rulings-main p5-readable-text` |
| tests | 1065 `def test_` in `tests/*.py` on 0.4.3; stdlib `unittest`, no network | `README.md:143` |
| Slack path in use | bot token (`~/.ev/slack_bot_token`) → `SlackViaApi`; bot messages are dropped from reads by bot id | `ev/channels/slack_api.py:339`, `:212-216` |
| bot scopes | `channels:history, groups:history, channels:read, groups:read, chat:write, users:read` | `ev/channels/slack_api.py:5` |
| project states | `talk, start, run, done, stopped`; `set_project` has no transition rules | `ev/items.py:42`, `:386-400` |
| who ends an ask | end rows carry `by` (`owner`, `agent`, `pi`, `runner`) and `via` | `ev/rows.py:231-261`, `ev/runner.py:903-905` |
| answers with free text | only kind `question` | `ev/rows.py:231-233` |
| agent env | a PI has `EV_TOKEN`, a desk `EV_DESK_TOKEN` | `ev/driver.py:415`, `:546` |

### Signatures this design touches (quoted from source)

```python
# ev/runner.py
def close(project: str, kind: str, ref: str) -> None:                      # :990
def close_if_done(project: str, since: float) -> bool:                     # :1007
def _plan(row: dict, cfg: dict, driver, snap: _Snapshot):                  # :859
def _open_threads(name: str) -> list[str]:                                 # :266
def close_post(event: dict, port: int, room: int) -> str:                  # :1099
def first_prompt(row: dict, snap: _Snapshot | None = None) -> str:         # :513
# ev/items.py
def set_project(id: str, /, **fields) -> dict | None:                      # :386
def add_event(item_id: str, project: str, kind: str, text: str, source_surface: str, ref: str = "") -> dict:  # :767
# ev/asks.py
def runner_ask(project: str, kind: str, ask: str, why_now: str, question: str = "",
               choices: list[dict] | None = None, level: str = "interrupt") -> dict:   # :336
# ev/channels/base.py
def post(self, item: dict, kind: str, ask_id: str, text: str) -> bool:     # Channel, :152
def _decide(channel: Channel, reply: Reply, cfg: dict) -> _Decision:       # :301
# ev/channels/slack_api.py
def _post(self, thread: str, text: str) -> bool | str:                     # SlackViaApi, :339
# ev/guard.py
def hook(stdin_text: str, deploy_commands: list[str] = (), talk: bool = False) -> tuple[int, str]:  # :753
```

## 1. Placement and name

**Placement: all four pieces go inside existing EV modules; none is a new unit and no new module is
added.** Each operates on the same unit (one project row, one post), reads the same facts (the row
files, the thread), is judged against the same authority (the owner's stored act) and feeds the
same consumers as its sibling code. Zero of the four axes differ.

**Names.** Existing words: `close`, `stop`, `start`, `begin`, `resume` (the Claude-limit pause),
`continue` (a runner-ask choice), `question`, `intake`.

- Reopen a closed project → **`restart`** (owner's word). Rejected: `resume` (the pause),
  `continue` (an ask choice).
- The unknowns pass → **`scope`** (owner's word). It is a part of the talk, not an ask kind.
- The three owner words `close`, `stop`, `restart` typed in a thread → **owner words**.

## 2. Inventory of primitives

| # | primitive the requirement needs | exists? | where |
|---|---|---|---|
| P1 | know that the PI thinks the work is finished | yes | status `done`, `ev/care.py:41` |
| P2 | ask the owner one decision | yes | `runner_ask`, ask kind `close` (`ev/asks.py:21`) |
| P3 | know that an act is the owner's with no LLM | partly | page answers are `by=owner`; thread replies have `Channel.is_owner` (`ev/channels/base.py:128`), but every thread reply is read by an agent first (`_decide`, `:301`) |
| P4 | close only on such an act | **no** | `_plan` closes on status `done` (`ev/runner.py:936`), `close_if_done` (`:1007`), and on a `stop` answer with any `by` (`:873-877`) |
| P5 | move a closed project to an active state | **no** | nothing writes `start`/`run` over `done`/`stopped` |
| P6 | keep what a restart reuses | yes | nothing is deleted at a close |
| P7 | resume the CLI session | yes | `ev/runner.py:894` |
| P8 | read a `done` project's thread | **no** | `_open_threads` skips state `done` (`ev/runner.py:276-277`); `stopped` threads are read |
| P9 | tell signals from before a restart from new ones | **no** | stop scan, answer loop and status file have no epoch (`ev/runner.py:873-877`, `:897-916`, `:934-938`); the done event ref `done:{project}` is written once (`ev/items.py:770`) |
| P10 | send a table to Slack | **no** | `_post` sends `text` only (`ev/channels/slack_api.py:343`) |
| P11 | carry a table from the PI to a post | partly | an agent reply is posted whole (`ev/runner.py:1135-1138`); a finding is flattened to one line (`:1103`) |
| P12 | cut a post without breaking it | **no** | hard cuts at any character: `ev/channels/base.py:167`, `ev/runner.py:1177`, `:1299` |
| P13 | talk with the owner before the start | yes | talk mode, `ev/prompts/talk.md`; the talk reaches the PI as `talk_before_start` (`ev/runner.py:523-532`) |
| P14 | run a read-only subagent in the talk | **no** | the talk guard allows only Read, Glob, Grep, Skill (`ev/guard.py:753-755`); the prompt says "run no fan-out before the start" (`ev/prompts/talk.md:7`) |
| P15 | ask a list of questions after the start (no talk happened) | partly | `question` asks: 600 chars, 2 live (`ev/asks.py:29-30`); every consumer already handles them |

**The algebra is incomplete for the pilot:** P4, P5, P8, P9, P10, P12, P14 are missing.

### Gap list

| gap | what | why the unit needs it | pilot? |
|---|---|---|---|
| G1 | status `done` raises one runner ask (kind `close`, keys `close_project` / `continue`); it never closes | owner ask 1 | pilot |
| G2 | closing keys count only when the end row is `by=owner` | P4: an agent-recorded answer must not close | pilot |
| G3 | owner words in `_decide`: `close`, `stop`, `restart`, handled by code | P3; rulings R2, R6 | pilot |
| G4 | `items.close_project()` and `items.restart()`; `restarted_at` on the row | P5, P9; `_decide` (channels) cannot import the runner | pilot |
| G5 | restart epoch in `_plan` (stop scan, answer loop, status file); unique close refs | P9 | pilot |
| G6 | `ev restart <project>`; owner commands refuse an agent caller | R2; review finding A1 | pilot |
| G7 | `_open_threads` reads `done` threads like `stopped` ones | P8 | pilot |
| G8 | spike S0, then `_post` sends a `markdown` block + fallback text, with one text-only resend | P10 | pilot |
| G9 | posts are cut at a line end; a blank line follows a table | P12 | pilot |
| G10 | `close_post` keeps the lines of a finding that holds a table | P11 | pilot |
| G11 | the talk's first reply runs one read-only scout subagent and posts the scope list | owner ask 4; R7 | pilot |
| G12 | first-turn fallback when no talk happened: `ev pi question --scope` | P15: page and MCP accepts skip the talk | pilot |
| G13 | page: restart button, tables | convenience | later |
| G14 | Slack table by EV's own parser and `table` blocks (variant B) | only if S0 fails | later, back to the owner |

## 3. Contracts

### 3.1 Close contract

| # | promise | kind |
|---|---|---|
| C1 | A project reaches `done` or `stopped` only by (a) an ask end row with `by=owner` and a closing key, or (b) an owner word `close` / `stop`. One named exception: a project whose repo did not resolve at accept is written `stopped` with `error` (`ev/items.py:253`); it never ran. | base |
| C2 | Closing keys are `close_project` (on the runner's close ask) and `stop` (on any runner ask). `_plan` ignores them unless the end row is `by=owner`. `ev pi answer` refuses both keys and says: the owner types `close` or `stop` in the thread, or answers on the page. | base |
| C3 | The PI's status `done` raises at most one live runner ask of kind `close`, choices `close_project` and `continue`; it changes no state. The PI's own round-close asks (kind `close`, any other key) never close the project. | base |
| C4 | Owner word: a thread reply whose author is the gate owner, on a gate that reads with the bot token, whose first line is exactly `close` or `stop` (case-insensitive, trailing `.` or `!` allowed) closes the project (`close` → `done`, `stop` → `stopped`) with no agent turn. Lines after the first are kept as the reason. | base |
| C5 | While the runner close ask is live the project gets no `continue` / `remind` turn; owner chat still reaches the PI. | base |
| C6 | The runner close ask is reviewed by the checkpoint like a PI close ask (`ev/checkpoint.py:54` exempts it from the runner exclusion). | base |
| C7 | What the PI does on `continue` (status `working`, go on) and on free words such as "wrap it up" (finish, write `done`, say "type `close`") | hook (prompt) |

All of C1–C6 sit in code (`_plan`, `_decide`, `cli`); there is no report-only mode.

### 3.2 Restart contract

| # | promise | kind |
|---|---|---|
| R1 | `items.restart(id, text, via, ref)` succeeds only from `done` or `stopped`, and only when a repo resolves; else 409 with the reason. | base |
| R2 | It keeps `id`, `session_id`, `token`, `thread`, grants, findings, chat. Under one lock it writes state `start`, the resolved `repo`, `error=""`, `restarted_at`; withdraws the project's live asks (`by=runner`); writes one event of new kind `restarted` (ref `restart:{id}:{restarted_at}`); queues the text as owner chat (default "The owner restarted the project."). | base |
| R3 | Nothing dated before `restarted_at` acts on the project: `_plan` skips such end rows in the stop/close scan and in the answer loop, and a `status.json` older than `restarted_at` is not read as `done`. The first turn after a restart is the chat turn (or the start turn when the project never started). | base |
| R4 | Only the owner restarts: `ev restart <project> [--text ...]`, or the owner word `restart` (same rule as C4; lines after the first are the text). | base |
| R5 | Owner commands (`ev restart`, `ev ask withdraw`) refuse when `EV_TOKEN` or `EV_DESK_TOKEN` is set in the environment. | base |
| R6 | Close event refs are unique per close: `close:{ask_id}` or `word:{reply ref}`; a second close posts again. | base |
| R7 | A `done` project's thread is read like a `stopped` one, with no time limit. | base |
| R8 | Whether the PI asks about the new part after a restart | hook (prompt) |

On a gate that reads through the owner's Slack connector (`SlackViaClaude`), EV's own posts carry
the owner's user id, so owner words are off there; the CLI and the page stay.
Budget is not touched: a spent budget meets the existing budget gate (`ev/runner.py:827`).

### 3.3 Table contract

| # | promise | kind |
|---|---|---|
| T1 | Agents write GitHub Markdown tables; EV has no table parser. | base |
| T2 | `SlackViaApi._post` sends `blocks=[{"type": "markdown", "text": <body>}]` and always a fallback `text` (today's escaped mrkdwn). | base |
| T3 | When Slack refuses the blocks (`invalid_blocks*`, `msg_blocks_too_long`), `_post` sends once more with `text` only, in the same call; the post is not lost. | base |
| T4 | Every cut of a post body is at a line end (`base.cut_lines`), at all three cut sites. | base |
| T5 | When the body's last line starts with `\|`, a blank line precedes the "Now:" line and the signature. | base |
| T6 | `close_post` keeps the line breaks of a finding whose text holds a table and prints the table after a blank line, outside the list; such a finding may be 1500 chars (others stay 600). | base |
| T7 | The escape rule for the block text (`&`, `<`, `>`, mentions, links) | fixed by spike S0, then base |
| T8 | `SlackViaClaude` (not in use) sends the text as written; tables stay literal there. | base |

**Spike S0 (first build step; owner ruling R8 allows one test post).** One post in a throwaway
thread of the gate channel, bot token, `markdown` block, body: a 3-column table, a blank line, a
second table, `&`, `<`, `>`, a mention `<@U...>`, a link `<url|label>`, `[label](url)`, `**bold**`,
then the signature line straight after a table and after a blank line. Record: does the table
render; do two tables render; which escape rule gives correct text; what `conversations.replies`
returns as `text`. If tables do not render, stop and return to the owner with variant B (G14).
Docs: `https://docs.slack.dev/reference/block-kit/blocks/markdown-block`.

### 3.4 Scope contract

| # | promise | kind |
|---|---|---|
| S1 | The talk's first reply is made after a scope pass: one read-only scout subagent (`ev/prompts/scope.md`), run in the foreground (a talk turn is not a live session). `driver.talk_opts` and the talk guard allow the `Agent` tool; every tool call of the scout passes the same talk guard (Read, Glob, Grep only). | base |
| S2 | The scout returns a table: `unknown \| why it changes the plan \| what the repo says (path:lines) \| default if no answer \| answered by (owner / repo / experiment)`. | hook (subagent output) |
| S3 | The first reply ends with the scope list: each owner-row as a numbered question with the PI's default, then the assumptions the PI made itself. It asks the owner to answer or to say go. A go with no answers accepts the defaults. | hook (prompt) |
| S4 | The answers reach the PI of the work as today: same session, or `talk_before_start`. | base |
| S5 | No talk happened (page or MCP accept): the first-turn prompt orders the same pass, then one `ev pi question --scope` (one live, 2500 chars), then status `waiting`. | base (prompt text fixed in code) + hook |
| S6 | After the scope answers, the PI decides open points itself, records each with `ev pi note`, and asks only for a budget, a close, an irreversible or outside-touching act, or a fact the scope pass could not have known. | hook (prompt) |

No code gate checks that the PI obeyed (v1's gate enforced a proxy and broke running projects).

### 3.5 File contract (owner ask 5, added 2026-12-08 mid-build; not in the design review)

Owner: "EV should be able to upload and download files posted to its slack research threads."

| # | promise | kind |
|---|---|---|
| F1 | Download: a file attached to a thread message of the owner or a collaborator of the project is saved to `$EV_HOME/handoff/<project>/files/<slack file id>_<safe name>` (the PI's one folder outside the repo; `~/.ev` is approved for patient data). At most 20 MB per file and 10 files per message; a bigger or failed file is named in the chat text with the reason, never dropped silently. | base |
| F2 | The chat message the PI gets ends with one line per file: `File: <path> (<name>, <size>)`. A message with files and no text is still chat (today an empty text is ignored). | base |
| F3 | Files of other people's messages are not downloaded; the desk sees their names only. | base |
| F4 | Upload: `ev pi upload --file <path> [--text "<one line>"]` posts the file in the project's thread. The path must resolve inside the project's repo or its handoff folder, must not be inside a configured `blocked_parts` folder, must be a regular file of at most 20 MB. Else refused, naming the field. | base |
| F5 | Every upload writes a row to `posts.jsonl` (kind `file`, name, size, sha256, ok) and an event of new kind `file`. | base |
| F6 | Slack methods: download = GET `url_private_download` with the bot token (scope `files:read`); upload = `files.getUploadURLExternal`, POST of the bytes, `files.completeUploadExternal` with `channel_id` and `thread_ts` (scope `files:write`). A `missing_scope` error is posted once per thread as "EV cannot read/send files: the Slack app needs the scope …" and logged. | base |
| F7 | `SlackViaClaude` (connector gates) and the talk agent: no files; the file names are listed in the text. | base |
| F8 | What the PI does with a file, and when it uploads one | hook (prompt) |

Fields: `Reply.files: list[dict]` (`id`, `name`, `size`, `url`); chat rows gain `files: [{path, name, size}]`.
`EVENT_KINDS` += `file`. Config: none (the caps are constants).
Files: `ev/channels/slack_api.py`, `ev/channels/base.py`, `ev/items.py`, `ev/cli.py`, `ev/runner.py`
(chat prompt), `ev/paths.py`, `ev/prompts/pi.md`, `ev/prompts/desk.md`, `tests/test_files.py` (NEW).
Owner action: add `files:read` and `files:write` to the Slack app and reinstall it.

## 4. Models and fields

- Project row: new optional field `restarted_at: str`. Not in `FIXED`. Absent on old rows.
- `items.EVENT_KINDS` += `restarted`.
- Question ask: new optional field `scope: bool`; with it the text cap is 2500 and one may be live.
- No new ask kind, no new config key, no new module. Rows are append-only JSONL; no migration.

## 5. File layout

```
ev/items.py               MOD   close_project(), restart(), EVENT_KINDS, MAX_FINDING rule
ev/runner.py              MOD   close() delegates; _plan (G1, G2, G5); close_if_done -> ask_close_if_done;
                                _open_threads (G7); _event_post (restarted); close_post (T6);
                                cut sites :1177, :1299 (T4, T5); first_prompt (S5)
ev/channels/base.py       MOD   owner words in _decide (C4, R4); cut_lines(); post() cut + blank line (T4, T5)
ev/channels/slack_api.py  MOD   _post(): markdown block, fallback text, one text-only resend (T2, T3, T7)
ev/asks.py                MOD   question `scope` flag and caps
ev/cli.py                 MOD   `ev restart`; R5 refusal; `ev pi answer` refuses closing keys (C2);
                                `ev pi question --scope`; finding length rule (T6)
ev/checkpoint.py          MOD   due(): review the runner close ask (C6)
ev/guard.py               MOD   talk mode allows the Agent tool (S1)
ev/prompts/pi.md          MOD   Close, scope fallback, after-scope rule, tables allowed
ev/prompts/talk.md        MOD   first reply: scope pass and scope list
ev/prompts/scope.md       NEW   the scout's brief
ev/prompts/desk.md        MOD   closing and restart are the owner's words; tables allowed
ev/rows.py                READ  end rows (`by`, `via`)
ev/channels/slack.py      READ  connector path: unchanged (T8)
tests/test_owner_words.py NEW   C4, R4, connector gate off
tests/test_restart.py     NEW   R1–R7
tests/test_runner.py, test_live.py, test_cli.py, test_slack_api.py, test_channels.py,
tests/test_talk.py, test_guard.py, test_checkpoint.py, tests/mutations.json   MOD
ev/server.py, ev/web/*    LATER (G13)
```

Import direction is unchanged: `channels/base.py` imports `items` and `rows`, never `runner`; that
is why the close and restart writes move into `items`.

## 6. Decisions

### Rulings (do not re-open)

| # | ruling | date |
|---|---|---|
| R1 | The agent asks; only the owner's answer closes. Code refuses a close from the agent. | 2026-12-08 |
| R2 | Restart: owner types `restart` in the thread, or `ev restart <project>`. Same id, thread, findings, session. | 2026-12-08 |
| R3 | Any Markdown table an agent writes becomes a Slack table; the "no tables" prompt line goes. | 2026-12-08 |
| R4 | Merge `p7-rulings-main` and `p5-readable-text` into `main` first; build on `main`. | 2026-12-08 |
| R5 | Unknowns are cleared with the owner early, scoped by a subagent, so research is broadly autonomous once it starts. | 2026-12-08 |
| R6 | A close from the thread is the exact word, handled by code; no agent reads it. Free words do not close. | 2026-12-08 |
| R7 | The scope pass runs before the go and the budget, in the talk. | 2026-12-08 |
| R8 | The build may make one test post in a throwaway thread of the gate channel (spike S0). | 2026-12-08 |
| R9 | EV can download files posted in its research threads and upload files to them. The caps, the folder and "owner and collaborators only" are the lead's defaults, **not owner-approved**. | 2026-12-08 |

### Open

None. The build-time calls are in `02_build_brief.md` §5.
