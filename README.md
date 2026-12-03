# EV

EV runs research projects with headless Claude Code agents and shows the owner only the decisions that need a person. It is a Claude Code plugin with one command-line program, `ev`.

A request for research (an **item**) arrives by hand, from a gate such as a Slack channel, or from a Claude Code session through EV's MCP server. It becomes an **intake ask** on one local page. No work starts until the owner accepts it: on the page, or in the item's thread in free words, read by the item's own agent. An accepted item is a **project**: one repo, one budget, one agent (a **PI**, a headless Claude Code session). The **runner** is plain code: it starts the agent, delivers answers and chat at the agent's next turn boundary, suggests a compact when the agent's context is large and runs it in the same session when the agent asks, and raises an ask when something needs a decision. All state is append-only files in the state dir (`$EV_HOME`, default `.ev` in the home folder). No state is in any repo.

Version 0.4.0. Python 3.11 or newer, standard library only. It drives the installed `claude` CLI with the owner's login; it uses no API key and no Agent SDK.

## Install

The repo is private: the machine needs git access to it (an SSH key, or `gh auth login` then `gh auth setup-git`).

```
/plugin marketplace add <owner>/EV        (example: /plugin marketplace add jjshoots/EV)
/plugin install ev@ev-market
```

To try it from a clone without installing: `claude --plugin-dir .`

## Set up and run

| In Claude Code | Program | What it does |
|---|---|---|
| `/ev:init` | `ev init --repo PATH [--slack-channel ID --slack-mention TEXT --slack-owner-id ID] [--slack-post] [--decision-skill PATH] [--stash-skill NAME] [--regain-skill NAME] [--budget USD] [--model NAME]` | Names the repos EV may work in and the gates. `ev init --show` prints the config. Then run `ev doctor` |
| `/ev:start` | `ev start` | Starts the runner and the page server, detached. Prints the page address |
| `/ev:status` | `ev status` | Runner, server, asks, projects, live turns, spend, how often Slack is read |
| `/ev:item <text>` | `ev item add --text "..."` | Adds an item. It becomes an intake ask on the page |
| `/ev:stop` | `ev stop` | Stops both and ends any live turn |

**Config fields added after 0.3.0** (in `config.json`; a config without them gets the defaults):

| Field | Default | What it does |
|---|---|---|
| `slack_replies_seconds` | 300 | A Slack gate's thread replies are read at most this often (owner ruling 2026-12-03: "We can set that threads are checked every 5 mins"). Each read is one connector call that costs about 200k tokens of the owner's quota. 0 reads every tick |
| `slack_replies_waiting_seconds` | 60 | For 15 minutes after EV posts an ask or a question that is still live in a thread, or the agent's reply there, replies are read this often, so the owner's answer is seen soon |
| `slack_ingest_seconds` | 0 | New messages of a Slack gate are read at most this often. 0 reads every tick (as before) |
| `budget_max_usd` | 20 | The hard cap of the grants the agent may record for one project (`ev pi begin`, a budget answer), alone or summed. Refused above it, with a message the agent relays. The page is not capped |
| `pi_plugins` | [] | Plugins whose skills the agents get (`--plugin-dir`): an installed id `name@marketplace` (resolved at each turn from the CLI's `installed_plugins.json`, so an update is followed) or an absolute folder. `ev init --pi-plugin ID_OR_PATH`; `ev doctor` checks each. Trusted plugins only: a plugin's hooks load too |
| `stash_skill`, `regain_skill` | "" | A skill name (for example `pre-compact-stashaway`, `get-up-to-speed`). Found in the repo's `.claude/skills/<name>/` first, else in a `pi_plugins` plugin (then named `<plugin>:<name>`). EV's compact suggestion names the stash skill; the regain prompt names the regain skill |

`channel_answerers` is removed (section 14 of the design): an old config.json that has it still loads, and the field is dropped.

The last read time of each gate is in `cursors.json` (`read:ingest:<gate>`, `read:replies:<gate>`), so a restart does not read at once. Everything else in a tick (accept, decide, agent turns, posts) still runs every tick. So a reply in a thread (an answer, or chat to the agent) now reaches EV up to `slack_replies_seconds` after it was written (`slack_replies_waiting_seconds` right after an ask), and reaches the agent at the end of the agent's current turn after that.

`bin/ev` is the program. Other commands: `ev doctor`, `ev ask add|withdraw|check`, `ev spend add|check`, `ev finding add`, `ev run`, `ev serve`, `ev mcp`. The `ev pi ...` commands (`ask`, `question`, `answer`, `finding`, `note`, `spend`, `compact`, `title`, and in talk mode only `begin` and `answer`) are for the agents only.

## The two control panels

**The page** (`http://127.0.0.1:8765/` by default; local only). One queue of asks, most costly first. For the selected ask: the decision, the choices with their cost, the pick ("Proxy pick" or "Agent pick"), and the source lines it rests on. An intake card shows the request as a quote, with a budget field and a repo field. A question card shows a follow-up question, why it is asked, and a reply box (`Enter` in the box records). The chat of a project also shows, as small lines, what happened on the other surfaces. Keys: `j` `k` move, `1`-`9` choose, `Enter` record, `c` chat with the project's agent, `a` answers, `f` findings, `s` spend and agents, `Esc` close. A chip says "runner off" when the runner's heartbeat is old. Every place that names a project shows its title first and its id (`p1`) as a small chip after it, so ids in logs and Slack posts still match; a request not yet accepted shows its item id. The title is the project row's `title`, else one built in code from the request (`ev/titles.py`: no gate mention, no link, the first sentence of three words or more, at most 60 characters). The findings view filters by project and by how sure (tick boxes; none ticked means all; AND across the two, OR inside one) and sorts newest first, oldest first, most sure first, or by project; it says "N of M findings". The answers view has the same project filter. The choices are kept in the browser (localStorage), so a refresh or a reload keeps them.

**A gate** (first: one Slack channel, through the owner's Slack connector). A message that mentions EV becomes an item. The item's **main agent** handles the thread (owner ruling 2026-12-03: "Main agent handles all of it."). When the owner wrote the request, its agent starts at once in **talk mode**: it can read the configured repos and talk in the thread, and nothing else (no edit, no command but `ev pi begin|answer`, no spend; the tool set and a guard hook enforce it in code). Its first reply says what it understood, the repo it proposes, the budget it read from the request ("Budget $1 for now" is $1) and what it needs. The owner answers in free words ("start it", "yes, py2, one dollar", "no, first read X"). Each of the owner's thread replies goes to the agent, with its reply ref; the agent decides what it means. On a go it runs `ev pi begin --repo <name> --budget <usd> --title "<title>" --reply <ref>`; code checks the repo is configured, the budget is within `budget_max_usd`, and the ref is a real owner reply in that thread; the decision row says `by: agent` with the ref. EV then posts one line built in code: "Started in <repo> with a $<n> budget. Project p1: <title>." Later asks work the same way: the owner's reply goes to the agent, which records the answer with `ev pi answer --ask <id> --key <key> --reply <ref>` (the ref must be newer than the ask). No reply answers anything by itself; there is no keyword such as `accept`. The page keeps its buttons; the first answer wins. A request from another person gets one line, "EV got this request. Only the owner can start it: in this thread, or on the page.", and no agent until the owner replies in the thread or accepts on the page. Other people's replies are kept as feedback and never reach an agent. A reply reaches EV within `slack_replies_seconds` (60 s right after EV or the agent posted), and the agent at its next turn boundary: at the next tick in talk mode or while it waits on an ask, else when its current turn ends. Posting is off unless the gate has `post: true`; then the thread gets the first-seen line, the agent's replies, every question EV raises, and one post for each update of its item that happened somewhere else. After a drop EV posts nothing more there (a drop on the page is told once: "Dropped on the page."). The content of chat on the page is never posted. A post ends with a state line ("Now: running.") and "Posted by EV <version>". EV posts through the owner's connector, so Slack shows each post as the owner's message and gives it back to EV as a reply; EV never takes its own post as a reply: a reply whose message id is that of an EV post in the thread (the send result gives it; `posts.jsonl` keeps it as `ref`), or whose last line is "Posted by EV <any version>" (from anyone), is marked handled and does nothing else. A message in the channel with that last line never becomes an item. The connector's "*Sent using* ..." line at the end of a message is not part of its text.

**The records helper.** When another person (not the owner) writes in the thread of an accepted project, and the reply answers nothing, it is kept as feedback as before, and EV also answers it in the thread from its own records: one model call with no tools at all (no file, no repo, no MCP), whose input is built in code from the project's question, state line, events, findings (claim and how sure) and open asks; the person's text is in a fenced data block. The post starts "From EV's records:". It runs only when the gate posts, at most 3 times per thread per hour (`runner.RECORDS_PER_THREAD`, an engine limit on the owner's quota); over the cap the reply is feedback only. The person's text never reaches the project's agent. The owner's own replies go to the agent as chat, as before.

## From a Claude session

The plugin declares one MCP server (`.mcp.json`: `bin/ev mcp`, over stdio). Any Claude Code session with the plugin gets five tools, so it can hand research to EV instead of doing it in its own turn:

| Tool | What it does |
|---|---|
| `ev_request {question, repo, why?, budget_usd?}` | Adds an item with the gate `claude`. It becomes an intake ask like any other. Returns the item id, the ask id and "Waits for the owner to accept." |
| `ev_status {item_id \| project, since?}` | Waits for acceptance, running, waits for a decision (with the ask), waits for a reply, done or dropped; spend so far and budget; `questions` (the follow-up questions that wait); `updates` (what happened on the page or in the thread since the cursor `since`) and the next `cursor` |
| `ev_reply {ask_id, text}` | Answers one follow-up question. It can only answer a follow-up question on a request that the Claude side made with `ev_request` |
| `ev_findings {project \| item_id, limit?}` | Findings: text, how sure, source |
| `ev_asks {}` | The live asks: id, project, the ask, the choices with their cost |

`ev_request` writes an item and its intake ask. `ev_reply` writes the reply to one follow-up question, and only when the request of that question came in through this gate: it cannot answer a decision (an ask with choices), an intake ask, or a question of a request from the page or a channel. The other three only read. No tool accepts an item, answers a decision, withdraws an ask, writes spend or chats to a PI: an agent cannot approve its own request. `repo` must be inside a repo named at init. The question (at most 2,000 characters) and the why (at most 4,000) are data: the page shows them as a quote, and a PI gets them only in a quoted block. The same question for the same repo returns the request that already waits. The server keeps no state and works when the runner is off (the item waits). The gate is pull only: EV sends nothing to a session; the session calls `ev_status` later and reads the questions and the updates there. A PI gets no MCP server, so it never sees these tools. The server uses the session's `EV_HOME`; its log is `run/mcp.log` in the state dir.

## Follow-up questions and updates

A request has an origin surface: the page (a manual item), a channel thread, or a Claude session.

**Follow-up questions.** EV can ask the requester one free-text question where the request came from. It is an ask of kind `question`: no choices, no pick, and its answer is a text (at most 4,000 characters). A project's agent raises one with `ev pi question --ask "..." --why "..."`, when a missing fact would change the plan and is not in the repo. (Before the start, the agent simply asks in the thread in talk mode; the runner raises no question at intake any more.) A project has at most 2 live questions; an item that is not accepted has at most 1. The question shows on the page, in the item's thread (when the gate posts; also before acceptance) and in `ev_status`. The owner answers on the page, or in the thread through the agent (`ev pi answer`, citing the owner's reply); a Claude session answers with `ev_reply`, only for its own request. The first answer wins. The reply reaches the agent at its next turn boundary as a quoted data block with who answered and where. The reply to a question asked before acceptance refreshes the proposed research question once and is quoted in the agent's first prompt; a question still open when the item is accepted or dropped is withdrawn. The floor always routes a question to a person: the proxy never answers one and makes no pick for it.

**Updates.** Every action writes one row to `events.jsonl`: accepted, dropped, question, answered, ask, finding, step, chat, stopped, done. Its text is one short sentence built in code, never model prose, with the surface it came from. The runner tells the other surfaces of the item, once each: a thread gets a post (same post key as before, so nothing is sent twice); the page shows the events of other surfaces in the project's chat; a Claude session reads them in `ev_status`. Chat on the page is told to a thread only as "The owner and the agent talked on the page.", at most once in 10 minutes per item. A finding is told only as "A finding was recorded (sure: strong)." while the project runs. The text of findings is posted only when a milestone or the project closes (owner ruling 2026-12-03): the post of a closed loop step (`step_boundary: true` in `status.json`), of "done" and of "stopped" lists the findings recorded since the previous close, each whole as "- <claim> (sure: <how sure>)", never its source; those that do not fit are counted in a last line "N more on the page: <address>". The records helper may still quote findings when someone asks it a direct question.

## The safety model, in plain words

- **The floor.** Code decides who may answer an ask, before any model. The list of kinds the proxy may answer is empty, so every ask goes to the owner; a follow-up question always goes to a person, whatever the list says. The proxy (the owner's decision skill, one short model call) only fills in a suggested pick.
- **Repos.** An agent runs only with its working directory in a repo named at init. An ask's source lines must be inside that repo. Folders named `data`, `data_raw`, `data_processed`, `demo_data` are never read for an ask.
- **What an agent may do.** Work in its repo; call `ev pi ask|question|finding|note|spend`; push a branch that is not the default branch and open a pull request. It may not push to the default branch, force push, merge, release, run a workflow, write through `gh api`, or deploy: a guard (`ev pi guard`, a hook on every shell command) refuses these, and they need an ask. An agent gets no connector (MCP) at all. It cannot answer an ask or a question: no command does that. The guard reads shell commands and fails closed on what it cannot read; it does not read a command that runs inside an interpreter, a build tool or a script file (research work must run code), so it stops mistakes and plain attempts, not a determined agent.
- **Spend is declared, not metered.** Cost means dollars of paid external API calls. An agent that runs code which calls a paid API must add a spend row. EV cannot see such a call. The budget check is only as good as those rows.
- **One OS user.** Everything runs as the owner's user. The project token and the page token stop mistakes, not a hostile process: an agent that ignores its instructions can read and write what the owner can, including the state dir. OS separation is planned.
- **Consequences of the rulings.** An agent can publish a branch and a pull request without an ask. "Anyone can ask about research, but only owner can steer it": only replies whose author id is the gate owner's reach an agent; another person's reply is feedback (and, on an accepted project, goes to the records helper). The agent reads the owner's free words, so a start or an answer in the thread is the agent's reading of the owner's reply: the decision row says so (`by: agent`, the reply ref) and the start is posted in the thread, where the owner sees what was understood. What no reading can change is in code: the reply must be the owner's and real (and newer than the ask it answers), the repo must be configured, a grant is capped by `budget_max_usd` per project, the deny lists stay. Talk mode spends the owner's quota on every owner request and reply.
- **The records helper is the one exception to "other people's text reaches no model".** It has no tools, it reads only EV's records (given in its prompt), and its answer goes only to the thread. Anyone in the channel can make it spend the owner's quota, up to the cap per thread per hour.
- **A reply to a question is data.** Anyone who may answer in the channel, and a Claude session for its own request, can put text in front of an agent this way. It reaches the agent only inside a quoted block marked as data, like the request itself.
- **Channel text is data.** Text from a channel reaches a model only inside a quoted block, facts (who wrote what) are parsed in code from the connector's result and never taken from model prose, and a channel message starts nothing until the owner accepts the intake ask.
- **Other limits.** The CLI's stream format is not a stable contract (`ev doctor` checks the version EV was tested with). A chat message or an answer waits for the agent's next turn boundary. An agent that writes no `status.json` stalls; the runner raises a `stopped` ask after one reminder. The proxy's pick is shown on the card and can pull the owner's answer toward it. With setting sources limited to the project, an agent still sees the owner's installed plugins and skills.

## State

Built (0.1): the ask and decision files with their refusals; spend; items, projects, findings, chat, feedback; the driver for the `claude` CLI; the runner (one tick, one runner lock, recovery after a kill); context care; the floor and the proxy pick; the Slack channel (ingest and replies parsed in code; posting built and off); the page; the `ev` program; the plugin files; the MCP server (`ev mcp`) and the gate `claude`. Built (0.2): follow-up questions (the ask kind `question`, `ev pi question`, `ev_reply`) and updates across surfaces (`events.jsonl`, the fan-out, the state line). Built after 0.2.0 (not released): the intake ask and pre-acceptance questions asked in the item's thread; the records helper; finding text in close posts. Built (0.3): the intake ask and the questions before acceptance posted in the thread; the records helper (no tools) that answers other people's questions in a thread; finding text in the thread at a close (step, done, stopped). Built for 0.4 (not released): EV ignores its own posts; Slack read intervals; the main agent handles the thread (talk mode, `ev pi begin|answer`, `budget_max_usd`; the keyword grammar and `channel_answerers` removed); compaction is the agent's decision (`ev pi compact`); project titles (data); `pi_plugins`. Checked with the real CLI: `--plugin-dir` loads a plugin's skills in a project-only session (`docs/e2e.md`).

Checked with real sessions (see `docs/e2e.md`): item to intake ask, accept, a project that raised an ask and a finding, chat, compact in the same session, each denied command refused, `/ev:status` from the plugin folder; a session that called `ev_request` and `ev_status` through the plugin's MCP server; an agent that raised a follow-up question, got the reply from the page once, and went on.

Seen in real Slack on 2026-12-03: the intake ask post in an item's thread (Slack shows "- " as "• " and a link as `<url|label>`, and the connector adds a "*Sent using*" line; the send result gives the posted message's ts). Not checked against the real thing: talk mode with the real CLI (the read-only tool set, the `--talk` guard hook, and the resume of a talk session with the wider PI set and another appended system prompt); `ev pi begin|answer|compact` run by a real agent; the agent's reading of free-text replies; a Slack thread end to end with talk replies; the records helper and a close post in a real Slack thread; Slack ingest, replies and posting end to end (only the result format was read, and the parser is tested against it); a follow-up question, its answer and the update posts in a real Slack thread; `ev_reply` from a real session; the intake-question call that says a request is unclear; the proxy with a real decision skill; a compact at the real 300,000-token limit; many projects at once.

Planned: standing rules; grouping of asks; a daily refresh of the decision skill; an audit card; the proxy answering alone; a Linear gate (`ev/channels/linear.py` is a stub); OS separation of agents.

## Layout

```
ev/           paths, rows, asks, spend, config, items, driver, guard, floor, care, runner, server, mcp, cli
ev/channels/  base (the promises), slack, linear (stub)
ev/prompts/   pi.md (the agent's contract), talk.md (talk mode), proxy.md, intake_question.md, records.md (the records helper), slack_*.md
ev/web/       queue.html, tokens.css
bin/ev        the program                       .mcp.json    the plugin's MCP server (bin/ev mcp)
commands/     the five slash commands        skills/ev/   what EV is, for an assistant
tests/        unittest; mutate.py + mutations.json prove each refusal test
docs/         00_design.md (the contracts; section 9 wins), 01_design_review.md, 02_build_brief.md,
              03_build_review.md, claude_code_facts.md, e2e.md (the checks with real sessions)
```

Import direction: `paths` ← `rows` ← `asks`, `spend`, `config`, `items` ← `driver`, `channels`, `floor`, `care` ← `runner`; `server` and `mcp` never import `runner` or `driver`; `cli` imports all. The runner and the server are two processes that meet only in the files.

## Test

```
python3 -m unittest discover -s tests      # all tests; no network, no real claude; each test uses a temp EV_HOME
python3 tests/mutate.py                    # switches each refusal off in a copy and expects its test to fail
python3 -m ev.check_page                   # page checks in a headless browser, on a spare port
claude plugin validate . --strict
```

## Gotchas

- Never point a test or a trial at the real state dir or port 8765: set `EV_HOME` to a temp folder and use a spare port.
- The state-dir lock is never held while a subprocess or a turn runs. Keep it so.
- The page is built with DOM calls only (no `innerHTML`). A test checks it.
- A turn has three rows in `turns.jsonl` (start, pid, end). "Delivered" means an end row with `ok: true`.
- An event is written where its row is written (`items.raise_ask`, `items.end_ask`, `items.add_finding`, the runner). Code that calls `asks.add` or `rows.end_ask` directly writes no event, so no surface is told.
- A channel's fan-out cursor moves also when posting is off: turning `post` on later sends no old news. The intake ask's event is written only for a channel item (`announce=True` in `_ingest`); an item from before that change has none, so its ask is never posted. A finding event carries `finding:<n>` as its ref; one with no ref (written by 0.2.0) names no finding, so a close post never carries an old finding.
- Compaction is the agent's decision (owner ruling 2026-12-03: "we only suggest"). Above `compact_at_tokens` EV adds a suggestion to the next prompt it sends anyway (again only after 5 more turns); the agent writes the hand-off in a turn, runs `ev pi compact` (refused, with the reason, when the hand-off is stale or has no `Next action:` line) and ends the turn; EV then sends `/compact` in the same session and the regain prompt. EV never compacts by itself. A compact that the CLI does by itself inside a turn (near 367k tokens) is the only fallback and runs no skill: there only the PreCompact hook text and the rule in `pi.md` (keep the hand-off current at each step boundary) apply.
- `pi_plugins` entries are trusted code: `--plugin-dir` loads the whole plugin (the CLI has no skills-only switch). An id is resolved at each turn, so a plugin update (a new install path) needs no config change.
- The Slack parser follows the connector's text format. If the connector changes it, ingest and replies return nothing (fail closed) and log a line; `ev item add` still works.
- The Slack calls need the owner's own settings (project-only settings drop the connector). The read set allows only the read tools and denies the send tool; the post set allows only the send tool.
- Review findings that were kept or deferred are in `docs/03_build_review.md`. The first two things to do next are its deferred major rows: one fold of `turns.jsonl`, and one home for the blocked-folder rule.
- `ev init` makes one call with no tools to learn the Slack connector's tool names. It never reads a channel and never posts.
