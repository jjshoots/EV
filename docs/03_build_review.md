# EV 0.1 build review

2026-12-03. The record of lead gate L3 of `02_build_brief.md`: both review skills, report-only, then the lead's triage. Every finding that was filed is in one of the three tables.

## How it ran

- **/fanout-design-review**, whole target (`ev/`, `bin/ev`, `tests/`), one chunk. Lenses run: 1 contract, 2 granularity, 3 extensibility, 4 complexity, 5 semantics, 6 reuse, 8 tests. Not run: 7 readability (budget), 9 restricted data (covered by the code review's lens 03).
- **/fanout-code-review**, the same target, one chunk. Lenses run: 03 restricted data, 06 observability, 09 import hygiene, 10 LLM discipline, 11 invariants, 13 architecture. Skipped because the repo has no such convention: 01 registry, 02 cache key, 04 component pattern, 05 polymorphic fields, 12 metrics. Not run because a design-review lens covers the same ground: 07 complexity, 08 tests.
- **One added judge** that runs code: it built adversarial cases in a temp copy and reported only what it reproduced.
- **Pre-pass**: both skills' measurement scripts ran over `ev/`. The repo states no complexity ceiling; the scripts' default of 8 is the skills' number.
- **Refute pass**: every blocking and major finding of the 13 lenses went to a refuter that defaults to refuted (37 findings, 14 refuted). Differences from the skills as written, made to stay inside the approved agent budget: one chunk per skill; the refuters took batches of 8 to 10 findings each (4 agents) instead of one agent per finding; the probe judge's findings were not sent to a refuter because each came with a reproduced run.
- **Agents**: 14 judges and 4 refuters, all report-only, never more than 10 at once. The fixes were made by the builders that owned each file (guard, runner, care, channels), one more fixer for the lower modules and the command line, and the lead for the driver.
- **Conventions**: the repo is new and has no lint or type config. The sheet the lenses judged against was written by the lead from `00_design.md` (sections 4, 5, 6, 9) and the brief; it was a scratch file and is not in the repo.

## Counts

| | Blocking | Major | Minor | All |
|---|---|---|---|---|
| Filed | 10 | 35 | 49 | 94 |
| Fixed | 10 | 21 | 13 | 44 |
| Kept with reason | 0 | 12 | 4 | 16 |
| Deferred | 0 | 2 | 32 | 34 |

Several findings are the same defect seen by two lenses; each is counted where it was filed and the tables say "same as". Ids: `c03` to `c13` are code-review lenses, `d1` to `d8` design-review lenses, `probe` the added judge.

Per lens (filed, then refuted of the blocking and major ones): c03 4 / 1; c06 7 / 1; c09 7 / 1; c10 6 / 2; c11 8 / 1; c13 5 / 2; d1 8 / 1; d2 7 / 1; d3 4 / 0; d4 8 / 3; d5 8 / 1; d6 6 / 0; d8 8 / none sent; probe 8 / none sent. Lens d4 (complexity) lost all three of its major findings: the repo states no size rule, so the lens had nothing of the repo's to cite.

## Fixed

| Id | Severity | Where | Finding | What was done |
|---|---|---|---|---|
| c03#0 | blocking | `ev/spend.py:235` | spend.agents() puts raw session ids into its problems list, which server.current_state() serves in /api/state and the page renders. | spend.agents names the project, never a session id; test through server.current_state |
| c03#1 | blocking | `ev/driver.py:425` | The proxy option set allows the bare `Read` tool on any path, not only the decision skill's folder, while it is fed other people's channel text. | refuter: unverifiable; the lead then measured it on the CLI (a bare Read rule reads any path) and scoped the rule to the skill folder |
| c11#0 | blocking | `ev/runner.py:552` | recover() SIGTERM/SIGKILLs the process group of every recorded pid with no check that the pid is still the turn's claude process. | recover kills only a process that leads its own group and runs claude (driver.is_turn_process) |
| c11#1 | blocking | `ev/runner.py:178` | _replies advances the replies cursor even when handle_reply left a reply unhandled (mark False on bad ask-file lines or end_ask 503), so that reply is never read again. | handle_reply returns retry for a reply left unhandled; the runner keeps the cursor |
| d5#0 | blocking | `ev/runner.py:393` | Only a `stopped` ask answered `stop` stops a project; a runner-raised `care` ask, whose `stop` choice says "The project stops.", is instead delivered to the PI and the project keeps running. | any runner ask answered stop stops the project and is not sent to the agent |
| d5#1 | blocking | `ev/runner.py:565` | The runner never validates its first config; `_reload` then keeps that unvalidated config as "the last good one" for the runner's whole life. | run validates the first config and exits 1 with the problems; ev run checks too |
| d5#2 | blocking | `ev/channels/slack.py:259` | Replies are read only for the first 20 open threads in item order; every later item's thread is never read while 20 older items stay open. | replies rotate over all threads, 20 per call |
| probe#0 | blocking | `ev/guard.py:332` | The guard compares the push target as text after stripping only `refs/heads/`, but git also resolves a short target like `heads/main` to the default branch. A plain `git push` to main the... | the push destination is read the way git reads it (heads/main, extra slashes, case) |
| probe#1 | blocking | `ev/guard.py:280` | Push options are matched by exact name, but git accepts any unique prefix of a long option. Abbreviated forms of force, delete, mirror and all-branches pushes are not refused. | push options are an allow-list; every abbreviation and unknown option is refused |
| probe#4 | blocking | `ev/rows.py:157` | Money checks accept infinity. JSON `1e400` and a long string of digits after `accept` in a channel reply both parse as `inf`, and `inf` passes `value < 0`. The ask choice cost check (asks... | every money and number check needs a finite value; the server never writes Infinity |
| c03#2 | major | `ev/driver.py:437` | The Slack read set loads the owner's user and local settings (no --setting-sources), so their allow rules widen the tools available to a session that reads other people's channel text. | the Slack read set now denies the send tool (a deny rule wins); project-only settings were measured to drop the connector, so they cannot be used |
| c06#0 | major | `ev/runner.py:178` | A reply that handle_reply leaves unmarked ('ignored', e.g. while an ask file has a bad line) writes no row and no log line, yet the runner advances the replies cursor past it. | same defect as c11#1 |
| c06#1 | major | `ev/runner.py:27` | Logging is never configured anywhere (no basicConfig/handler), so the runner and server logs use Python's last-resort handler: no timestamp, level or logger name, and INFO is dropped. | refuted, but cheap: run and serve now set a log format with time, level and name |
| c06#2 | major | `ev/care.py:119` | care._stop discards the status of asks.add_once and resets the care field regardless, with no log line when the care ask is refused. | care logs a refused care ask and keeps its state |
| c10#0 | major | `ev/channels/slack.py:303` | A Slack post counts as sent when any send-tool result names the right channel; thread_ts, the posted text and the call count the prompt dictates are never checked. | a post counts only with exactly one send, the right channel, thread and text |
| c10#1 | major | `ev/driver.py:436` | The Slack read set inherits MCP and all setting sources and denies nothing, so allow rules in the owner's user settings join --allowedTools; the read set is not 'only the read tools'. | same as c03#2 |
| c11#2 | major | `ev/runner.py:192` | _accept skips every intake whose item already has a project, so items.accept's promised repair of a missing grant row is never called. | the runner calls items.accept again when a project has no grant row |
| c11#3 | major | `ev/runner.py:330` | A refused turn writes no turn row, so permanent refusals (cwd no longer in config repos) never count toward MAX_FAILS and never raise a stopped ask. | a refused turn that is not busy raises one stopped ask |
| c11#4 | major | `ev/runner.py:399` | Start counts as done once an agent_sessions row exists, but driver writes that row before the run, so a failed start turn's first prompt is never redelivered. | started means a delivered start turn; a failed first turn is sent again, then one stopped ask |
| c11#6 | major | `ev/care.py:191` | The regain step clears care whether or not the regain turn succeeded; a failed regain is never resent. | care clears only after an ok regain; resend, then one care ask |
| d1#1 | major | `ev/channels/base.py:118` | One bad line in posts.jsonl makes every Channel.post return False with no log line, and no reader reports the bad lines of posts.jsonl. | post logs the bad line; the page and doctor report bad lines of posts.jsonl |
| d2#0 | major | `ev/cli.py:26` | over-fragmented (shotgun surgery): Slack connector knowledge is split across cli.py, channels/slack.py, driver.py and config.py, with the tool-name suffixes defined twice. | cli uses the Slack tool-name constants of the channel module; its own copies are gone |
| d3#0 | major | `ev/config.py:14` | The gate-kind list is kept twice: config.GATE_KINDS and channels.KINDS must agree by hand, so adding a channel variant needs two registration lines in two modules, and nothing checks they... | same as d1#2 |
| d5#3 | major | `ev/runner.py:178` | The replies cursor advances past replies that handle_reply deliberately left unhandled (mark False on a 503 / bad ask lines), so they are never read again. | same as c11#1 |
| d5#4 | major | `ev/runner.py:552` | recover() kills the process group of any pid recorded in a stale start row without checking the pid is still that claude process. | same as c11#0 |
| d5#5 | major | `ev/runner.py:340` | A turn refused because the project's repo is no longer in config.repos writes no row, so it never counts as a failure and the project retries silently forever. | same as c11#3; a repo gone from config raises the ask before any driver call |
| probe#2 | major | `ev/guard.py:150` | The reader recognises only a fixed set of wrapper commands and shell words. Common ways of running a command it does not know reach `git push` unseen. | the reader fails closed: quoted or globbed command names, xargs, find -exec, env -S, shells with a script, unknown wrappers |
| probe#3 | major | `ev/guard.py:238` | The guard reads aliases and `remote.*.push` from git config as they are before the command runs. Config that is set earlier in the same command line, or through the environment, is never ... | GIT_* variables, --config-env and writes of alias, remote push, push.default and branch merge settings are refused; a branch change earlier in the same command makes a bare push unreadable |
| probe#5 | major | `ev/runner.py:477` | Step 6 visits projects in a fixed id order and fills the cap first-come. Projects that keep reporting `working` take every slot on every tick. | projects are ordered by the oldest last turn, so the cap rotates |
| probe#6 | major | `ev/rows.py:101` | `append` writes onto whatever the file ends with. After a kill in the middle of an append, the next row is glued onto the partial line and is lost as well. | append starts a new line when the file ends in a partial row |
| probe#7 | major | `ev/guard.py:197` | The deploy check needs the listed words to come right after the program name. A global option placed before the subcommand avoids it. | deploy entries match across global options; docker image push is covered |
| c06#3 | minor | `ev/channels/base.py:129` | A failed post leaves only `ok: false`: the False return of _post logs nothing, the exception path logs only the type name, and the row carries no reason or turn id. | a failed post logs gate, thread, kind and ask id |
| c06#4 | minor | `ev/runner.py:589` | Runner start, recovery and stop leave no log line or row: recover() ends turns silently, the loop exit logs nothing, and the heartbeat is overwritten. | the runner logs start, each recovered turn, and exit |
| c06#6 | minor | `ev/runner.py:122` | The intake-question one-shot carries the bare purpose 'intake_question' (project ""), and a failed call returns "" with no log line. | a failed intake-question call logs a warning |
| c11#7 | minor | `ev/rows.py:239` | add_ask discards the status of the replacement withdraw, so a refused withdraw still returns 200 with the old ask left live. | add_ask checks the replacement's withdraw first and writes nothing when it is refused |
| d1#2 | minor | `ev/config.py:14` | Gate kinds are kept in two places, config.GATE_KINDS and channels.KINDS, so a new channel needs two registrations in two modules. | a test now checks the two kind lists agree |
| d8#0 | minor | `ev/items.py:118` | Intake refusals for a bad budget_usd and for non-string author_id/author/link have no test and no mutations.json entry; switching each off leaves all 459 tests passing. | the missing tests and mutation entries were added |
| d8#1 | minor | `ev/items.py:130` | No test proves add_item_with_intake or accept writes under the state lock. Replacing either `with rows.locked():` with nullcontext survives the whole suite. | the missing tests and mutation entries were added |
| d8#2 | minor | `ev/asks.py:149` | The refusal of a pick with no `why` or no `would_change` has no test. Turning it into `pass` leaves the suite green. | the missing tests and mutation entries were added |
| d8#3 | minor | `ev/config.py:159` | Four validate() refusals have no test: slack not an object, slack.server_key/send_tool not a string, slack.read_tools not a list of strings, and TEXT_FIELDS not a string. Each survives it... | the missing tests and mutation entries were added |
| d8#4 | minor | `ev/channels/slack.py:299` | No test covers `_post` returning False when the post turn is not ok. Removing the check survives, so a failed turn that carries a send result still counts as posted. | the missing tests and mutation entries were added |
| d8#5 | minor | `ev/cli.py:157` | Three cli guards have no test: the `init` refusals for Slack flags without --slack-channel and for a missing --decision-skill path, and the is_ours guard against pid <= 1. Each survives i... | the missing tests and mutation entries were added |
| d8#6 | minor | `ev/asks.py:294` | No test covers the 'no repo in config' branch of asks.check() or spend.check(). Silencing it survives, and the problem is then dropped without a word. | the missing tests and mutation entries were added |
| d8#7 | minor | `tests/test_server.py:156` | The wrong-token test builds its 'wrong' token as 'x' + token[1:], but the page token is secrets.token_urlsafe(32). That token starts with 'x' 1 time in 64, and then the 'wrong' token is t... | the wrong-token test can no longer build the real token |

## Kept with reason

| Id | Severity | Where | Finding | Why it stays |
|---|---|---|---|---|
| c09#0 | major | `ev/spend.py:29` | The blocked-folder rule (design C3) is implemented twice: spend._blocked is a verbatim copy of asks._blocked, so the security rule has no single owner. | refuted: no rule on the sheet forbids the copy, and spend may not import asks |
| c10#2 | major | `ev/runner.py:141` | _ingest makes one serial intake_question model call per new channel message inside the tick, not via the pool. | refuted: the design puts the intake-question call inside the ingest step |
| c10#3 | major | `ev/runner.py:274` | PI-facing prompts are built inline at call sites, and they restate contracts pi.md already holds: the status.json shape (runner.py:274) and the hand-off sections (care.py:136-138). | refuted: the brief fixes the prompt files to six |
| c11#5 | major | `ev/items.py:229` | projects() silently skips bad lines and the runner and set_project act on the result, so a torn latest project row reads as the previous state. | refuted: bad lines of projects.jsonl are reported on the page and by doctor; a torn row needs power loss between write and fsync |
| c13#0 | major | `ev/spend.py:205` | The meaning of turns.jsonl (fold rows by turn_id; live = no end row; last = latest end) is defined three times: driver.turns/live_turns/last_turn, runner._Snapshot, and spend._live_turns,... | refuted by the code-review refuter (one fold is not a rule on the sheet); the same point survived in the design review: see d6#0, deferred |
| c13#1 | major | `ev/spend.py:29` | spend.py re-implements asks.py's blocked-folder rule and project-repo lookup verbatim (_blocked, inline parts check, _repo_of_project) instead of sharing one definition. | refuted: see c09#0 |
| d1#0 | major | `ev/runner.py:233` | The runner and driver read turns.jsonl and agent_sessions.jsonl, drop the bad lines, and act on the partial rows. Neither the page nor doctor ever reports those bad lines. | refuted: the page already reports those bad lines through spend.agents; doctor now reports them too |
| d2#1 | major | `ev/runner.py:379` | over-fused: _plan both chooses this tick's turn and performs project state transitions, runner asks and chat repairs, as its docstring admits. | refuted: _plan is one ladder in the order the design sets; its writes are keyed |
| d4#0 | major | `ev/guard.py:269` | push() fuses three phases (option parse, explicit refspecs, implicit-push config) over shared locals remote/positional/tags/current. | refuted: the repo states no size ceiling. Note: the guard was then rewritten for the probe findings and grew to 720 lines |
| d4#1 | major | `ev/runner.py:379` | _plan is a nine-rung priority ladder with writes interleaved and a mutable stopped_live flag threaded through rungs. | refuted: same reason |
| d4#2 | major | `ev/channels/base.py:215` | _decide returns a positional 5-tuple from twelve sites; the answer branch nests six status checks inside len(matches)==1. | refuted: same reason |
| d5#6 | major | `ev/runner.py:598` | Proxy pick turns share the pool but are not counted against max_agents, so live claude processes can exceed the cap. | refuted: the design caps project turns only; proxy and channel calls carry no cap |
| c09#2 | minor | `ev/asks.py:16` | asks and spend import config, a sideways edge the recorded import direction does not grant (only items was granted asks/spend/config). | asks and spend need config for repos and blocked folders; the lead granted the edge in the build contracts |
| c09#3 | minor | `ev/channels/slack.py:14` | channels/slack.py imports ev.driver, an edge the import direction does not grant (channels import rows, paths, config; base also items, asks). | SlackViaClaude takes a driver by design (section 9); the edge is needed for the option sets |
| c13#3 | minor | `ev/channels/slack.py:14` | Import edges not in the stated direction or the lead's extensions: channels/slack imports driver; asks and spend import config (design says they import rows only). | same as c09#2 and c09#3 |
| d1#7 | minor | `ev/check_page.py:173` | The check script writes picks.jsonl, agent_sessions.jsonl and heartbeat.json directly. It does not go through floor, the driver or the runner, which are their listed writers. | check_page is a developer script (simple tier); it writes fixture rows by design |

## Deferred

| Id | Severity | Where | Finding | Why later |
|---|---|---|---|---|
| d6#0 | major | `ev/spend.py:205` | turns.jsonl is folded into merged turns in three places with two different liveness rules: driver.turns/live_turns, spend._live_turns, and runner._Snapshot.__init__. | turns.jsonl is folded in three modules with two liveness rules (driver, spend, runner). Survived the design refuter. One fold in rows.py is the fix; it touches three modules and the server's import rule, so it is its own change |
| d6#1 | major | `ev/spend.py:81` | spend._repo_of_project and spend._blocked are verbatim copies of asks.project_repo and asks._blocked. | spend copies asks' blocked-folder rule and project-repo lookup. Survived the design refuter. Fix: move both to config |
| c03#3 | minor | `ev/runner.py:519` | With no decision skill, the 'accepted' post carries another person's verbatim first sentence into the Slack post prompt, which holds the send tool. | the accepted post repeats the requester's own first sentence in their own thread; low harm, posting is off by default |
| c06#5 | minor | `ev/driver.py:154` | An exception inside a driver's _run is reduced to 'Type: message' on the end row; its traceback is never logged. | the end row keeps type and message; a traceback in the log is a nice-to-have |
| c09#1 | minor | `ev/spend.py:81` | spend._repo_of_project duplicates asks.project_repo line for line, minus the INTAKE guard; the projects.jsonl repo lookup lives in two modules that are neither its writer (items). | same duplicate as d6#1 |
| c09#4 | minor | `ev/channels/base.py:283` | cursors.json has two writers: runner._set_cursor and channels.base.handle_reply each read-modify-write it, against the one-writer rule. | cursors.json has two writers with disjoint keys, both under the lock; split the file later |
| c09#5 | minor | `ev/care.py:29` | care.read_status reads the state-dir file handoff/<project>/status.json with a raw json.loads instead of rows.read_json, the repo's reader for overwritten JSON files. | status.json is written by the agent, not by EV; a raw read with full checks is deliberate, could move to rows.read_json |
| c09#6 | minor | `ev/cli.py:251` | pid files under the state dir are written, read and unlinked with raw Path I/O and without the state-dir lock, outside rows. | pid files are written without the state lock; one writer (ev start/stop), low risk |
| c10#4 | minor | `ev/cli.py:109` | The init probe builds a fifth, ad-hoc option set at the call site; with mcp inherit and user allow rules it is not the 'tool-less' call the design names. | the init probe builds its own option set; it has no tools, move it into driver later |
| c10#5 | minor | `ev/runner.py:128` | intake_question keeps the first non-empty line of any reply, so a multi-line or fenced reply is accepted instead of failing closed to the first-sentence fallback. | the intake question keeps the first line of any reply; it is only a proposal shown to the owner |
| c13#2 | minor | `ev/channels/base.py:283` | cursors.json has two writers with two key schemes: runner._set_cursor writes gate cursors (strings) and channels.base.handle_reply writes `handled:<name>` lists into the same object. | same as c09#4 |
| c13#4 | minor | `ev/runner.py:44` | Two different fencing idioms for outside text in prompts: runner._fence rewrites ``` to ''' inside a fixed fence, channels/slack._fence picks a longer fence. | two fencing idioms for outside text; both safe; unify later |
| d1#3 | minor | `ev/cli.py:109` | The Slack probe in init builds its own SessionOpts inline in cli.py. It is not one of the fixed option sets that driver.py builds. | same as c10#4 |
| d1#4 | minor | `ev/cli.py:326` | doctor runs the `claude` binary directly, outside ClaudeCliDriver, and hardcodes the name `claude`. | doctor runs claude --version directly; a version check is not a turn |
| d1#5 | minor | `ev/driver.py:402` | pi_opts is an option-set builder, but it also creates the hand-off directory on disk. | pi_opts creates the hand-off folder; move the mkdir to the runner later |
| d1#6 | minor | `ev/cli.py:251` | cmd_start writes pid files in the state dir with a raw write_text and does not take the state-dir lock. cmd_stop also unlinks them without it. | same as c09#6 |
| d2#2 | minor | `ev/spend.py:205` | over-fragmented: turns.jsonl is folded by turn_id in three places with two definitions of 'live', and driver.last_turn has no production caller. | same as d6#0 |
| d2#3 | minor | `ev/driver.py:147` | too-deep / data clump: the eight turn arguments pass through start/send/_turn/_locked_turn, then get re-packed into a thread-local dict so FakeDriver can read the fields the _run hook sig... | eight turn arguments pass through four functions; a small record would be cleaner |
| d2#4 | minor | `ev/channels/base.py:215` | too-deep: _decide returns an anonymous 5-tuple from 12 return sites, and handle_reply depends on its positional order. | _decide returns a 5-tuple; a named tuple would read better |
| d2#5 | minor | `ev/runner.py:139` | too-deep: an item has two shapes, the channels.Item dataclass and the stored item dict, converted field by field at one call site in runner. | an item has two shapes (dataclass and row) |
| d2#6 | minor | `ev/care.py:123` | over-fragmented: _compacted is a one-expression lazy element with one caller. | a one-line helper with one caller |
| d3#1 | minor | `ev/channels/__init__.py:18` | make() requires every channel class to accept (gate, cfg, driver), but the base Channel.__init__ declares only (gate, cfg) and FakeChannel's third positional is items, so a subclass that ... | make() passes a driver that the base constructor does not declare |
| d3#2 | minor | `ev/channels/base.py:141` | The hooks are plain methods that raise NotImplementedError, not abstract, so a Channel subclass that forgets _post constructs fine and fails only inside post(), after the dedupe row is wr... | channel hooks raise NotImplementedError and are not abstract methods |
| d3#3 | minor | `ev/cli.py:383` | Per-kind connector setup knowledge lives outside the channel unit: doctor branches on gate kind and config.load special-cases the slack key, so a second connector-backed channel (Linear i... | doctor and config hold per-kind Slack knowledge; matters when a second gate kind is real |
| d4#3 | minor | `ev/spend.py:127` | totals is golf: 31 branches in 14 statements, a generator unpacked by TYPES order, a ternary inside a sort-key lambda. | spend.totals is dense |
| d4#4 | minor | `ev/asks.py:155` | refusals runs six validation phases in one body; choices and rests_on loops sit beside already-extracted _intake/_pick_refusals. | asks.refusals has six phases in one body |
| d4#5 | minor | `ev/care.py:174` | step falls through from the stash block into the compact block by reassigning the local care, an implicit state transition. | care.step falls through from stash to compact |
| d4#6 | minor | `ev/channels/slack.py:132` | parse_thread repeats the predicate 'message is not None and not message["lines"]' in three elif arms and re-runs each regex after matching. | parse_thread repeats a predicate |
| d4#7 | minor | `ev/cli.py:143` | cmd_init mixes repo merging, Slack-gate editing, other flags, save and report in one body. | cmd_init does five things in one body |
| d5#7 | minor | `ev/runner.py:424` | The chat two-failure rule is keyed on the exact id list, so a new owner message after two failed chat turns resets the count and sends again despite a live `stopped` ask. | the chat two-failure count is keyed on the exact message ids, so a new message resets it |
| d6#2 | minor | `ev/items.py:74` | items._next_ask_id re-implements the ask-id rule that rows.add_ask owns, to predict the id add_ask will assign. | items predicts the ask id that rows.add_ask will make |
| d6#3 | minor | `ev/server.py:64` | The ISO-time-to-epoch parser is written three times: server._seconds, runner._epoch, care._epoch. | the ISO-time parser is written three times |
| d6#4 | minor | `ev/runner.py:44` | Fencing untrusted text for a prompt is implemented two different ways: replace ``` with ''' (runner._fence, floor.prompt inline) and a longer-fence computation (slack._fence). | same as c13#4 |
| d6#5 | minor | `ev/runner.py:233` | The started-session-id set is read from agent_sessions.jsonl by server.session_ids and again inline in runner._Snapshot, the runner copy without the `session_id` need. | the session-id set is read in two places |

The two deferred major findings (d6#0, d6#1) are the first things to do after 0.1: one fold of `turns.jsonl` in `rows.py`, and one home for the blocked-folder rule and the project-repo lookup.

## Unbuilt or unverified spec items

| Item | State |
|---|---|
| Slack ingest, replies and posting against the real connector | Built and unit-tested against the recorded result format with invented text. Never run end to end. No post was ever sent |
| The proxy pick with a real decision skill | Built and tested with the fake driver. Not run with a real skill |
| Compact at the real limit (300,000 tokens); the CLI's own compact inside a turn | Not run. The compact was run with the limit forced low |
| "A loop step closed" post from `status.json` | Built (kind `step`); tested only through the channel base's rules |
| Probe notes not acted on | A grandchild that leaves the turn's process group outlives the turn limit; two gates may name one channel with different owner ids; `gh run rerun` is allowed (not in ruling D12) |
| Guard limit, accepted | A command run through an interpreter or a build tool (`python -c`, `make`, a script file) is not read by the guard. Research work must run code. The README says an agent that ignores its instructions can do what the owner can |

## Gates after the fixes

See the README's Test section for the commands. The lead ran each one after the last fix; the numbers are in the build's final report and in `e2e_0.1.md`.
