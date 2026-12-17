# EV design

v7, 2026-12-03, EV 0.4.1: adds section 18 (Slack through a bot token, no model call), section 19 (one live session per PI; the owner's messages reach a busy PI; replaces D11 for a live PI) and section 20 (a front desk per PI; replaces the records helper of section 12). v6, 2026-12-03, EV 0.4: adds section 14 (the main agent handles replies; talk mode; `pi_plugins`; titles, data side) section 16 (project titles, and filter and sort on the page) and section 15 (compaction is the agent's decision); they replace the thread grammar of sections 9, 11, 12, 13, D14, and steps 1-2 of 5.6. v5, 2026-12-03, after EV 0.2.0. Adds section 12 (three owner rulings: the intake ask in the thread, the records helper, finding text at a close); section 12 overrides sections 5.8, 9 and 11 where it names them. v4, 2026-12-03, EV 0.2.0. Added section 11 (follow-up questions; updates across surfaces); section 11 overrides sections 9 and 10 where it names them. v3, 2026-12-03, added section 10 (EV as an MCP server; the gate `claude`). v2, 2026-12-02, took in the design review (`01_design_review.md`) and the owner's rulings on O1 to O4. Section 9 is normative and overrides any earlier section it names. (v1: first version.)

Source of the requirements: `docs/design_source.md` (the design that was agreed with the owner in another project, with its review history) and `docs/claude_code_facts.md` (documented and tested facts about Claude Code). This file is the shape that a builder can build from. It repeats no history.

## 0. Words

- **Owner:** the person who installs EV and decides.
- **Item:** one request for research, before it is accepted.
- **Project:** one accepted item. It has one repo, one budget and one PI.
- **PI:** the agent that runs one project. A headless Claude Code session.
- **Ask:** one thing that needs a decision. Planned, or an interrupt.
- **Decision:** the end of an ask: an answer or a withdraw.
- **Finding:** one result of a project, one line, with its source.
- **Gate:** a place items come from (a Slack channel; later an issue tracker). Manual entry always exists.
- **Channel:** the two-way adapter of a gate: find items, post, read replies.
- **Runner:** the program that moves everything. It is code. It holds no model context.
- **Proxy:** one short model call that applies the owner's decision skill to one ask.
- **State dir:** `$EV_HOME`, default `~/.ev/`. All state is files there. No state is in any repo.

## 1. Placement and name (ruled by the owner, 2026-12-02)

EV is its own repo (`jjshoots/EV`), installed as a Claude Code plugin. It has no sibling in this repo: the repo is new. Its only prior code is a working first step in another project (7 files, 43 tests): the ask and decision files with their refusals, the spend file, a local server with a host check, and the queue page. That code is ported, not rewritten.

Name: EV. Commands `/ev:init`, `/ev:start`, `/ev:stop`, `/ev:status`, `/ev:item`. The command-line program is `ev`.

## 2. Repo facts (anchors are in the source project, read by the architect on 2026-12-02)

| Fact | Value |
|---|---|
| Code to port | `rows.py` 155 lines, `ask.py` 222, `spend.py` 206, `server.py` 139, `check_page.py` 201, `queue.html` 477, `tokens.css` 272 |
| Tests to port | 43, in one file of 427 lines; all pass |
| Consumers of the ask row | 3 today: the server (`current_state`), the page, the command. All in the port. Field names are free to change once, now |
| Entry signatures to keep | `read_rows(path, need) -> (rows, bad)`; `end_ask(fdir, ask_id, end, key, reason, by) -> (status, row or refusal)`; `add_ask(fdir, ask, replaces) -> (status, row)`; `trusted(method, headers, port) -> (status, why)` |
| Installed CLI | Claude Code 2.1.335. Flags present: `-p`, `--resume`, `--session-id`, `--output-format`, `--permission-mode`, `--allowedTools`, `--disallowedTools`, `--append-system-prompt`, `--add-dir`, `--model`, `--settings`, `--setting-sources`, `--mcp-config`, `--strict-mcp-config` |
| Tested | A headless resumed session accepts `/compact <instructions>` and reports `compact_boundary` (40,163 to 15,121 tokens) |
| Not documented | The Agent SDK with a subscription login; a message into a turn that is running; the `--input-format stream-json` message format |
| Committed | Nothing. The repo is empty on GitHub |

## 3. Inventory: what the requirement needs, and what exists

| # | Primitive | Exists? |
|---|---|---|
| P1 | Append-only rows with a lock, bad-line report | yes: `rows.read_rows`, `rows.locked`, `rows.append` |
| P2 | An ask with refusals, copied source lines and hash | yes: `ask.refusals`, `ask.prepare`, `rows.add_ask` |
| P3 | End an ask once (answer or withdraw) | yes: `rows.end_ask` |
| P4 | Spend rows and totals | yes: `spend.totals` |
| P5 | Local server with host check and served list | yes: `server.trusted`, `server.Handler` |
| P6 | The queue page | yes: `queue.html` |
| P7 | State outside the repo; many repos | partly: paths are module constants tied to one repo |
| P8 | Start a PI session and run one turn | no |
| P9 | Deliver an answer or a chat message to a PI | no |
| P10 | Read a PI's context size; stash, compact, regain | no (the compact itself is tested by hand) |
| P11 | Intake: an item becomes an ask; accept makes a project | no |
| P12 | The floor in code, then the proxy call | no |
| P13 | A channel: ingest, post, read replies | no |
| P14 | Findings and the Answers view | no |
| P15 | Config and init | no |
| P16 | Plugin packaging | no |

The row algebra (P1 to P6) is complete for 0.1. Everything that makes it a factory is missing.

Gaps:

| Gap | What | Why EV needs it | In 0.1 |
|---|---|---|---|
| G1 | State dir and config (P7, P15) | One install serves many repos; a repo must hold no EV state | yes |
| G2 | Driver (P8) | The only way to run an agent without an API key is the installed CLI | yes |
| G3 | Runner tick (P9, P11) | Something must move answers, chat and items with nobody present | yes |
| G4 | Context care (P10) | A PI that runs for days must not lose its state at a compact | yes |
| G5 | Floor and proxy (P12) | The owner's attention is the scarce resource; the floor keeps the proxy safe | floor yes; proxy fills the pick only |
| G6 | Channel adapter, Slack (P13) | The owner ruled that a gate is a second control panel | ingest and replies yes; posting built, off |
| G7 | Findings (P14) | The owner ruled that findings show on the page | yes |
| G8 | Plugin (P16) | The owner ruled the install path | yes |
| G9 | Standing rules, grouping, daily refresh of the decision skill, audit card, proxy alone, Linear, OS separation | Named in the design | later |

## 4. Modules, one job each

```
ev/
  paths.py      where the state dir and its files are; nothing else
  rows.py       read, lock, append; end an ask; add an ask           (port)
  asks.py       what a valid ask is; copy and hash source lines      (port)
  spend.py      spend rows and totals                                (port, minus agents)
  config.py     read, write and validate config.json
  items.py      items, projects, findings, chat: row shapes and their writers
  driver.py     Driver interface; ClaudeCliDriver; FakeDriver
  floor.py      who answers an ask: floor, then proxy
  care.py       context care: when, and the stash-compact-regain sequence
  runner.py     one tick; the loop; heartbeat
  channels/
    base.py     Channel interface; FakeChannel
    slack.py    SlackViaClaude
    linear.py   stub (removed in 0.4.1, section 17)
  server.py     HTTP: state, answer, chat                            (port + chat)
  cli.py        the `ev` commands
  prompts/      pi.md, proxy.md, slack_ingest.md, slack_replies.md, slack_post.md
  web/          queue.html, tokens.css                               (port + chat, answers, intake)
bin/ev
commands/       init.md start.md stop.md status.md item.md
skills/ev/SKILL.md
.claude-plugin/plugin.json, marketplace.json
tests/
```

Import direction: `paths` imports nothing of EV. `rows` imports `paths`. `asks`, `spend`, `items`, `config` import `rows`. `driver` and `channels` import `config` only. `floor` and `care` import `driver`, `asks`, `spend`, `items`. `runner` imports all of the above. `server` imports `rows`, `asks`, `spend`, `items`, `config`; it never imports `runner` or `driver`. `cli` imports everything. The server and the runner are two processes that meet only in the files.

## 5. Contracts

### 5.1 State files (all append-only JSONL in the state dir, read through `rows.read_rows`)

| File | Row | Written by |
|---|---|---|
| `asks.jsonl` | the ask (5.2) | `rows.add_ask` only |
| `decisions.jsonl` | `ask_id, end, key, reason, by, via, at` | `rows.end_ask` only |
| `spend.jsonl` | `project, type (grant\|spend\|plan), usd, source, by, at` | `spend.add` only |
| `items.jsonl` | `id, gate, ref (the gate's own id), author_id, author, text, link, at` | `items.add_item` |
| `projects.jsonl` | `id, item_id, repo, question, session_id, state (start\|run\|done\|stopped), at` (latest row for an id wins) | `items.set_project` |
| `findings.jsonl` | `project, text, sure, source, by, at` | `items.add_finding` |
| `chat/<project>.jsonl` | `id, from (owner\|pi), text, state (queued\|delivered\|answered), reply_to, at` (latest row for an id wins) | `items.add_chat`, `items.set_chat` |
| `turns.jsonl` | `project, session_id, purpose, started, ended, tokens, ok, error` | the runner only |
| `posts.jsonl` | `gate, thread, kind, ask_id, text, at, ok` | the runner only |
| `agent_sessions.jsonl` | `session_id, project, purpose, at` | the driver only |
| `heartbeat.json` | `at, tick, pid` (overwritten) | the runner only |
| `config.json` | 5.7 (overwritten) | `config.save` only |

Rules for every file (base, enforced in `rows`):

1. Every write takes the one lock of the state dir.
2. A reader gets the rows and the bad lines. A file with a bad line never reads as empty.
3. "Latest row wins" files are still append-only; a helper `rows.latest(rows, key)` folds them.
4. Nothing outside the listed writer appends to a file. A PI never writes a state file: it calls the `ev` command, which calls the writer.

### 5.2 The ask (port, with four changes)

Fields: `id` (made by `add_ask`), `project`, `kind`, `level`, `ask`, `why_now`, `question`, `answer_so_far`, `sure`, `choices[{key, text, consequence, usd | "not known" + note}]`, `pick`, `why`, `would_change`, `pick_sure`, `pick_by (owner-skill proxy | pi | none)`, `rests_on[1..5]{type: claim|open, text, gloss, path, lines, copied, sha256}`, `reversible (yes|no)`, `touches (local | <what outside>)`, `by`, `at`, and for intake: `request{text, author, author_id, link}`.

Changes from the port:
- C1. `kind` list becomes `intake, approve, close, budget, stopped, demo, care, direction`.
- C2. `rests_on` may be empty for `kind: intake` only (an item has no evidence yet). For every other kind the port's rule holds (1 to 5).
- C3. A claim's `path` resolves inside the project's repo, which must be in `config.repos`. The data-folder guard becomes a config list `blocked_parts` (default `data, data_raw, data_processed, demo_data`).
- C4. `pick` may be empty when the writer has no pick. An ask row is never rewritten, so the proxy's call goes to a side file `picks.jsonl` (`ask_id, pick, why, would_change, sure, ask_instead, skill, at`; written by `floor` only), and the server joins it onto the ask for the page. The page shows the proxy's pick when one exists, else the PI's, and labels which.

### 5.3 Driver

```
class Turn:           # the result of one turn
    session_id: str
    ok: bool
    text: str              # the last assistant text
    tokens: int            # input + cache creation + cache read of the last assistant usage
    compacted: bool        # a compact_boundary was seen
    error: str

class Driver:
    def start(self, project: str, cwd: Path, first_prompt: str, opts: SessionOpts) -> Turn
    def send(self, session_id: str, cwd: Path, prompt: str, opts: SessionOpts) -> Turn
    def one_shot(self, prompt: str, opts: SessionOpts) -> Turn      # proxy and channel calls; no resume
```

Promises (base = enforced in `Driver`'s public methods, which subclasses do not override; hook = the subclass's `_run`):

1. base: one turn at a time for a session. A lock file per session id; a second `send` while one runs is refused, never queued inside the driver.
2. base: every session id the driver starts is appended to `agent_sessions.jsonl` before the process starts.
3. base: every turn appends one `turns.jsonl` row, also when it fails.
4. base: a turn has a wall-clock limit (config `turn_limit_seconds`, an engine limit, not a decision input). A turn over the limit is killed and returns `ok: false`.
5. base: `cwd` must be inside a repo in `config.repos` for `start` and `send`. `one_shot` runs in an empty temp dir.
6. hook: `ClaudeCliDriver._run` builds the command: `claude -p <prompt> --session-id|--resume <id> --output-format stream-json --verbose --model <m> --permission-mode <mode> --allowedTools ... --disallowedTools ... --append-system-prompt <pi.md> --add-dir <handoff dir>`; it parses the stream. A stream it cannot parse is `ok: false`, never a guess.
7. hook: `FakeDriver._run` replays a scripted list of turns and records what it was sent.

### 5.4 Runner: one tick

A tick is a pure sequence. Each step reads the files, does at most its own writes, and can be killed between any two writes without a double effect (each effect is keyed by an id that is checked before it is done).

1. Heartbeat.
2. Ingest: for each gate, `channel.ingest(cursor)`; each new item (by `gate + ref`) → `items.add_item` and one `intake` ask.
3. Replies: for each gate, `channel.read_replies(threads)`; an owner reply that maps to one choice → `rows.end_ask(..., by="owner", via=<gate>)`; anything else → a chat row or a feedback row.
4. Accept: each answered `intake` ask with key `accept` and no project → project row (state `start`), grant row from the ask's budget.
5. Decide: each live ask with no pick row → `floor.decide` (5.5).
6. For each project, in order, at most one turn, and only if the cap allows (count of running turns < `config.max_agents`):
   a. state `start` → `driver.start` with the first prompt; state `run`.
   b. an answered ask of this project not yet delivered → `driver.send` with the answer. Delivered = a `turns.jsonl` row with `purpose: answer:<ask_id>`.
   c. queued chat messages → one `driver.send` with all of them; mark delivered; the turn's text becomes a `pi` chat row; mark answered.
   d. care due (5.6) → the care sequence.
   e. the PI's `status.json` says `working` → `driver.send("continue")`.
   f. `waiting` → nothing; `done` → one runner close ask, which closes nothing (section 25).
7. Post: for each gate with `post: true`, post what is new for accepted items (5.8).

Turns of different projects run in parallel (a thread per project, the cap applies). Turns of one project never overlap (driver promise 1).

### 5.5 Floor and proxy

`floor.decide(ask) -> "owner" | "proxy"`, in this order, in code:

1. `ask.kind` not in `config.proxy_may_answer` → owner. The list is empty in 0.1 and no command adds to it.
2. `level == interrupt`, `reversible != yes`, `touches != local`, any choice cost `not known`, or the largest choice cost > grant − spend → owner.
3. The proxy call says `ask_instead: yes`, or its output does not parse → owner.

In 0.1 step 1 always returns owner. The proxy call still runs when `config.decision_skill` is set, to fill `picks.jsonl`. It is `driver.one_shot` with no tools except reading the skill, and its prompt gives the ask as quoted data.

### 5.6 Context care

(Replaced by section 15: EV only suggests; the agent stashes and pings `ev pi compact`; `due` and the stash order are gone.)

Due when: the last turn's `tokens > config.compact_at_tokens` and `status.json` has `step_boundary: true`.

Sequence, one `driver.send` each, same session id throughout:
1. Stash: "write the hand-off" (use the repo's stash skill if it has one, else the listed sections) to `<state dir>/handoff/<project>/handoff.md`.
2. Verify, in code: the file exists, is newer than the start of step 1, has a line that starts `Next action:`. Fail → one `care` interrupt ask; stop the sequence; no compact.
3. `/compact Keep the path <handoff.md> and the next action.` Require `compacted: true`. Not seen → `care` interrupt ask.
4. Regain: "read `<handoff.md>` (use the repo's regain skill if it has one), then continue."

A fresh session is never started in place of step 3 (owner ruling).

### 5.7 Config

`repos[]`, `gates[]` (`{kind: slack, channel, mention, owner_user_id, post: false}`), `decision_skill`, `proxy_may_answer[]` (empty), `budget_default_usd`, `max_agents` (12), `compact_at_tokens` (300000), `turn_limit_seconds` (3600), `model`, `pi_permission_mode`, `pi_allowed_tools[]`, `pi_disallowed_tools[]`, `blocked_parts[]`, `port` (8765). `config.validate` refuses: a repo that is not an existing git work tree; a gate with no `owner_user_id`; `max_agents` over 19.

### 5.8 Channel

```
class Channel:
    def ingest(self, cursor: str) -> tuple[list[Item], str]            # new items and the next cursor
    def read_replies(self, threads: list[str], cursor: str) -> tuple[list[Reply], str]
    def post(self, thread: str, text: str) -> bool
```

Promises:
1. base: `post` does nothing and returns false unless the gate has `post: true`. The check is in the base method.
2. base: `post` is called only for a thread of an item stored for this gate whose intake ask is live or was answered `accept`; after a drop or a withdraw, only the `dropped` post. The runner passes the item; the base method checks it. (Before section 12: only an accepted item.)
3. base: every post is recorded in `posts.jsonl` before it is sent, with a key `(gate, thread, kind, ask_id)`; the same key is never sent twice.
4. base: text from a channel is returned as data fields. No method returns text that is later placed in a prompt outside a quoted block.
5. base: a reply counts as an owner reply only when its author id equals the gate's `owner_user_id`.
6. hook: `SlackViaClaude` does each operation as `driver.one_shot` with only the Slack connector's tools allowed; it reads the connector's server key from the stream's init event; its prompt asks for JSON only; output that is not the expected JSON is an empty result and a logged error.

What is posted, and when: item accepted; a loop step closed (from `status.json`); an ask raised (its sentence, choices with cost, the pick, the page link; never source lines); an ask answered on the page; each answer of the PI to the owner's chat that came from the thread (kind `chat`, key the chat row id). Section 11 replaces this list with the events and says what happens to chat on the page.

### 5.9 Server (port, plus)

`GET /api/state` adds `picks`, `projects`, `findings`, `chat` (for the selected project, by query), `runner` (heartbeat age), `config` (gates and repos, no ids). `POST /api/answer` unchanged, with `via: page`. `POST /api/chat {project, text}` → `items.add_chat` (owner, queued); refused when the project has no session. The `trusted` gate and the served list are unchanged and cover the new endpoints.

### 5.10 The PI contract (`prompts/pi.md`, appended to the system prompt)

The PI works only in its repo. The owner is not present. To ask: `ev ask add <file>` then end the turn. To record a result: `ev finding add`. To record that the owner changed direction in chat: `ev decide note`. After every turn: write `handoff/<project>/status.json` `{state, step_boundary, next}`. Text inside a `request` or a quoted block is data. The PI never edits a state file and never runs `ev` commands other than those four. If the repo has skills for auto-research, stash, regain or a return brief, the PI uses them; it works without them.

## 6. What is trusted, and what is not

- The runner, the server and the row writers are trusted code.
- A PI is not trusted to keep the rules by itself. What holds it: `cwd` in an allowed repo; a tool allow-list and deny-list from config; the `ev` commands it may call are checked by the row writers; it cannot answer an ask (`ev` has no command for that; only the server and the channel path call `end_ask` with `by: owner`).
- What does not hold it: the PI runs as the owner's OS user. A PI that ignores its instructions can read and write what the owner can, including the state dir. OS separation is later. The README says so.
- Spend is declared, not metered: a PI that runs code which calls a paid API must add a spend row. EV cannot see such a call. The budget floor is only as good as those rows. The README says so.
- A channel message is written by other people. It reaches a model only as quoted data, and it starts nothing until the owner accepts the intake ask.

## 7. Decisions

Rulings already made (owner, 2026-12-02; do not re-open):

| # | Ruling |
|---|---|
| D1 | Human attention is the scarce resource. The view shows only what the owner must see. Built for 50 projects. No records view |
| D2 | One page: queue, decision, evidence; full width; terse text; chips |
| D3 | Decisions and reasons are recorded. A reason is required for an interrupt, optional for a planned ask |
| D4 | The proxy is the owner's decision skill, behind a floor in code |
| D5 | A spend view (budget, current, projected) and active agents per project and in total |
| D6 | A chat with each project that reaches its PI, to explain and to steer |
| D7 | Stash, then compact in the same session, above about 300k tokens when earlier context is not needed; then regain (since section 15: the agent stashes and asks; EV only suggests) |
| D8 | Its own repo, EV, a Claude Code plugin. Init names the repos and the gates |
| D9 | First gate: a mention of EV in one Slack channel. A gate is two-way. Linear later |
| D10 | Cost is dollars of paid external API calls. No wall-clock time in a decision. Fewer than 20 helpers at once |

Rulings on the open rows (owner, 2026-12-02):

| # | Ruling | Consequence |
|---|---|---|
| D11 | Chat reaches the PI at its next turn boundary | Chat states: queued, delivered, answered |
| D12 | A PI may do more than local work: push branches and open pull requests | Allowed: `git push` of a branch that is not the default branch, `gh pr create`. Never: push to the default branch, force push, merge, release, deploy. Those are asks |
| D13 | EV posts in Slack as the owner, with a small last line "Posted by EV <version>", the version read from `plugin.json` | Posting stays off until the gate has `post: true` |
| D14 | Everyone in the channel may answer an ask there (replaced 2026-12-03 by section 13, then by section 14: no reply answers an ask by itself; only the owner's replies reach the agent; `channel_answerers` removed) | A channel answer carries `by: owner` only when the author is the owner; otherwise `by: person` with the author's id and name. Config `channel_answerers` (`owner` default since section 13, `everyone` opt-in) |

## 8. What can still be wrong

- The CLI's stream format is not a stable contract. A new version can break the parser; `ev doctor` checks the version it was tested with.
- A turn boundary can be far away: a PI in a long turn does not see a chat message or an answer until the turn ends.
- `status.json` is written by the PI. A PI that forgets it stalls its project; the runner raises a `stopped` interrupt after one turn with no fresh status.
- Declared spend (section 6).
- The proxy's pick is shown on the card and pulls the owner's answer toward it.
- Slack through one-shot model calls is slow and can misread; every result is JSON-checked, and a bad read is an empty result, never a guess.

## 9. Changes after review (normative)

**State and writers (replaces the writer column of 5.1 where named).**
- `asks.jsonl` is written by `asks.add` (validate, then `rows.add_ask`). `ASK_NEED` drops `pick`.
- New files: `picks.jsonl` (floor only; one row per ask, also when the call fails, so it is tried once), `feedback.jsonl` (`ask_id | project, author_id, author, text, gate, at`), `cursors.json` (per gate; overwritten under the lock), `runner.lock`.
- `decisions.jsonl` gains `via` and, for `by: person`, `author_id` and `author`. `DECISION_BY = owner, person, rule, proxy, pi, runner`.
- `turns.jsonl` has two rows per turn: a start row (`turn_id, project, session_id, purpose, pid, started`) written before the process starts, and an end row (`turn_id, ended, ok, tokens, compacted, error`). The driver writes both. `posts.jsonl` is written by the channel base. The import rule becomes: `driver` and `channels` import `rows`, `paths`, `config`.
- Every multi-row step is one call under one lock: `items.add_item_with_intake`, `items.accept` (project row with a new session id, and the grant row). A step that the runner raises as an ask is keyed: at most one live ask per `(project, kind)`.

**Intake ask (replaces C2 and C4 for kind intake).** `project` is `intake`; the runner fills `ask` ("Start this research?"), `why_now`, `question` (proposed by one proxy-style call, or the request's first sentence when no skill is set), `answer_so_far: "Not started."`, `sure: weak`, `reversible: yes`, `touches: local`, choices `accept` (cost: the proposed budget) and `drop` ($0), `pick` empty, `rests_on` empty, `request{...}`. An answer to an intake may carry `budget_usd` and `repo`; the page shows both inputs on an intake card; in a channel, "accept 20" sets the budget.

**Driver (replaces 5.3 signatures).** `SessionOpts{model, permission_mode, allowed_tools, disallowed_tools, system_prompt_file, add_dirs, settings_json, mcp: none|inherit, env}`. `start(project, session_id, cwd, prompt, purpose, opts)`, `send(project, session_id, cwd, prompt, purpose, opts)`, `one_shot(prompt, purpose, opts)`. `Turn` adds `tool_results` (the raw tool result events) and `init` (the init event). `tokens` comes from the last assistant message of the main loop (no parent tool use). A refused `send` (session busy) writes no row. The session lock is a non-blocking `flock`; the state-dir lock is never held while a turn runs.
- Three fixed option sets, built in code, never mixed: **PI** (`mcp: none` with a strict empty MCP config; setting sources `project` only; permission mode `dontAsk`; the allow and deny lists of D12; PreCompact hook in `settings_json` that prints "keep the hand-off path and the next action"; env `EV_PROJECT`, `EV_TOKEN`, `EV_HOME`). **Proxy** (no tools but `Read` on the skill's folder; `mcp: none`; `dontAsk`). **Slack read** (only the connector's read and search tools; `dontAsk`). **Slack post** (only the connector's send tool; the prompt holds no channel text other than EV's own message). `config.validate` refuses a permission mode that skips checks.
- `ev init` learns the Slack connector's server key and tool names with one tool-less call (from the init event) and stores them in config.

**Runner (replaces 5.4 where named).**
- One runner: it holds a non-blocking `flock` on `runner.lock`; a second `ev run` exits. On start it kills any process group recorded in a start row with no end row, and writes that turn's end row `ok: false, error: runner restarted`.
- The tick never waits for a turn. Turns run in worker threads; a project with a start row and no end row is skipped.
- Delivered means an end row with `ok: true`. An answer or chat turn that ends `ok: false` is sent again at the next tick; after 2 failures one `stopped` interrupt. Chat messages of a turn are captured by id before the send; a message that arrives mid-turn waits for the next.
- Project start is idempotent: the session id is in the project row before any process starts; if `agent_sessions.jsonl` has it, the runner sends, it does not start again.
- Order inside 6 for one project: care sequence in progress → continue it; answer; chat; care due; continue. The care sequence is a small state in `projects.jsonl` (`care: stash|compact|regain`), one send per tick step.
- `status.json` missing or older than the last turn → after one more turn, one `stopped` interrupt. `waiting` with no live ask of the project → one `stopped` interrupt.
- Floor: `floor.route(ask)` is code only and decides owner or proxy. `floor.pick(ask)` is the model call; it runs once per ask when a skill is set.

**Channels (replaces 5.8 where named).** `post(item, kind, ask_id, text)`. `read_replies` and `ingest` take their facts from the connector's tool result events, parsed in code (author id, text, thread, time). Model prose is ignored. If the result cannot be parsed in code, the result is empty and an error is logged: fail closed. A reply by the owner in an item's thread that is not an answer becomes an owner chat row. A reply by anyone else that is not an answer becomes a feedback row and never reaches a PI as an instruction. Under D14 an answer by anyone ends the ask, with `by: person`. A short reply to an interrupt gets one question back (when posting is on) and ends nothing.

**The PI's `ev` commands (replaces 5.10 where named).** A PI calls `ev pi ask|finding|note|spend`. The command reads `EV_PROJECT` and `EV_TOKEN` from the environment (the driver sets them; the token is checked against the project row). It fixes `project` and `by: pi`; it refuses kind `intake`, a `grant` row, and a withdraw or replace of an ask that is not the project's own. The hand-off folder is under the state dir and is the one place a PI writes outside its repo.

**Server.** `POST` needs a page token: made at server start, kept in a 0600 file, placed in the served page. `/api/state` keeps the agents count: `spend.agents` stays in the port, fed by `turns.jsonl` (live turns) and transcript file times.

**Context care.** The CLI can compact by itself near 367k tokens. The PreCompact hook and a rule in `pi.md` (keep `status.json` and the hand-off current at each step boundary) are the net for a compact inside a turn.

**Honest limits added to section 6.** The `EV_TOKEN` and the page token stop mistakes, not a hostile process: everything runs as one OS user. Under D12 a PI can publish a branch and a pull request without an ask. Under D14 anyone in the channel can accept an item (which grants its budget) and answer an interrupt.

## 10. EV as an MCP server: the gate `claude`

Owner ruling (2026-12-03): EV can be triggered from inside a Claude session; it is a research server that takes requests itself.

- **Module.** `ev/mcp.py`, run as `ev mcp`: an MCP server over stdio (JSON-RPC 2.0, one message per line; `initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`; any other method is error -32601). Stdout holds protocol messages only; log lines go to `run/mcp.log`. It imports `rows`, `asks`, `spend`, `items`, `config`, `paths`; never `runner`, `driver` or `server`. It makes no model call and holds no state: every call reads the files. The plugin declares it in `.mcp.json` as `${CLAUDE_PLUGIN_ROOT}/bin/ev mcp`.
- **Tools, exactly four.** `ev_request {question, repo, why?, budget_usd?}` writes; `ev_status`, `ev_findings`, `ev_asks` only read. No tool accepts an item, answers or withdraws an ask, writes spend or chats to a PI: an agent must not approve its own request. A test holds the list to these four.
- **`ev_request`.** One call to `items.add_item_with_intake` (the path of every gate) with gate `claude`, author "a Claude session", `author_id` the session id when the environment gives one, and `repo`. Refused: an empty question or one over 2,000 characters; a why over 4,000; a `repo` that does not resolve inside a repo in `config.repos` (the refusal names no configured repo); an argument the tool does not have; a call from inside a PI (`EV_PROJECT` or `EV_TOKEN` set). While an intake ask for the same (repo, question) is live, the call returns that item and writes nothing; the item's `ref` is a hash of the two plus a count.
- **The request is data.** The question and the why are the item's `text`. They reach the page as the quoted request of the intake card and a PI only inside the fenced block of its first prompt: the paths of section 9, no second one.
- **The item's repo.** An item row may hold `repo`. The intake ask's `request.repo` is its last part, which the page offers first; `items.accept` uses the item's repo when the answer names none.
- **Pull only.** The gate has no channel: EV posts nothing and reads no reply. The session reads `ev_status` in a later turn. The runner and the page treat a `claude` item like any other.
- **A PI gets no tool of this server.** The PI option set keeps its strict empty MCP config, so the plugin's server does not start in a PI session (checked with the real CLI); `config.validate` refuses an `mcp__` tool in the PI allow list; and the server refuses every call when the PI variables are set.

## 11. Follow-up questions, and updates across surfaces (0.2.0)

Owner request (2026-12-03): "EV should be able to reply directly in the chat to ask for follow ups, and also update on the state of research when it gets replies from elsewhere."

**Surfaces.** An item has an origin surface: the page (a manual item), a channel thread (the gate's name) or a Claude session (the gate `claude`). There are three in all. `agent` and `runner` are sources of events that are no surface.

**The ask kind `question` (adds to 5.2 and section 9).** A free-text question to the requester. Fields: `ask` (the question, at most 600 characters), `why_now` (what the answer changes), `project`, `by`, `free_text: true`, `choices: []`, no pick, `level: planned`, `rests_on` 0 to 5. A question of an item that is not accepted has `project: intake` and `item_id`. A scope question (`scope: true`, 0.4.4, section 25) may be 2,500 characters; one may be live per project, outside the cap of 2. `asks.refusals` holds each rule; `asks.add` refuses a question over the cap under the lock: 2 live per project, 1 live per item that is not accepted. Its decision row is `end: answer, key: "", text` (the reply: required, at least one word, at most 4,000 characters). `rows.end_ask` refuses a key for a question, and a text for every other kind.

**Who raises one.** The agent: `ev pi question --ask ... --why ...`, then it ends the turn with status `waiting`. The runner at intake: the intake-question call may reply `{"unclear": true, "question": "..."}`; the runner then raises the intake ask as before and one `question` tied to the item. The intake-question call runs only for a channel item when a decision skill is set (as in section 9).

**Where it shows.** The page: a card with the question, the why, a reply box and Record (`Enter` in the box records; no reason box). The origin thread: a post of kind `question` (the question, one line why, "Reply in this thread."), under the post rules of 5.8: `post: true` and an item of the gate that is not dropped. Section 12 changed this: a question asked before acceptance is posted in the thread too; a reply in the thread answers it. A Claude session: `ev_status` returns `questions: [{ask_id, question, why}]`.

**Who may answer.** The owner on the page (`by: owner, via: page`). In the item's thread, a reply that matches no choice key of a live ask, while a question of the item or project is live, is the answer to the oldest live question: from the owner (`by: owner`), or from anyone when `channel_answerers` is `everyone` (`by: person` with the author). A Claude session with `ev_reply {ask_id, text}` (`by: person`, author "a Claude session", `via: claude`), only for a question whose item came in through the gate `claude`; it answers no other kind of ask. The first answer wins; a later one gets the first back.

**Delivery.** The answer path of section 9, unchanged: one turn `answer:<ask_id>`, delivered once, sent again after a failed turn. The prompt quotes the reply in a fenced data block with who answered and where. A question of the project `intake` is stored with its item: its answered questions are quoted in the first prompt (`follow_ups`), and the first reply makes one more intake-question call that sets the item's proposed question (`items.jsonl` row fields `question`, `refreshed`; once, also when the call fails). The server joins that question onto the intake card; `items.accept` uses it. The runner withdraws a question that is still live when its item's intake ask ends.

**Floor.** `floor.route` returns `owner` for kind `question` before it reads the config; `floor.pick` returns at once: no call, no row.

**Events (new file `events.jsonl`; replaces "What is posted, and when" of 5.8).** One writer, `items.add_event(item_id, project, kind, text, source_surface, ref)`, under the lock. Row: `id` (a count), `item_id`, `project`, `kind`, `text`, `surface`, `ref`, `at`. Kinds: accepted, dropped, question, answered, ask, finding, step, chat, stopped, done, restarted, file. `text` is one short sentence built in code from the rows, cut at 200 characters; it never holds model prose, a reply, a finding or source lines. With a `ref`, a second event of the same item, kind and ref is not written. Events are written where the rows are written: `items.raise_ask` (asks.add and the event), `items.end_ask` (rows.end_ask and the event), `items.add_finding`, `server.chat`, the channel base for a reply that is no answer, and the runner (accept, a step boundary in `status.json`, stopped, done, the agent's chat reply). Nothing scans for changes.

**Fan-out (replaces step 7 of 5.4).** The last step of a tick, per channel: the events with an id over the channel's cursor (`cursors.json`, key `events:<gate name>`). Each event of an item of that gate that did not come from that gate becomes `channel.post(item, kind, ref, text)`; the cursor then moves, also when posting is off. The post key and the post rules of the channel base are unchanged, so a post is sent once across ticks, a restart and a lost cursor. For `ask` and `question` the post is built from the live ask row (the ask's sentence, choices, pick and page link; or the question, the why and where to reply), never from source lines. Each post ends with the state line, built in code: "Now: waits for acceptance | running | waits for a decision | waits for a reply | done | stopped." and then "Posted by EV <version>". The page: `/api/state` returns the events of the selected project that did not come from the page; the chat view shows them as small lines with a chip for the surface. A Claude session: `ev_status {since}` returns `updates` (events that did not come from a Claude session, with an id over `since`) and `cursor`.

**Chat.** A chat row holds `via` (the page, or a gate's name). The content of chat on the page is not posted to a channel: the owner's message and the agent's reply each write a `chat` event with the text "The owner and the agent talked on the page.", and a thread gets at most one such post per 10 minutes per item (`runner.CHAT_MIRROR_SECONDS`, an engine limit). The agent's reply to chat that came from the thread itself is posted in that thread, whole (kind `chat`, key the chat row id). A reply in a thread that is no answer (owner chat, or feedback) writes a `chat` event "Reply in Slack from <name>.", so the page and `ev_status` show it.

**MCP (replaces "Tools, exactly four" and "Pull only" of section 10).** Five tools: `ev_request`, `ev_status`, `ev_reply`, `ev_findings`, `ev_asks`. `ev_reply` is the second tool that writes: one decision row for one follow-up question of a request made through the gate `claude`. No tool accepts an item, answers a decision, withdraws an ask, writes spend or chats to a PI. The gate is still pull only.

**Trust.** A reply to a question is text from a person or a session that reaches an agent. It is data: it enters a prompt only inside a fenced block that says so, like a request. Under D14 anyone in the channel can give that reply when `channel_answerers` is `everyone`.

**Not built.** A question is not asked by the runner for a manual item or an `ev_request` item (no intake-question call runs for them). An event that a channel did not post (posting off) is not posted later.

## 12. Asking in the thread, the records helper, finding text at a close (after 0.2.0)

**The intake ask in the thread (replaces promise 2 of 5.8 and "Where it shows" of section 11 where they name an accepted item).** Owner ruling (2026-12-03): "EV should ask the question in the thread for that opened project." Reason: the ask must be asked where the request was made. The base rule of `Channel.post` becomes: a thread of an item stored for this gate (an item exists only because a message mentioned EV in the gate channel), while its intake ask is live or after it was answered `accept`; after a drop or a withdraw only the `dropped` post (sent when the drop came from another surface, like "accepted"). The other rules stay: `post: true`, once per `(gate, thread, kind, ask_id)`, the version line, `MAX_POST`. The intake ask of a channel item gets an event under the same lock as its row (`items.add_item_with_intake(..., announce=True)`, only from the runner's ingest): kind `ask`, source `runner`, ref the ask id. The fan-out posts it like any ask, so the no-old-news rule holds: an item ingested before this change has no such event and gets no post; an item ingested while posting is off has its event passed by the cursor. The intake post adds the proposed research question and how to answer in the thread ("accept" for the accept choice's budget, "accept 20", "drop"). A manual item or a `claude` item gets no intake event (no thread). Who may answer is not changed (D14, `channel_answerers`); this only makes the ask visible.

**The records helper.** Owner ruling (2026-12-03): other people in the thread can ask EV a question, answered by a tool-less helper. A reply in the thread of an accepted project, from a person who is not the owner, that answers no ask and no live question, is a feedback row as before (section 9), and is also handed (after the lock is let go) to `runner._offer_records`. That runs one `driver.one_shot` with the fixed option set `records_opts`: no built-in tool, no allow rule, no MCP, project settings only. Its prompt (`prompts/records.md`) holds EV's records of the project, built in code (`runner.records_of`: the question, the state line, the event texts, the findings as claim and how sure, the open asks' sentences) and the person's text in a fenced block marked as data. It answers only from the records, says "EV has no record of that yet." otherwise, and quotes no source lines. The answer is posted with `channel.post(item, "answer", <reply ref>, "From EV's records:\n...")`. It runs only when the gate has `post: true` and the item has a project, at most `RECORDS_PER_THREAD` (3) times per thread in `RECORDS_WINDOW_SECONDS` (3600); the count is the `turns.jsonl` rows of purpose `records:<gate>:<thread>:<ref>` in the window plus the calls waiting in the pool. Over the cap: feedback only, one log line. A failed call posts nothing and logs one error. The person's text never reaches a PI: section 9's rule "never reaches a PI as an instruction" now reads "never reaches a PI"; the records helper is the one model that sees it, and it has no tools. Its turns are in `turns.jsonl` (project empty) like every one-shot; like every turn, they are no spend row (spend is declared dollars of paid APIs, section 6).

**Finding text at a close.** Owner ruling (2026-12-03, verbatim): "No finding text unless project / milestone closed." While a project runs a finding is posted only as its event sentence ("A finding was recorded (sure: ...)."). A milestone is the closest thing EV has: a loop step that closed (`step_boundary: true` in `status.json`, event `step`). The project closes with `done`, or with `stopped` (closed before done; treated like done). The post of a `step`, `done` or `stopped` event lists the findings whose event came after the project's previous close event and before this one, so no finding is posted twice; at `done` the earlier ones were already in the step posts. Each is "- <claim> (sure: <how sure>)", built in code from the finding row, never its source. As many whole findings as fit in `MAX_POST` with the state line; the rest are counted in a last line "N more on the page: <address>". A finding event carries the ref `finding:<n>` (its place among the project's findings); an event with no such ref (written by 0.2.0) names no finding, so an upgrade posts no old finding. The records helper may still quote findings mid-project: that is a direct answer to a direct question, not an update, and the ruling is read as being about updates. Whether the ruling should also hold the helper back mid-project is open for the owner.

## 13. After the first real Slack thread (2026-12-03)

**EV's own post is no reply (adds to promise 5 of 5.8 and to "Channels" of section 9).** EV posts through the owner's connector, so Slack gives each post back as a reply whose author id is the owner's (seen 2026-12-03: EV's intake ask post became a feedback row). Without a rule, after acceptance each post ("Agent reply: ...", "A loop step closed.") would be owner chat, the PI would answer it, the answer would be posted and read back: a loop that spends the owner's quota; and a post could answer a live question (or an ask with a choice key such as `Agent`). The rule, in `handle_reply` under the lock and before any other effect: a reply is EV's own when (a) its ref equals the `ref` of a sent post of the same gate and thread in `posts.jsonl` (the hook `_post` returns the posted message's id when the channel knows it; Slack's send result gives `message_context.message_ts`), or (b) its last non-empty line is "Posted by EV <version>", any version (posts of older versions stay in threads). Such a reply is marked handled and writes nothing else: no feedback, chat, event or answer, no records-helper call. A bad line in `posts.jsonl` makes the reply a retry (fail closed). (a) is the strong check, because Slack rewrites the text ("- " to "• ", links to `<url|label>`); (b) covers a send result without a ts, a post whose `ok` row was not yet written, and a gate whose owner id is not the connector's user. (b) applies to any author: a person who ends a message with the signature only drops their own message, which is harmless; it can make EV skip no one else's message. `Channel.ingest` drops a signed message too, so a post can never become an item. The Slack parser removes the connector's "*Sent using* <@U...|Claude>" last line from a message's text, like the reactions and thread lines. `FakeChannel` gives each post back as an owner reply by default (`echo`), so every runner test also covers this.

**Only the owner steers (replaces the default of D14; itself replaced by section 14, which removes `channel_answerers` and every choice-key reading of a reply).** Owner ruling (2026-12-03, verbatim): "Anyone can ask about research, but only owner can steer it". It replaces the earlier ruling that made `everyone` the default of `channel_answerers`; the default is now `owner`, and `everyone` stays as an opt-in. Steering is answering an ask (accept, drop, a decision, a budget) or a follow-up question; asking is served by the records helper (section 12). With `owner`: another person's reply that starts with a choice key of a live ask is feedback, and the thread gets one fixed line built in code, "Only the owner can answer this ask." (post kind `question`, key `owner-only:<ask id>`, so once per ask, and never in the way of EV's own question post for that ask); no model call. Another person's reply while a follow-up question is live is feedback and, on an accepted project, is offered to the records helper like any other reply that answers nothing (it may be a question to EV; the cap per thread holds).

**Slack read intervals.** Owner ruling (2026-12-03, verbatim): "We can set that threads are checked every 5 mins". Each read is one one-shot turn of about 200k tokens of the owner's quota; at a 20-second tick the reads used up the owner's 5-hour quota once. Three top-level config fields (top level, not per gate: the cost is the one connector and the one quota, and the gate object has no timing today): `slack_replies_seconds` (default 300), `slack_replies_waiting_seconds` (default 60), `slack_ingest_seconds` (default 0, every tick as before); each a number of seconds from 0 (every tick) to 86400, refused by `config.validate` otherwise. The runner's `_ingest` and `_replies` of a gate of kind `slack` run only when the interval has passed since the last read began; the begin time is kept in `cursors.json` (`read:ingest:<gate>`, `read:replies:<gate>`), so a restart waits too; a time in the future (the clock moved back) reads at once. A read that fails is not tried again before the interval. For `config.ASKED_LATELY_SECONDS` (900) after EV posted an ask or a question that is still live in an open thread of the gate (a `posts.jsonl` row with `ok: true`), the replies interval is `min(slack_replies_seconds, slack_replies_waiting_seconds)`: the owner will likely answer soon. The rest of the tick (accept, decide, project turns, fan-out) runs every tick. A reply in a thread, including chat meant to steer the agent, so reaches EV up to `slack_replies_seconds` after it was written and reaches the agent after the agent's current turn. `ev status` prints the intervals; `ev init --show` prints the config.

**The repo's own stash and regain skills at EV's compact (adds to 5.6 and "Context care" of section 9; the stash turn is replaced by the suggestion of section 15, which names the skill).** Owner requirement (2026-12-03, verbatim): "EV runs a /pre-compact-stashaway before the compact. It shouldn't just do a raw compact at 300k." Config `stash_skill` and `regain_skill` (default "", a plain skill name: letters, digits, `.`, `_`, `-`, at most 64, starting with a letter or digit; `ev init --stash-skill NAME --regain-skill NAME`). When the project's repo has `<repo>/.claude/skills/<name>/SKILL.md`, the stash turn tells the PI to run that skill by name first, and still to write the hand-off file (naming the documents the skill wrote, last line `Next action:`); `verify_handoff` is unchanged. The regain turn tells the PI to read the hand-off and run the regain skill. A repo without the skill gets the earlier wording. The PI option set allows `Skill` (default `pi_allowed_tools`), runs with the repo as its working folder and `--setting-sources project`; `docs/e2e.md` measured that such a session still lists skills in its init event, but that a project skill under `.claude/skills/` runs in a PI session was not checked with the real CLI. This applies only to EV's own compact (a step boundary above `compact_at_tokens`). A compact that the CLI does by itself inside a turn (near 367k) runs no skill: only the PreCompact hook text and the `pi.md` rule cover it. That gap is open for the owner.

## 14. The main agent handles the replies and conversations (2026-12-03, EV 0.4)

Owner rulings (2026-12-03, verbatim): "Instead of making the reply response deterministic, can we get the main agent to handle the replies and conversations?", then, between a separate reader model and the main agent: "Main agent handles all of it." Also: "Anyone can ask about research, but only owner can steer it" and "EV should monitor the threads where the research started ... So that research can be steered remotely." Reason, from real use that day: the owner wrote "Start it" (not the key `accept`) and nothing started; with two repos `accept` gave "Which repo? Answer on the page." and the reply "eluve-py2" was feedback; a request said "Let me know if you understand the ask before proceeding" and nothing could answer before acceptance; the request said "Budget $1" and the grant was the $5 default.

**Replaced.** The thread grammar of sections 9 ("an owner reply that maps to one choice"), 11 ("a reply that matches no choice key ... is the answer to the oldest live question"), 12 (the intake post's "accept 20" hint) and 13 (`OWNER_ONLY`) is gone: `parse_answer`, `QUESTION_REPO`, `QUESTION_REASON`, `OWNER_ONLY`. No reply answers an ask by itself. D14 and the `channel_answerers` field are replaced: the field is removed; a config.json that still has it loads and the field is dropped (`config.RETIRED`). The runner's intake follow-up question (section 11, "the runner at intake ... unclear") and the refresh of the proposed question are removed: the agent asks in talk mode. One way to do things.

**Talk mode.** A new item of a channel whose author is the gate's owner gets a project row at once in state `talk` (`items.open_talk`): a talk session id, a token, `talk_repo`, no work session, no repo, no grant. Its first turn (`talk:start`) runs with the fixed **talk** option set (`driver.talk_opts`): built-in tools only Read, Glob, Grep, Skill, Agent (the one foreground scope scout, section 25) and Bash; Bash allowed only for `ev pi begin*` and `ev pi answer*`; Edit, Write, NotebookEdit, WebFetch, WebSearch denied; a PreToolUse hook on every tool, `ev pi guard --talk`, refuses any tool but those and any command that is not `ev pi begin|answer` with no shell character (`guard.talk_refusal`), so a repo's own allow rules cannot widen it; `prompts/talk.md` as the appended system prompt; no MCP. The prompt (built in code) holds the request, the repos and the default budget as data (`budget_max_usd` until 0.4.6, section 27). The turn's text is posted in the thread ("Agent reply: ..."). Every later owner reply in the thread is an owner chat row with its `ref` and `sent_at` (the reply's own time when the channel knows it: a Slack ts) and is delivered to the talk session at the next tick. An item from another person gets no project and no agent: it is stored, shown on the page, and its thread gets one code-built line; its agent starts when the owner replies in the thread (that reply opens the talk) or the owner accepts on the page (no talk; a normal start). Cost: every owner request costs one talk turn of the owner's quota at once, and each owner reply one more.

**The start, by the agent.** On a go in a reply, the agent runs `ev pi begin --repo <name> --budget <usd> --title "<title>" --reply <ref>`. The command (code) refuses: a project not in talk; a repo that is not one configured repo (by name or path); a budget that is not a finite number above 0 (`items.grant_problem`; the cap `budget_max_usd` is retired in 0.4.6, section 27); a title that is not one line of 1 to 60 characters with no control character; a ref that is not an owner chat row of this project from its gate's thread (only the owner's replies become such rows; another person's reply is feedback); an intake ask that already ended (the first end wins: the page's answer, or a drop, is named in the refusal). Then one decision row: `end: answer, key: accept, by: agent, via: <gate>, reply_ref, budget_usd, repo, title`, reason "The agent read the owner's reply <ref> as the go." `rows.end_ask` refuses `by: agent` with no `reply_ref`, and a `reply_ref` with any other `by`. The runner's accept step then moves the talk row to `start` and writes the grant (`by: owner`, source `intake <ask id>`: spend allows only the owner as granter; the decision row says the agent read it). The `accepted` event's text is code-built, "Started in <repo> with a $<n> budget. Project <id>: <title>.", and its surface is `agent` when the agent recorded it, so the thread gets it. The agent may also record a drop: `ev pi answer --ask <intake> --key drop --reply <ref>`.

**Later asks.** The owner's thread reply reaches the running agent as chat with its `reply_ref`; the agent records an answer with `ev pi answer --ask <id> --key <key> --reply <ref> [--reason ...] [--budget <usd>]` (a question takes no key: its answer text is the reply's stored text, copied in code; `--budget` only for a `budget` ask, under the same check, as a grant row `owner said`). The ref must be an owner reply of this project's thread written after the ask was raised (`sent_at`, else when EV stored it). Such an answer is not delivered back to the agent as an answer turn (it recorded it). The page keeps its explicit buttons; whichever answer comes first wins, the second gets the existing 409.

**The session hand-over (D15 is about compacts).** A `claude` session is tied to the folder it started in. Talk mode runs in `talk_repo`: the item's repo when it names a configured one (a `claude`-gate item), else the first configured repo; the other repos are `--add-dir`. At the start: when the chosen repo is the talk repo and a talk turn ended ok, the work session is the talk session (`session_id = talk_session_id`; the first work turn resumes it with the PI option set: the option set is passed per turn); otherwise a new session starts in the chosen repo and its first prompt quotes the talk (owner lines and the agent's own) as data, `talk_before_start`. D15 ("a fresh session is never started in place of the compact") is about keeping a working context; before the start there is no working context, only a conversation that is carried over whole in the prompt, so a new session there does not break it. Chosen over a neutral talk folder under the state dir: no exception to driver promise 5 (cwd inside a configured repo), and with one repo, or the first repo, there is no hand-over at all. Not checked with the real CLI: that a resumed session takes a wider tool set and a different appended system prompt.

**Latency (worst case).** A reply reaches EV at the next replies read: up to `slack_replies_seconds` (300) after it was written, or `slack_replies_waiting_seconds` (60) for 15 minutes after EV posted an ask, a question, or the agent's reply in that thread (the talk reply counts). It reaches the agent at the next tick when no turn is live (talk mode, or a project that waits on an ask), else when the current turn ends (up to `turn_limit_seconds`, 3600). So a "start it" is seen in about 1 to 5 minutes plus one tick; the start line follows the begin by up to two ticks.

**Kept.** Only replies whose author id is the gate owner's reach any agent (`Channel.is_owner`); EV's own posts are ignored (section 13); the records helper answers other people on an accepted project (section 12); finding text only at a close; the fan-out; the read intervals; the deny lists, blocked parts and deploy commands.

**Titles (data side).** A project row may hold `title`: set by `ev pi begin --title` (required) and by `ev pi title --text`; one line, 1 to 60 characters, no control character. Code-built thread lines name it when present ("Project p1: <title>"); MCP `ev_status` returns it. A fallback title for projects without one, and the page, are built elsewhere (the page branch).

**Agents' skills: `pi_plugins`.** Owner (2026-12-03, verbatim): "EV should also include all the skills from /jet-skills, in particular, the fanout research and design ones." Config `pi_plugins` (default []): each entry an installed plugin id `name@marketplace`, resolved at each turn through the CLI's `plugins/installed_plugins.json` (user scope, newest `lastUpdated`; the install path carries the version, so it moves on update), or an absolute folder. The PI and talk option sets add `--plugin-dir <folder>` per resolved entry; no other set does. An entry that does not resolve is skipped with one log error; the turn runs. Checked with the real CLI (`docs/e2e.md`): with `--setting-sources project` a user plugin does not load, and `--plugin-dir` loads its skills as `<plugin>:<name>`. A listed plugin is trusted code: the CLI gives no way to load only its skills, so its hooks (and possibly MCP servers) may load too. `stash_skill`/`regain_skill` are found in the repo's `.claude/skills/` first, else in a resolved plugin's `skills/`, named `<plugin>:<name>` (the manifest's name). `pi.md` tells the agent to put proposals through a research-review skill and designs through a design-review skill when it has them, and to keep fan-outs small. `ev init --pi-plugin`, `ev doctor` checks each entry.

## 15. Compaction: the agent decides, EV suggests (2026-12-03, EV 0.4)

Owner rulings (2026-12-03, verbatim): "compaction should allow the main agent to decide, we only suggest. Ie: we tell the agent to stash, then when it is ready to compact, it should ping EV to run the compact." and "the research model should be the one to decide the good time to compact, we only suggest. So 'stash now' is probably too aggressive." Reason: a compact forced at a step boundary can cut the agent's work at a bad moment; the agent knows when its earlier context is no longer needed.

**Replaced.** Section 5.6 steps 1 and 2 (the stash order turn and `care.due`), the `stash` care state, and the stash prompt of section 13 are replaced. D7 now reads: the agent stashes and asks for the compact; EV compacts in the same session, then regains.

**The suggestion.** When the project's last turn ended ok above `compact_at_tokens`, EV appends a note to the next prompt it sends anyway (continue, chat, answer, remind; never a turn of its own): a suggestion, not an order, naming the hand-off path, its sections, the `Next action:` line, the configured `stash_skill` when found, and `ev pi compact`. Once per crossing of the mark (a compact after the last note starts a new crossing), then again only after `care.HINT_EVERY_TURNS` (5) more turns of the project. No note while care runs or a `care` ask is live.

**The ping.** `ev pi compact` (`care.request_compact`): refused unless the project runs, no care is in progress, a turn of the project is live (the ping is made inside a turn), and the hand-off was written in that turn and has a `Next action:` line (`verify_handoff`, with the turn's start as `since`); the refusal says why, so the agent can fix it. On success the project's `care` becomes `compact`; when the turn ends the runner sends `/compact Keep the path <handoff.md> and the next action.` in the same session, requires `compacted: true` (else one `care` ask), then the regain prompt (with `regain_skill` when found). The agent may ping with no note. EV never forces a stash or a compact: without a ping, no compact happens however many turns pass. The CLI's own compact near 367k tokens is the only fallback; the PreCompact hook text and the `pi.md` rule to keep the hand-off current stay. A project row from 0.3 with `care: stash` is cleared to "" at its next care step (nothing is sent).

## 16. Project titles, and filter and sort on the page (2026-12-03, EV 0.4)

Owner requirements (2026-12-03, verbatim): "the answers and findings view in the web app needs to show the title of the research, not just p1/p2" and "We can also add sort functions / filter functions, so only specific findings from certain projects and/or sureness can be viewed".

**Titles.** A project row may hold `title` (a string; absent or "" when none). The runner writes it; the page server only reads it. `ev/titles.py` makes the title that the page shows, in code, with no model call: `clean(text)` gives one line, stripped, no control or format characters, at most 60 characters (cut on a word boundary with "…"), or "". `fallback(item_text, mention)` builds a title from the request text: it removes a leading gate mention (each gate's `mention`, case-insensitive, with the comma, colon or space after it), changes Slack link markup `<url|label>` to the label and removes a link whose label is a URL, a bare URL, `<@user>` and `<!here>`. Then it takes the first sentence (a new line also ends a sentence) that has three words or more and does not end in a colon (a sentence such as "look at this thread:" points at a link, so it is no title). `title_of(project, item, cfg)` is the cleaned project title, else the fallback of the item text, else of the project question, else the id: never "".

**/api/state.** Each entry of `projects` holds `title` and `item_id`. Each live ask of the project `intake` (an intake ask, or a question of an item that is not accepted) holds the `title` of its item. Each answer holds `title` (of its project, or of its item before acceptance) and `item_id` when its ask has one. `sure_values` is `asks.SURE` (strongest first). The page joins findings, spend and agents rows on `projects` by id. Titles go into the page as text only (the page sets no markup from a string). Findings are not capped (the whole file, newest first); answers stay capped at `MAX_ANSWERS` (200).

**The page.** Where a project is named (the queue, the decision card, the question card, spend and agents, answers, findings, and the tick boxes of the filters) the page shows the title as the main label and the id as a small `project` chip after it. A request not yet accepted shows its item id (`item-4`). A long title is cut with an ellipsis; the full title is in the tooltip. The findings view has: tick boxes by project (labelled with the title and the id chip), tick boxes by how sure (the values in `sure_values` that some finding has), and one sort control (newest first, the default; oldest first; most sure first, ties newest first; by project, in title order, then newest). None ticked in a group means all. Filters are AND across groups and OR inside one. A line says "N of M findings"; when nothing matches the view says "No findings match." with "Clear filters". The answers view has the same project filter and count line; an answer to an intake ask counts under the project its item became (by `item_id`), or under its item while it is not accepted. All of it is one pure function in the page script (`filterSort`, between the markers `// <filter-sort>` and `// </filter-sort>`). The choices live in the page script, not in the drawn DOM, so the poll draws them again unchanged; they are stored in localStorage (`queue-findings`, `queue-answers`; the page already keeps the colour scheme there), so a reload keeps them.

**Checks.** `python3 -m ev.check_page` cuts `filterSort` out of `queue.html` and runs it in the headless browser on a fixture of two projects and three sureness values (each filter, each sort order). It loads the page with a stored selection, lets the poll bring new findings, and checks that the selection, the order and the count hold after the re-render. It fails when any drawn view shows a project id chip with no title before it.

## 17. Owner rulings on the 0.4.0 design review (2026-12-03, EV 0.4.1)

The design review of 0.4.0 (fanout-design-review) ended with eleven owner calls. The owner's answers, verbatim, and what they change. Where a ruling replaces an earlier line of this document, this section wins.

**1. The Slack workspace is inside the PHI boundary.** Owner (2026-12-03): "Slack is inside". EV keeps posting the agent's reply text, finding text at a close, ask and question sentences and choices, and titles whole in a thread (sections 11, 12, 14). No pointer-to-the-page line replaces them.

**2. Patient data in thread text is allowed.** Owner (2026-12-03): "allowed". `pi.md` and `talk.md` get no "no patient data in Slack" line. Their "quote no source lines" rule stays: it is about readability (a thread is for people), not about PHI. No prompt forbade patient data before, so nothing was removed.

**3. The records helper keeps quoting finding text.** Owner (2026-12-03): "no" (to "stop quoting finding text for non-owner askers"), with the earlier ruling of the same day, "Anyone can ask about research, but only owner can steer it". Section 12 is unchanged.

**4. The Slack one-shot sessions are locked.** Owner (2026-12-03): "yes". The read set and the post set (`driver.slack_read_opts(cfg, channel)`, `driver.slack_post_opts(cfg, channel)`) carry a PreToolUse hook on every tool (matcher `*`, the mechanism of the PI guard and talk mode): `ev pi guard --slack-channel <gate channel> --slack-tool <tool>...` (`guard.slack_hook`). It allows only a tool of the set (the read set: `slack.read_tools`; the post set: `slack.send_tool`) and only with `tool_input.channel_id` equal to the gate's channel. Every other call is refused (exit 2 with one "EV: ..." line), and so is any hook input that cannot be read, an empty tool list or an empty channel. The sessions still inherit the owner's settings and MCP servers (the connector needs them), so this hook, not an allow rule, is the limit. Not checked with the real CLI: that a `--settings` hook is merged with the owner's own settings in a session with `mcp: inherit`.

**5. Slack calls run off the tick.** Owner (2026-12-03): "yes". The tick hands each gate's ingest, replies read and fan-out (the posts) to the pool as jobs (`runner._channel_job`), at most one of each kind per gate in flight (`_slack_in_flight`, keyed by state dir, kind and gate); a tick that finds one in flight submits none of that kind. A job reads its cursor when it starts and moves it, under the state-dir lock, only when it ends; nothing else moves those cursors. Posts stay once per key (`Channel.post`). So a slow Slack call never holds the tick: the heartbeat stays fresh (the page does not say "runner off") and accept and agent turns are not delayed. The pool gets three more workers per gate. Not built here (the owner's added note, which needs a decision about a Slack token first): reading the threads without a model call and telling the front desk only on a change.

**6. An answer the agent records is told in the thread.** Owner (2026-12-03): "yes". An end row with `by: agent` (the agent's reading of the owner's thread reply, `ev pi answer`) writes its event from the source `agent`, not from the thread, so the fan-out posts it in the thread, keyed by the ask id (once): "Dropped: the agent read the owner's reply as a drop.", "The agent recorded the owner's reply as the answer to ask <id>: <key>.", "The agent recorded the owner's reply as the answer to question <id>." An agent's accept is told by the `accepted` event, as before.

**7. A step boundary is a milestone closed.** Owner (2026-12-03): "yes". `pi.md`: `step_boundary` is true only when a milestone closed: a step of the work is finished and its findings are recorded; EV then posts that step's findings in the thread; the agent sets it for no other reason (it was "when earlier context is no longer needed"). Context care stays tied to the boundary as section 15 has it: the suggestion tells the agent to compact at a point it judges good, at or after a step boundary, never in the middle of a task. The suggestion itself is still due by tokens alone (section 15); EV does not wait for a boundary to make it.

**8. A budget answer on the page grants budget.** Owner (2026-12-03): "yes". `POST /api/answer` on a live `budget` ask writes, after the end row, the grant of the chosen choice's `usd` when it is a number above 0 (`items.budget_choice_usd`), through `items.budget_grant` (by `owner`, source `owner said`): the one writer that `ev pi answer --budget` also uses. The agent's path checks `grant_problem` first (a finite number above 0; no cap since 0.4.6), as before; the page does not: a page grant is the owner's own input, like the intake budget on the page. A grant that `spend` refuses is a reply "The answer is recorded; the grant was refused: ...".

**9. Reading the state needs the page token.** Owner (2026-12-03): "yes". `GET /api/state` (the only GET that returns state data) needs the page token in `X-EV-Token`, as every POST does: 403 without it or with a wrong one. The page and `tokens.css` are served without it (the page carries the token). The page sends the token on its state read. `python3 -m ev.check_page` checks 403 without the token, 200 with it, and that the page draws.

**10. The state dir is an approved place for PHI copies.** Owner (2026-12-03): "yes". `~/.ev` (or `$EV_HOME`) holds Slack text, the agents' replies, findings, chat, copied source lines and post text; it is approved for them, with no retention rule. Its folders are made mode 0700 (`paths.ensure`, as before); a file EV makes there is made mode 0600 (`paths.private`: the JSONL rows of `rows.append`, the JSON files of `rows.write_json` as before, the log files of `ev start` and `ev mcp`). A file that exists keeps its mode.

**11. The Linear gate stub is removed.** Owner (2026-12-03): "yes". `ev/channels/linear.py` and its registration are gone; `channels.KINDS` and `config.GATE_KINDS` hold only `slack`. A config gate with `kind: linear` is refused with "gates[<n>].kind: the Linear gate is not built (it was an unfinished stub and is removed); use slack.". A Linear gate stays planned (G9, D9).

## 18. Slack through a bot token, no model call for reads and posts (2026-12-03, EV 0.4.1)

Owner (2026-12-03, verbatim): "I think the reading of slack sessions can happen faster, since we don't need an LLM to read now. Only when there's a change do we send the update to the front desk." He chose a Slack app with a bot token (scopes channels:history, groups:history, channels:read, groups:read, chat:write, users:read; 0.4.4 adds files:read and files:write, section 25). Reason: each connector read or post was a one-shot `claude` call of about 200k tokens (on 2026-12-03: 441 ingest reads, 191 replies reads, 20 posts).

**Transport (`ev/channels/slack_api.py`).** `SlackViaApi` is a second channel class of the gate kind `slack`; `channels.make` picks it when the bot token file exists, else `SlackViaClaude` (the connector path stays as the fallback, with its tests). The gate's name (`slack:<channel>`), its items, its cursors and its post keys are the same for both, so a switch keeps the state. `SlackApi.call` is one Web API call over `urllib`: a read method as GET with query parameters, `chat.postMessage` as POST with a JSON body; the token goes only into the `Authorization` header. Methods used: `auth.test` (the bot's `user_id` and `bot_id`, once per channel object, so once per runner start), `conversations.history`, `conversations.replies`, `chat.postMessage` (with `thread_ts`), `users.info` (a person's display name, cached), and in `ev doctor` `conversations.info`. Paging follows `response_metadata.next_cursor` (at most 10 pages of 200).

**Fail closed.** An HTTP status other than 200, a body that is not JSON, and `ok: false` raise `SlackError` with the method and Slack's error code only (never the token): the read returns nothing and its cursor stays, the post counts as not sent; one log line each. HTTP 429 sets a wait of `Retry-After` seconds (1 to 3600; 30 when absent), and so does an `ok: false` with `ratelimited` (30 s): until then every call fails at once with no request.

**The token file.** Config `slack_bot_token_file` (default "": `<state dir>/slack_bot_token`, which is `~/.ev/slack_bot_token` for the default state dir; a test's temp state dir never reads the owner's file). `read_token` refuses: a missing file, one that is not a regular file, one not owned by this user, one with any group or other permission bit (mode 600 or 400 only), and content that is not one `xoxb-` token. A refused file makes every call fail closed; there is no silent fallback to the connector once a file exists. The token is never logged, echoed, put in argv, or put in the env of a child process.

**Reads.** Ingest: `conversations.history` with `oldest` = the cursor; a person's top-level message becomes an item (EV's own messages, messages with no `user`, thread replies and system subtypes such as joins and edits do not); the cursor moves to the newest message seen. Replies, only on a change: one `conversations.history` scan from the oldest open thread (`inclusive`) gives each parent's `latest_reply`; `conversations.replies` runs only for a thread whose `latest_reply` is newer than its mark, or whose parent the scan did not find. A thread whose read fails keeps its mark; the others are read. The cursor format (a JSON object of marks per thread) is the connector's. Text is unescaped (`&lt;`, `&gt;`, `&amp;`) on read and escaped on post.

**Own posts.** A post's author is now the bot. A message whose `user` is the bot user or whose `bot_id` is the bot's is skipped in the channel, before `handle_reply` (the strongest check); the ts check and the signature fallback of section 13 stay behind it.

**Mentions.** The gate's `mention` text ("Hey EV") still makes an item; a real `<@BOTID>` mention of the bot does too (`Channel._mentioned`, a hook; the connector has none).

**Intervals.** Config `slack_api_poll_seconds` (default 10, 0 to 86400) is the interval of both reads through the API (`Channel.read_every`); `slack_ingest_seconds`, `slack_replies_seconds` and `slack_replies_waiting_seconds` stay for the connector. The runner sleeps at most that long between ticks (`Channel.wake_every`, `runner._sleep_seconds`), so a tick runs every 10 s when the API is used. The reads stay off the tick (section 17, ruling 5).

**`ev doctor`.** With no token file: `pass  slack bot token: none at <path>; Slack is read through the connector (one model call of about 200k tokens a read)`. With one: the file (`pass  slack bot token <path> (mode 600, yours)` or `FAIL  slack bot token: <path> has mode 644, not 600; run chmod 600 <path>`, or `... is owned by uid <n>, not by this user; it must be yours`), `auth.test` (`pass  slack auth.test: bot user <id> in team <team>` or `FAIL  slack auth.test: auth.test: <error>`), and per Slack gate `conversations.info` (`pass  slack bot in channel <id>` or `FAIL  slack bot in channel <id>: not a member; invite the app to the channel`). The connector check of a gate runs only when no token file exists. `ev status` says "slack reads: through the bot token (no model call), new messages and changed threads every 10s".

**Not checked against the real thing.** No call was made to the real Slack API: the transport is tested with a fake HTTP layer only. The message JSON shapes follow Slack's documented Web API.

## 19. One live session per PI; the owner's messages reach a busy PI (2026-12-03, EV 0.4.1)

Owner (2026-12-03, verbatim): "PIs should be able to answer Slack in between turns as long as they are idle, such as when waiting for subagents". Evidence: the CLI spike of 2026-12-03 (CLI 2.1.336; `docs/e2e.md`): with `claude -p --input-format stream-json --output-format stream-json --verbose --replay-user-messages` and stdin kept open, each stdin line `{"type":"user","message":{"role":"user","content":"..."}}` is one user message; a line sent mid-turn is taken in at the next tool round; a line sent while idle starts a new turn; a foreground Agent call holds a line until it returns; with `run_in_background: true` the turn ends at once and the CLI starts a turn by itself when the subagent ends; `total_cost_usd` is a running total per process; closing stdin ends the process after the background agents; a hard kill loses them. Replaces D11 ("chat reaches the PI at its next turn boundary") for a PI with a live process, and the "Other limits" line that a chat message waits for the turn boundary.

**The driver (`ev/live.py`).** `LiveDriver` is the runner's driver (a `ClaudeCliDriver`). The PI option set has `live: true`; its `start` and `send` go to the project's one live process; every other set (talk, proxy, Slack connector, front desk) stays one process per turn. Talk sessions are not live (simpler: a talk turn is short and ends in a post). The live path keeps the driver's promises in its own code: cwd inside a configured repo; the session lock (`sessions/<id>.lock`, non-blocking flock) held for the life of the process; the `agent_sessions.jsonl` row before a new session starts; one start row and one end row per turn; the turn limit. A process is opened on demand: `--session-id` for a new session, `--resume` for a known one. `send` writes one line and waits for the result of the turn that took it in; a second turn line while one waits is refused ("session busy", no row), as before.

**Turns from the stream.** A reader thread splits stdout into turns. `system/init` opens a turn: its start row (with the process pid) carries the purpose of the oldest line not yet taken in, or `wake` when no line waits (the CLI started it: a background agent ended). A replayed user event (`isReplay: true`, no parent tool use) marks the oldest pending line delivered, in order (FIFO): the replay of a slash command does not repeat its text (seen for `/compact`). `result` ends the turn: the end row has `ok`, tokens, `compacted`, and `cost_usd` (the difference of the running `total_cost_usd`); a `wake` turn that took in a runner line is relabelled with that line's purpose, so "delivered" (an ok end row of the purpose) still holds. EOF ends any open turn `ok: false` ("process ended (exit N)", or "turn limit") and every waiting line; the session lock and the process record (`run/live-<project>.json`) go. The next turn line opens a new process with `--resume`: a dead process is resumed at the next tick.

**Chat.** Chat states are real now: `queued` (in EV), `delivered` (the process took the line in), `answered`. The owner's chat to an idle project is a turn line as before (`chat:<ids>`; the turn's final text is the answer when no `ev pi reply` answered first). The owner's chat to a busy project with a live process is written at once (`runner._steer_chat`, `LiveDriver.steer`, keyed by chat id so a line is written once per process): it reaches the agent at its next tool round. New PI command `ev pi reply --chat <id> --text ...` (token checked like every `ev pi` command; refused: an empty text, an id that is not an owner message of this project, a message already answered) writes the answer through `items.answer_chat` (the one writer of an answer: the `pi` row, its event, `answered`), so a reply to a message that came mid-turn is tied to its chat id and posted in its thread. A line that started its own turn still takes the turn's final text as the fallback answer. The chat prompt gives each message its `chat_id`.

**Wake turns and status.** A wake turn is recorded like any turn. `status.json` gets a fourth state, `background` (background subagents run): the runner sends nothing while the live process lives; when it is gone (restart, crash) the runner sends one `continue` that says the unfinished background agents are lost unless they wrote files. `pi.md`: start subagents with `run_in_background: true`, write status `background`, end the turn; answer owner messages as they arrive with `ev pi reply`. No PreToolUse hook forces background mode: the hook input cannot change a tool's input on this CLI without an untested field, so the rule is a prompt rule (see "Not checked").

**Turn limit, stop, restart.** Over `turn_limit_seconds` a turn's process gets its stdin closed; after `live.CLOSE_WAIT_SECONDS` (120, an engine limit) its group is killed; the end row says "turn limit". An option change (model, tools, prompt, folder, env) closes the process (waiting up to the same limit) and resumes the session with the new options. A project that is done or stopped has its process closed. `ev stop` sends SIGTERM to the runner and waits up to `CLOSE_WAIT_SECONDS` plus 15 s: the runner closes every live process (stdin) and waits for them in parallel, so background agents may finish; then whatever is left is killed. `recover` at a runner start kills a live process a dead runner left (its record names the pid; `is_turn_process` must hold), so two processes never hold one session.

**Budget.** A wake turn spends with no runner decision. After every turn of a live process the runner reads the spend file (`runner.after_live_turn`): when the project has a grant and its declared spend reached the grants, the session's stdin is closed (one log line), so no wake turn follows. The runner then sends no `continue` or reminder while the budget is spent: it raises one `stopped` ask ("has spent its budget. Continue anyway?", why_now "The budget is spent: ..."), and an answer `continue` lets the work go on until the next spend row. Spend is still declared dollars of paid APIs (D10, section 6); the CLI's `total_cost_usd` is recorded per turn as `cost_usd` and is not spend.

**Compaction.** As built (section 15). In a live process `/compact ...` is one more stdin line: checked with the real CLI (`docs/e2e.md`): it gives `compact_boundary` and a `result`, and the next line remembers the kept fact. No close and resume is needed.

**Migration.** Projects of 0.4.0 run per-turn processes and have their session id in `agent_sessions.jsonl`. After the upgrade their next turn line opens a live process with `--resume` of that id. Nothing is done by hand.

**Not checked against the real thing.** The fake stream process (`tests/fake_claude.py`) follows the spike's event shapes; the live driver itself was not run with the real CLI. Not tested by EV: a PreToolUse hook that forces `run_in_background`; memory and handle growth of a process over hours; a CLI update while a process runs.

## 20. A front desk per PI (2026-12-03, EV 0.4.1)

Owner (2026-12-03, verbatim): "Not all questions need the PI to respond. Very likely, only steering responses go to the PI. Can we get a Sonnet agent to be the front-desk for each PI?" Then: "One front desk per PI". Read scope: the same access for everyone (the owner and other people): EV's records and the project's experiment folder, read only; config `blocked_parts` stay closed. Earlier rulings that still hold: "Anyone can ask about research, but only owner can steer it"; Slack is inside the PHI boundary and patient data in thread text is allowed (section 17). This section replaces the records helper of section 12 (one way): `_offer_records`, `records_opts`, `prompts/records.md` and `RECORDS_PER_THREAD` are gone; its cap moves to the desk.

**Who gets a message.** On a project in state `start` or `run` whose gate posts, every thread reply (the owner's and other people's) is a desk message (`desk/<project>.jsonl`: `id, via, ref, author_id, author, owner, text, sent_at, state (queued|answered|forwarded|skipped), at`, one per via + ref; `items.add_desk`), written in `handle_reply` under the lock. `owner` is true only when the channel says the author is the gate's owner. Another person's reply is still a feedback row too. Talk mode before acceptance is unchanged (the talk agent is the PI before the start), and so is a gate that does not post (the desk could not answer there): the owner's reply goes to the PI as chat, as before. Config `front_desk` (default true) turns the desk off: then the owner's reply is chat, as in 0.4.0.

**The desk session.** One per project: `desk_session_id` and its own `desk_token` on the project row, written at the first message; the first message starts the session, each later one resumes it (`--resume`), so it remembers the thread. Model: config `front_desk_model` (default "sonnet"). A desk turn is one process per turn (not live), with project "" in `turns.jsonl` (so it never counts as the PI's turn) and purpose `desk:<gate>:<thread>:<ref>`. Its working folder is `desk/<project>/` under the state dir (the one cwd outside the configured repos that the driver allows, `driver.in_desk`): before each turn code writes there `records/records.json` (the question, title, state line, findings with how sure and source, events, open asks with their choices, granted and spent dollars) and copies of the PI's `status.json` and `handoff.md` (files 0600). The prompt holds the message in a fenced data block with its `reply_ref`, whether the owner wrote it, and the experiment folder. When the project is done or stopped, its queued desk messages are `skipped` and no desk runs.

**Tools (`driver.desk_opts`, `guard.desk_refusal`).** Read, Glob, Grep, and Bash only for `ev desk forward --reply <ref>` and `ev desk compact`; Edit, Write, NotebookEdit, Agent, WebFetch, WebSearch and Skill denied; no MCP; project settings only. A PreToolUse hook on every tool (`ev pi guard --desk <project>`) enforces it in code: a Read, Glob or Grep path (symlinks resolved) must be inside the desk folder or the experiment folder; any blocked part in the path is refused; a Glob or Grep in a folder that has a blocked folder anywhere under it is refused ("search a narrower folder"; a folder too large to walk is refused too); a Glob or Grep pattern that starts with `/` or `~`, holds `..`, or names a blocked part is refused; Bash only the two commands with no shell character; every other tool is refused. Departure: the brief said "no Bash"; the desk needs one command to forward (EV never reads a decision from model prose, section 9), so Bash is allowed for exactly that command shape, guard-enforced as in talk mode.

**The experiment folder.** EV did not record it. New PI command `ev pi folder --path <dir>`: an existing folder inside the project's repo, not the repo itself, with no blocked part; stored as the project row's `folder`. Fallback: a line `Folder: <path>` in the PI's `handoff.md` (`pi.md` asks for both). With neither, the desk reads only the records.

**Answer or forward.** The desk's final text is posted in the thread as "Front desk:\n<text>" (post kind `answer`, key the reply's ref). For the owner's message that steers (asks the PI to do, change, stop or start something, answers an ask, gives a decision, budget or direction; when unsure, forward: a prompt rule), the desk runs `ev desk forward --reply <ref>`: code checks the desk token (`EV_DESK_TOKEN`, not the PI's), that the ref is a desk message of this project's thread, that it is the owner's, and that it was not forwarded before; then it writes an owner chat row with the same text, ref, via and `sent_at` (the PI path: it reaches the PI's live process at once, section 19, and `ev pi answer --reply` can cite it) and marks the desk message `forwarded`. EV then posts "Sent to the PI." instead of the desk's text. Another person's message can never be forwarded (403 "only the owner can steer the research").

**Cap and failures.** Config `front_desk_per_thread_per_hour` (default 20, 1 to 1000): desk turns of a thread in the last hour. Over the cap, and when a desk turn fails: another person's message is feedback only (`skipped`), one log line; the owner's is forwarded to the PI by code and "Sent to the PI." is posted, one log line (choice: the owner's steering is never lost; a question sent to the PI costs a PI reply).

**Context care.** As for the PI (section 15), smaller: when the desk's last turn ended above `compact_at_tokens`, its next prompt carries a note; the desk may run `ev desk compact` (sets `desk_care: compact`); after that message EV sends `/compact Keep the thread's open questions.` to the desk session. No hand-off: the records are rewritten before each message.

**Not checked against the real thing.** No real desk session ran: the desk prompt, the forward judgment, a Sonnet desk resumed over many messages, and the hook's paths with the real CLI's tool inputs (`file_path`, `path`, `pattern`, `glob`) were not checked.

## 21. Collaborators, the front desk before the start, messages for another person, and the close (2026-12-03, EV 0.4.2)

Owner ruling (2026-12-03, verbatim choice): "Option 1": add a collaborator for each project. The owner says in the thread, in free words, that a person can steer this project ("<@U08PE0KQJKX> can steer this", "You work with Wilson now", "hand this to Wilson"). From then on EV answers that person and takes their steers and their decisions for THAT project only. The owner keeps the budget and the close. Then (2026-12-03, verbatim): "Collaborators can add more collaborators". This amends the ruling "Anyone can ask about research, but only owner can steer it" (still true for people who are not collaborators). Still in force: "Main agent handles all of it" (agents read free text; code holds only the limits).

Reason, from real use that day (thread 1796342662.405689, project p6): the owner tried to hand a project to a teammate. Only a mention got "your reply had only a mention"; the teammate's "what should I do?" before the start got silence; "You work with Wilson now" was read as a go and started the project; a stop was answered with "A loop step closed." and a "waits but has no open ask" ask; the desk said "EV has no findings" while the earlier project p1 had them; "close this project" got "I closed p6" but p6 stayed `run` and its state line said "waits for a decision".

**Who may do what (code limits).**

| Action | Owner | Collaborator of the project | Anyone else |
|---|---|---|---|
| Ask about the research (desk answers) | yes | yes | yes |
| Steer: messages reach the agent (talk agent, or PI through the desk's forward) | yes | yes, labelled with their name | no |
| Answer a `direction` ask or a follow-up question (`ev pi answer --reply`) | yes | yes | no |
| Start or drop the request (`ev pi begin`, intake drop) | yes | no | no |
| Budget: grants, `budget` asks, "Continue anyway?" after the budget is spent (`stopped` asks), any other ask kind | yes | no | no |
| Close or stop the project | yes | no (prompt rule, see below) | no |
| Add a collaborator | yes | yes | no |
| Remove a collaborator | yes | no | no |

**The list.** A project row may hold `collaborators`: a list of Slack user ids. A row without it (every row before 0.4.2) has none (`items.collaborators`), so the state loads unchanged. A closed project's list does not change.

**Grant and removal.** One writer, `items.change_collaborator(project, add|remove, user_id, ref)`, under the lock. It acts only as the effect of a thread message `ref` of this project that EV read (a desk message, or an owner or collaborator chat row of the project's gate thread): an add needs the owner's message or a current collaborator's; a removal the owner's; and the message's text must hold the mention `<@user_id>` (the user id is `U...`/`W...`). Two entry points call it, each the agent that receives the message in that state: `ev pi collaborator add|remove <user id> --reply <ref>` (the talk agent before the start, the PI when the desk is off) and `ev desk collaborator ...` (the front desk of a running project). Both are allowed by their guards (talk and desk command lists) and checked by their tokens. Choice: the code check is the message ref (the same mechanism as `ev pi begin --reply` and `ev desk forward`), not "the triggering turn is the owner's": a turn may carry several messages, a ref names one. If the owner names a person without a mention, the agent asks for one (prompt rule; code refuses an add without it). A change writes the row and one event (kind `collaborator`, from the agent, so the thread gets it once): "<name> can now steer project p6. The owner keeps the budget and the close." or "<name> can no longer steer project p6.". The name is the display name EV last saw for that user id (feedback, desk, chat rows), else "Slack user <id>": a `<@U...>` mention in a post would be escaped by the bot transport and show as text.

**How a collaborator's message flows.** In `handle_reply` (`_decide`): before the start, the owner's and a collaborator's reply go to the talk agent as chat (`from: collaborator`, with `author_id` and `author`); after the start, with the desk on, every reply goes to the desk, which may forward the owner's and a collaborator's (`items.desk_forward` checks the author is the owner or in the list at forward time); with the desk off, a collaborator's reply is chat like the owner's. Every non-owner reply is still a feedback row. The prompts show `from` ("owner" or "collaborator <name> (<id>)") and say which actions are the owner's. `ev pi answer` refuses a collaborator's reply for every ask kind but `direction` and `question`, and for a collaborator removed since; `ev pi begin` and the intake drop take only the owner's reply. `ev pi reply` may answer a collaborator's message. The desk's fallback (cap, failed turn) forwards a collaborator's message like the owner's.

**The close is the owner's (0.4.4, section 25).** A PI's status `done` only raises the runner close ask; the project closes on the owner's `close_project` or `stop` answer (end row `by: owner`) or the owner's word `close` or `stop` in the thread. A collaborator's reply cannot close it: `ev pi answer` refuses every closing key.

**The front desk before the start (item 3).** A project in `talk` has a front desk too (`_desk_on` holds for `talk`, `start`, `run`). Before the start the owner's and collaborators' replies still go to the talk agent; anyone else's reply goes to the desk (and is feedback), which answers read only and says the request waits for the owner's go. With the desk off or posting off, such a reply is feedback only, as before (no fixed line: posting needs the gate to post, and the desk is the answer there).

**The desk reads the thread (item 2).** `records.json` gains `thread` (the recent thread history from EV's local records, no Slack call: desk messages, the owner's and collaborators' chat, feedback rows of the project, and EV's own posts in the thread with ok, such as "Agent reply:" and "Front desk:", without the signature line; oldest first, at most 40 entries of at most 1500 characters each), `collaborators`, and `related_projects` (other projects with the same experiment folder, or named by id in the request text or question, such as "reopen P1": their title, state, folder and last 20 findings; at most 5). The snapshot also copies the PI's other notes (`*.md` in its hand-off folder, at most 20 files of 200 kB) to `records/notes/`. `desk.md` tells the desk to look at the thread, the related projects, the notes and the folder before it says something is not on record, and never to say "EV has no findings" when an earlier project or the thread has some.

**Messages for another person (item 4).** The agent decides; no mention filter in code. The talk agent and the PI may run `ev pi skip --reply <ref>`: the message is marked answered with no reply row, so no "Agent reply" is posted for it (when every message of a turn is skipped, the turn's text is not posted). The desk may run `ev desk skip --reply <ref>`: the message is `skipped` and nothing is posted. A grant ("<@X> can steer this") is for EV.

**Bugs fixed.**
- 5a, root cause: `_plan` returned at `if stopped_live or _budget_gate(...)` before it reached the `done` branch. The "waits but has no open ask" ask raised earlier stayed live, so the PI's status `done` was never read and p6 stayed `run`. Now `close(project, kind, ref)` is the one closer (event first, keyed; then the state; then every live ask of the project is withdrawn, by `runner`), and a fresh status `done` is read before the gates; since 0.4.4 it raises the runner close ask (section 25) and the owner's answer closes. A turn job (continue, remind, answer, chat, and a steered chat's finish) calls `ask_close_if_done` as soon as the turn ends, before the turn's reply is posted. The owner's stop and close answers and words use the same closer (`items.close_project`).
- 5b: a `step` event is written only when a finding was recorded after the project's last close event (`_step_has_findings`). An empty step post was noise.
- 5c: the runner's "waits but has no open ask" ask is not raised while a steering message of the project waits (`_message_pending`): owner or collaborator chat `queued`, or `delivered` within `PENDING_SECONDS` (900, an engine limit, so a message the PI took in and never answered does not hold it back for ever), or such a desk message `queued`.
- 5d: with 5a the state line after a close says "done": the close is written before the reply, and live asks end.
- 5e: `talk.md` starts only on a clear go of the owner; a mention, a question, or a message about another person is not a go; a message that names a collaborator is recorded as such.

**Choices not ruled by the owner.** (Each with the alternative.) The user id is stored, the name looked up when shown (alternative: store the name at grant). The line names the person by display name, not a mention (alternative: un-escape mentions in the bot transport). A collaborator may answer `direction` asks and follow-up questions (alternative: `direction` only). On close all live asks of the project are withdrawn, not only `stopped` ones (alternative: only `stopped`). Desk before the start only with the desk on (alternative: a fixed code line when the desk is off). A delivered message holds the waits ask for 15 minutes (alternative: until answered). The PI's start turn that writes `done` raises the close ask at the next tick, not in the job (to keep the start path's existing guarantee that the first turn leaves the project in `run`).

## 22. The Claude limit pause (2026-12-03, EV 0.4.2)

Owner ruling (2026-12-03, "Fix 1"): handle the Claude usage limit. Evidence: at 16:25 every turn failed with `result is_error: You've hit your individual spend limit · run /usage-credits to ask your admin for a higher limit · your 5-hour limit resets 8:50pm (America/Los_Angeles)`; EV made 16 failed turns (PI, desk, answer delivery, context care) and raised 3 confusing asks.

**Detection.** `driver.end_turn` (every kind of turn ends there: PI live turns, talk, desk, care, one-shots) hands the error of a failed turn to `pause.note`. Two classes, matched loosely: `limit` ("hit your" ... "limit") and `billing` (the older 403 "can't use your Claude subscription", no known reset). The reset time is read from "resets <h>[:mm][am|pm] (<IANA zone>)" (local zone when none or unknown), the next such time, plus 60 s.

**The pause.** `pause.json` in the state dir (`since`, `kind`, `error`, `until` or null, `next_probe`, `told`), so a restart keeps it. While it exists: both drivers refuse every turn but the probe (`paused: ...`, a refusal: no turn row, no ask; the live driver's steer writes nothing); the tick skips the decide, project and desk steps; ingest, replies, accept and the fan-out still run, so messages and page answers given during the pause are stored and delivered after. A turn that failed on the limit is not counted: `_Snapshot` drops such turns (no failure count, never a project's last turn, so no "writes no fresh status"); care drops them from its counts and does not stop on them; a desk turn on the limit leaves its message queued.

**Lines and resume.** Each project that talks or runs gets one event `paused` per pause ("The Claude limit is reached. EV continues at <time>.", or "... EV continues when it resets; it checks every 10 minutes."), posted in its thread; `ev status` prints it and `/api/state` carries it in `runner.pause` (the page shows a chip). At `until` the pause ends by itself; with no `until`, one probe one-shot ("Reply with the word ok.", purpose `probe`, the proxy set) runs every `pause.PROBE_SECONDS` (600, an engine limit), and an ok probe ends it. On the end, each project told and still active gets one `resumed` event ("EV continues."). No ask is raised at any point. A resumed turn that fails on the limit again starts a new pause.

## 23. Ledger, reason on override, advisory checkpoint review (2026-12-03, project p7)

From project p3's proposal (changes C2, C3, C1; owner ruling p3-close-1 `close_redesign`). The full design, its
review and the build brief are in the experiment folder `expts/e261203_rulings_review/docs/` (00, 01, 02).

- **Ledger (C2)** `ev/ledger.py`, `ev ledger`: a read-only view, no state file. One row per answered decision ask
  (not intake, not question, not withdrawn): agent pick, proxy pick, the pick the card showed, owner key, agree
  flags (null with no pick), the owner's reason in the owner's own words (for `by: agent`, the text of the chat row
  named by `reply_ref`; the agent's `--reason` is `agent_note`), and the checkpoint review with `shown` (points, no
  error, written before the answer time; for `by: agent` the answer time is the reply's `sent_at`).
  `server._answers` shares its join (`ledger.ended`).
- **Reason on override (C3):** the page's reason label names the pick the card shows when the owner picks another
  key. Optional for a planned ask, needed for an interrupt (unchanged rule).
- **Checkpoint review (C1, advisory):** `ev/checkpoint.py`, state file `checkpoints.jsonl` (writer:
  `checkpoint.run` only; one row per ask, also on failure; read by `items.checkpoints()`), event kind
  `checkpoint` (writer: `checkpoint.run`). Due: kind in `checkpoint_kinds`, not raised by the runner, no row,
  raised after the runner started. Session: `driver.checkpoint_opts`, Read/Glob/Grep on the experiment folder and
  the snapshot folder `checkpoint/<ask_id>/` (writer `checkpoint.run`; removed after the row), guard
  `ev pi guard --checkpoint <ask_id>` (`guard.checkpoint_refusal` on `guard.read_refusal`, which also refuses EV's
  state dir and the CLI config dir). Page chat never enters the snapshot. Output parsed in code (lens on a closed
  list, caps, links removed); no stance and no vote on the PI's choices. Posted once while the ask is live. Never
  holds, ends or changes an ask. The prompt is frozen; `prompt_sha` on each row; scoring (later) uses only rows of
  the frozen sha.
- **Readers:** `items.picks()` is the one reader of `picks.jsonl` (first row per ask); the server's latest-row read
  of picks is gone.

## 24. Text for people (2026-12-03, project p5)

Owner request: make EV's text easier to read on the page and in Slack. Evidence: two cold reads by fresh readers on real posts and a real decision card (`expts/e261203_text_readability/` in this repo's working copy: 02, 04). Owner approval: ask p5-approve-1, "all".

- **Slack posts lead with what the reader must do.** An ask: "**Decision needed:** <ask>", then each choice "- **key** (agent's pick): text $n", then "Reply here in your own words, or answer on the page (<url>). Ask <id>." A question: "**Question for you:** <ask>", "_Why:_ <why>", "Reply here. Question <id>." A close: "**<event text> What was found:**" then "- <finding> _(sure: x)_". The agent's reply: "**Agent:**". An answer the agent or the page recorded names the choice's text: "Recorded the owner's answer: <key> (<text>). Ask <id>."
- **A finding is not posted while the project runs** (its one line told a reader nothing); its text is posted at the close, as before.
- **One tail line.** A body that ends with the state line (`base.now_line`) gives it to the signature line: "_Now: running._ · Posted by EV <v>". `signed()` accepts that line and the bare signature; nothing else before " · ".
- **Markdown.** Agents and EV write CommonMark (bold, and tables since 0.4.4); the bot-token path sends it as a `markdown` block (section 25) and converts only the fallback `text` to Slack mrkdwn (`slack_api.mrkdwn`: `**x**` and `# x` to `*x*`, `*x*` to `_x_`, code left as is, `__x__` left as is). The connector path sends text as it is. The page renders bold, code, heading lines and list lines with the DOM (`md()` in queue.html), never markup from a string.
- **The page.** The pick and its reason come before the choices; "So far" comes before the research question, which is one small line. The record hint is "Enter records"; the footer says "What it starts can be reversed later: yes|no". The two sure chips say "Answer sure" and "Pick sure".
- **The prompts.** `pi.md` has a "Write for people" section (answer first, each thing once, plain words with a gloss for own codes, a number with its unit and what it compares to, bold and short lists allowed); `answer_so_far` at most three sentences; a finding about 40 words; a non-dollar cost in a choice's `note`; no question and ask on one matter. `talk.md` and `desk.md` got one line each.

## 25. Owner control (0.4.4)

Owner asks (2026-12-08): EV must not be able to close a research project; a closed project can be restarted; results can be printed as tables in Slack; EV clears the unknowns with the owner early, with a subagent that scopes them, so the research runs broadly autonomous once it starts; EV can download and upload files in its research threads. Full design: `expts/e261208_owner_control/docs/00_design.md` in the owner's EV working copy. Threat model: EV guards against an agent that is mistaken (misreads a reply, decides the work is finished), not one that is hostile; a PI runs as the owner's user and can read the page token. That limit is accepted.

**Close.** A project reaches `done` or `stopped` only by (a) an ask end row `by: owner` with a closing key (`close_project` on the runner close ask, `stop` on any runner ask), or (b) an owner word. The one exception: a project whose repo did not resolve at accept is written `stopped` with `error`; it never ran. The PI's status `done` raises at most one live runner ask of kind `close` (choices `close_project`, `continue`; level planned; its post ends "Reply `close` to close it, or say what to do next." on a channel with `owner_words`, else "Answer on the page: <page address>") and changes no state; while it is live the project gets no `continue` or `remind` turn, and owner chat still reaches the PI. When the PI then writes a fresh status other than `done` (the owner's words sent it on), `_plan` withdraws the ask (`by: runner`, reason "The agent went on with the work.") and plans as usual; a later `done` raises a new one. The checkpoint reviews it like a PI close ask. The PI's own round-close asks never close the project. `ev pi answer` refuses `close_project`, and `stop` on a runner ask, and says the owner answers on the page or types `close` or `stop` alone on the first line of a thread message where EV reads the owner's words. An ask not raised by the runner may not use the choice keys `stop` and `close_project` (`asks.refusals` names `choices[n].key` and says they are EV's own). The closing key of a runner ask is never delivered to the agent as an answer; the one constant `items.CLOSE_KEY` is imported by the runner, the CLI and the checkpoint. The close writes (`items.close_project`: event, state, live asks withdrawn) live in `items`, because `channels/base.py` cannot import the runner; close refs are unique per close (`close:<ask id>`, `word:<reply ref>`).

**Owner words.** A thread reply whose author is the gate owner, on a channel with `owner_words` (only `SlackViaApi`: it reads with the bot token and drops bot messages, so the author is proven), whose first line, stripped and lower-cased, minus one trailing `.` or `!`, then minus one pair of surrounding backticks, asterisks or underscores (EV's own post shows the word as `` `close` ``), is exactly `close`, `stop` or `restart`, acts in code with no agent turn (`_owner_word` in `_decide`). The word is read before the files (`handle_reply`): a `close` or `stop` message downloads no file (each is named, "a close or stop message saves no file"). `close` or `stop` closes a project in `start` or `run` (done or stopped); the lines after the word are kept as the reason, an owner chat row with the reply's ref, born `answered` (the page shows it; no agent gets it). `restart` restarts a `done` or `stopped` project, and the lines after the word are its chat text; the message's files are downloaded first, so their `File:` lines reach the PI in that text. A refused `restart` (409) is logged and its reason posted once in the thread, "Not restarted: <reason>" (post key `restart_refused:<reply ref>`), after the lock. In any other state, from anyone else, or on the connector channel (EV's own posts there carry the owner's user id), the reply is routed as before. Free words never close.

**Restart.** `items.restart(id, text, via, ref)` succeeds only from `done` or `stopped` and only when a repo resolves (else 409 with the reason). It keeps `id`, `session_id`, `token`, `thread`, grants, findings and chat; under one lock it writes state `start`, the resolved `repo`, `error=""`, `restarted_at`; withdraws the project's live asks (`by: runner`); writes one `restarted` event (ref `restart:<id>:<restarted_at>:<n>`, n the count of the project's restarts, so two restarts in one second are two events; posted to every surface); and queues the text as owner chat (default "The owner restarted the project."). Nothing dated before `restarted_at` acts on the project: `_plan` skips older end rows in the close scan and in the answer loop, and a `status.json` older than `restarted_at` is not fresh; a turn that started before `restarted_at` (or in its second) raises no close ask from its status right after it ends (`ask_close_if_done`; the tick checks again). Only the owner restarts: `ev restart <project> [--text ...]` or the word `restart`. `ev restart` and `ev ask withdraw` refuse when `EV_TOKEN` or `EV_DESK_TOKEN` is set. A done project's thread is read like a stopped one, with no time limit. Budget is not touched: a spent budget meets the existing budget gate.

**Tables.** Agents write GitHub Markdown tables; EV has no table parser. Spike S0 (2026-12-08, one post with the bot token) showed that a `markdown` block renders tables (two in one message, column alignment kept), bold, italics and links, and that a plain line straight after a table row becomes a row. So `SlackViaApi._post` sends `blocks=[{"type": "markdown", "text": escape(text)}]` (the three escapes, no mrkdwn conversion, so agent text cannot ping or link through `<…>`) and the fallback `text` (`escape(mrkdwn(text))`); when Slack refuses the block (`invalid_blocks*`, `msg_blocks_too_long`) it sends once more with the text alone, in the same call. Every cut of a post body is at a line end (`base.cut_lines`), at all three cut sites. When the body's last line starts with `|`, a blank line precedes the state line and the signature. A finding whose text holds a table keeps its line breaks and may be 1,500 characters (others 600); `close_post` prints its claim in the list and its table after a blank line under the list. The connector path sends the text as written.

**Scope.** The talk's first reply is made after one read-only scout subagent (brief `ev/prompts/scope.md`, appended to the talk and PI system prompts), run in the foreground (a talk turn is not a live session); the talk option set and the talk guard allow the `Agent` tool; the guard refuses it with `run_in_background: true` or any `isolation`, naming the field. The scout returns a table: unknown, why it changes the plan, what the repo says, default, answered by. The first reply ends with the scope list (owner questions, numbered, each with the PI's default; then the PI's own assumptions); a go with no answers accepts the defaults. With no talk (page or MCP accept), the first-turn prompt (`runner.SCOPE_ORDER`) orders the same pass as one background subagent (status `background`, end the turn), then, when it returns, one `ev pi question --scope` (one live per project, outside the cap of 2, at most 2,500 characters), then status `waiting`. After the scope answers the PI decides open points itself, records each with `ev pi note`, and asks only for a budget, a close, an irreversible or outside act, or a fact the pass could not have known. No code gate checks that the PI obeyed.

**Files.** A file attached to a thread message of the owner or a collaborator of an existing project (in any state, also `talk`) is saved, before the lock, to `$EV_HOME/handoff/<project>/files/<Slack file id>_<safe name>` (mode 0600; the id must be letters and digits; the name is the basename with unsafe characters replaced, at most 80 characters). At most 20 MB a file (by Slack's size, then by the bytes read) and 10 files a message; a bigger, failed or refused file is named in the chat text with the reason. The chat message ends with one line per file, `File: <path> (<name>, <size>)`; a message with files and no text is still chat. Other people's files are not downloaded; their names are kept. `ev pi upload --file <path> [--text "<one line>"]` sends a file in the project's thread: the path (symlinks followed) must be inside the project's repo or its hand-off folder, in no `blocked_parts` folder, a regular file of at most 20 MB; else refused, naming `--file`. Each upload writes a `file` row to `posts.jsonl` before and after the send (name, size, sha256, ok) and an event of kind `file` (not posted: the file is in the thread). Slack: download is a GET of `url_private_download` with the bot token (scope `files:read`); upload is `files.getUploadURLExternal`, a POST of the bytes, `files.completeUploadExternal` with `channel_id` and `thread_ts` (scope `files:write`). The token is sent only to an https URL on `slack.com` or a subdomain (`slack_api._slack_url`, the one check), also on a redirect: the HTTP layer follows a redirect only to such a URL. `Reply.files` carries Slack's `mimetype` and `filetype`; an HTML answer for a file that is not HTML (Slack's login page) is refused as `missing_scope`, an HTML file is saved. A missing scope is posted once per thread and logged. The connector channel reads and sends no files. Caps are constants, not config.

**Rulings (2026-12-08, do not re-open).** R1 the agent asks; only the owner's answer closes; code refuses a close from the agent. R2 restart: the owner types `restart` in the thread, or runs `ev restart <project>`; same id, thread, findings, session. R3 any Markdown table an agent writes becomes a Slack table; the "no tables" prompt line goes. R4 merge `p7-rulings-main` and `p5-readable-text` into `main` first; build on `main`. R5 unknowns are cleared with the owner early, scoped by a subagent. R6 a close from the thread is the exact word, handled by code; no agent reads it; free words do not close. R7 the scope pass runs before the go and the budget, in the talk. R8 the build may make one test post in a throwaway thread (spike S0). R9 EV can download and upload files in its research threads; the caps, the folder and "owner and collaborators only" are the lead's defaults, not owner-approved.

**Known limits.** Owner words act only on bot-token gates; on a connector gate the page and `ev restart` stay. It is not shown whether the talk guard hook also runs for the scout subagent's tool calls; the scout is limited by its tool list either way. Later: a restart button and tables on the page; EV's own table blocks if the `markdown` block ever stops rendering tables.

## 26. Quieter Slack (owner rulings 2026-12-09, EV 0.4.5)

Feedback: EV is too chatty in Slack. A root-cause run over `posts.jsonl` (296 posts, 2026-12-03 to 2026-12-08: 3.6 EV posts per human message; 53% of posts are code-built notices) gave a list of levers. The owner approved these five. They change sections 11, 12, 20 and 21 where those say otherwise.

**1. The forward line is short (section 20).** `desk.SENT` is "Passed to the agent." and is sent with no state line. Owner: "should just be shorter not dropped". It stays because a PI turn that fails after a forward would else leave no post.

**2. One pass tells a thread once.** `runner._fan_out` collects the posts of one pass per item and sends them as one message (`Channel.post_many`): the bodies in event order, joined by a blank line, one state line. `runner._batches` starts a next message only when the bodies do not fit in `MAX_POST`. Each event keeps its own rows in `posts.jsonl` (its kind, its key, its own body; the `ok` rows hold the one message's `ref`), so "once per key", `_own`, `_asked_lately` and the desk's thread record work as before. A pass holds at most one "talked on the page" line per thread.

**3. No notice beside the agent's reply that says the same.** `runner._agent_says`: an event from the agent gets no post when the agent's reply in that thread tells it: a `collaborator` change (the PI or the desk made it for a thread message it answers), and an `accepted` or `answered` whose end is `by: agent` with `via` this gate (the agent read a reply of this thread). The event is still written, so the page and `ev_status` show its line. Kept: a start or an answer on the page or by the CLI, every drop, `done` and `stopped` (ruling 2 puts them in the message of their pass). This replaces review call 6 of 2026-12-03 ("the thread gets that one code-built line").

**4. A close post gives each finding's first sentence (section 12).** `runner.first_sentence`: the finding on one line, cut at the first sentence end at or after 40 characters; a finding with one sentence is whole. A table of a finding is still posted under the list. The whole text is on the page. The PI contract tells the agent to put the claim and its number in the first sentence. On the 62 findings recorded up to 2026-12-08 this takes 30% of the finding text (19,651 to 13,693 characters): most findings are one long sentence.

**Not changed.** The finding one-liners were removed in section 24. Owner-only posts stay in the shared thread. No post is cut by length, and no prompt has a length rule: a paid replay (2026-12-09, $7.65) showed that "at most 600 characters" in `pi.md` cuts a reply by 61% and "four sentences and 400 characters" in `desk.md` cuts a desk answer by 64%, but 3 of 4 and 2 of 6 of the shorter replies lost content a reader needed.

**Known limits.** Ruling 3 trusts the agent's reply to say what it recorded (15 of 15 answers, 5 of 5 collaborator changes and 8 of 10 starts in the log); if the agent runs `ev pi skip` for that message, the thread is not told. In a merged message an ask can stand under a long step post.

## 27. Bars and a named wait in Slack (project p16, EV 0.4.6)

Evidence: `expts/e261216_slack_visuals/01_results.md` (18 cold readers, 4 real posts; weak: 1 post per kind). The owner approved both.

**1. A bar block for a comparison.** `pi.md`, `desk.md` and `talk.md`: when a result compares three or more settings or systems on one number, the text also gets a short bar block in a code block, baseline row first, the value at the end of each row, which way is better in its title line. On the post that compares several settings on one rate, 3 of 6 readers got the main point with text only and 6 of 6 with bars; 0 misreads. A chart (PNG) did no better in that round and needs an upload path: not built.

**2. A close post that waits names the wait.** `runner._named_wait`: when a message of `_fan_out` holds a close post (step, done, stopped) and the state is "waits for a decision" or "waits for a reply", the state line names the newest live ask of the project of that kind, its first sentence from the ask row: "Now: waits for a decision: <ask> (answer on the page or in this thread)." With no such ask, or when the ask's own post is in the same message, the state line is as before. 17 of 18 readers could not tell what to decide from "Now: waits for a decision." alone.
The named ask is cut at 160 characters (`NAMED_WAIT`, at a word, with "…") and loses its `_` and `*`, which would end the italic state line early.

**Batch 2 (owner approved; `expts/e261216_slack_visuals/05_candidates.md`).** Prompts and fixed text, each from a problem seen in the posts:

- **How sure, in words first.** `pi.md`, `desk.md`, `talk.md`: say how sure in words first, then the interval with its n and what varied; never a bare interval or ±. 18 of 18 cold readers named the CI string of the p13 step post as what slowed them most. The sentence just above a bar block names what the bars show (the winner or the gap).
- **A close gives the answer so far.** `items.so_far`: the close ask's sentence and the done event add " Answer so far: <the first sentence of the latest finding>" and " Last file sent: <name>." (the last `file` event), when the project has them; the answer is cut at a word so the event stays within 200 characters. The sentence is the one a close post lists (`titles.first_sentence`, at least 40 characters, the text before a table). The close ask's `answer_so_far` and `sure` are that finding's too (`items.latest_claim`), so the card agrees with its sentence. With neither, the text is as before. The stopped event is unchanged.
- **A sent file says what it is.** `Channel.upload`: with no `--text`, the file goes with its first Markdown heading, else its first line that is not empty (`base.file_line`, at most 100 characters, UTF-8 text only); the `file` row of posts.jsonl carries that line. 17 of 17 file posts were a bare name.
- **A checkpoint post is cut at a sentence end.** `checkpoint._fit` cuts at the last sentence end or line end within MAX_POST (2,900, kept), at a word only when there is neither, and ends a cut post with the line "(Cut to fit. The whole review is on the page: <address>)", inside MAX_POST; `checkpoint.md` asks for about 1,500 characters in all. 10 of 10 review posts were about 2,950 characters, cut mid-word.
- **The state line follows the post; short posts name their object.** A talk-mode project whose intake was dropped is "stopped", not "waits for acceptance" (`items.now_state`). A drop names the request (`Dropped on the page: "<its question, first sentence>"`). The forward line names the message: `Passed to the agent: "<its first 80 characters>"` (`desk.sent`). An answered event cuts the choice text, then its head, never the ask id (`items._answered`).

**Batch 3 (owner asks 2026-12-17; `expts/e261216_slack_visuals/build/06_design_selfupdate.md`).**

- **No budget cap.** Owner: any budget on the owner's sign-off. `budget_max_usd` joins `config.RETIRED`: an old config.json that sets it still loads and the value is dropped. `items.grant_problem` keeps one rule, a finite number above 0. Who grants is unchanged: only the owner's reply (`ev pi begin`, `ev pi answer --budget` on a budget ask, which a collaborator's reply cannot answer) or the owner on the page; spend still stops at the budget. The talk data block no longer carries a cap.
- **A done post with findings keeps a short header.** `runner.close_post`: with findings listed, the header is "The project is done. What was found:"; the done event's "Answer so far" is dropped (the list gives it) and its "Last file sent: <name>." comes after the list (`runner._close_parts`).
- **A self-update behind one approve ask.** Owner: EV may merge its own PR, reinstall and restart itself; PI decision: each self-update waits for one owner answer. The PI's guard and deny list are unchanged (`gh pr merge*` stays denied to the PI); EV does the act in code.
  - The ask (`asks._self_update_refusals`, `asks.prepare`): kind `approve` with `self_update: {pr, head (40 hex), version}`; refused unless `reversible: "no"`, `link` is `https://github.com/<owner>/<repo>/pull/<pr>`, a choice has the key `update`, the project's repo is EV (`.claude-plugin/plugin.json` name `ev`), and the link's `<owner>/<repo>` is the GitHub repo of that repo's `origin` remote (read from its git config; an origin that cannot be told refuses).
  - `ev pi update --ask <id>` (`cli.cmd_pi_update`), under the lock, refuses unless the ask is this project's and carries `self_update`, its first decision is the answer `update` by the owner (`by: owner`, the page; or `by: agent` from `ev pi answer` whose `reply_ref` is a chat reply `from: owner` on the decision's surface, written after the ask; a collaborator's reply never counts), less than 24 hours old (`selfupdate.approval`; for `by: agent` the age counts from the time the owner wrote the reply, not from the decision row), never used (the `self_update` event with ref `self_update:<id>`, written under the same lock), and the version's cache folder does not exist. Then it starts `ev selfupdate --ask <id>` detached in its own session with no agent token, and says "End your turn." `ev selfupdate` refuses an EV agent and runs only after that event, once (its `start` event).
  - `ev/selfupdate.py`, each step an event (kind `self_update`) in the thread: (1) `gh pr view <n> --repo <owner/repo> --json headRefOid,baseRefName,state`: the head is the approved sha, open into main; (2) `gh pr merge <n> --repo <owner/repo> --merge --match-head-commit <sha>` (a merge commit; no `--admin`: a protected branch is a reported failure); (3) `claude plugin marketplace update ev-market`, `claude plugin update ev@ev-market`; (4) the folder the install record now names is a new one, it holds the version and `<new>/bin/ev doctor` has no FAIL line that `<old>/bin/ev doctor` does not also have (a failure of both does not stop it); (5) wait up to 15 minutes for the live turns, `<old>/bin/ev stop`, `<new>/bin/ev start`; (6) within 120 s: the run and serve pids are EV's, a heartbeat after the start whose `version` (the runner writes `ev.version()` in heartbeat.json) is the target, the page answers 200; else `<new>/bin/ev stop`, `<old>/bin/ev start`, the same test of the old version, and "Rolled back from <version>"; when the old version does not pass it, the events say why the new version did not run, that the rollback failed, and that the owner runs `<old>/bin/ev stop`, then `start` by hand (the plain `ev` may be the new version). The old folder is the installed `ev@ev-market` before step 3. A stop before step 5 leaves the old EV running. Every outside act goes through `selfupdate.Tools`; tests pass a fake.
  - Not rolled back: the merge on main (a revert needs its own ask) and the CLI's install record, which may point at the new version; the event says so and the owner reinstalls by hand (PI ruling 2).
