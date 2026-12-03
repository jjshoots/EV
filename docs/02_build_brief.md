# EV 0.1 build brief

v1, 2026-12-02. For a session with no history of the design talk. Read `docs/00_design.md` (v2) in full first: it holds the contracts. Where section 9 of the design and an earlier section differ, section 9 wins. This brief says what to build, in what order, and how to check it. It does not repeat the contracts.

`SRC` below = `<the first-step prototype, outside this repo>` (read-only source of the port; read only the files listed in §1).

## §0 Rulings you must not re-litigate

| # | Ruling | Source | Consequence in code |
|---|---|---|---|
| D1–D10 | See design section 7 | owner, 2026-12-02 | The page shows only asks, findings on demand, spend and agents on demand. No project list, no records view, no running-agents view |
| D11 | Chat is delivered at the PI's next turn boundary | owner | Chat states queued, delivered, answered. No write into a running turn |
| D12 | A PI may push a non-default branch and open a pull request | owner | PI deny list: push to the default branch, any force push, `gh pr merge`, `gh release`, `gh workflow run`, `gh api` with a write method, deploy commands. Everything else in the repo is allowed |
| D13 | EV posts in Slack as the owner, last line "Posted by EV <version>" | owner | Version read from `.claude-plugin/plugin.json` at run time. Posting is off unless the gate has `post: true` |
| D14 | Everyone in the channel may answer an ask there | owner | `by: owner` only for the owner's id, else `by: person` + id and name. Config `channel_answerers: everyone` |
| D15 | Stash, then `/compact` in the same session, then regain. Never a fresh session in place of the compact | owner | `care.py` |
| D16 | The runner is code and drives the installed `claude` CLI headless. No Agent SDK, no API key | architect; facts file | `ClaudeCliDriver` behind `Driver` |
| D17 | Standard library only. Python 3.11+. No pip installs | architect | No third-party imports |
| D18 | Nothing about a company, product, person, project, patient or dataset goes into this repo | owner | Examples use invented neutral projects ("Tide tables", "Bridge loads"). See §4 |
| D19 | State lives in `$EV_HOME` (default `~/.ev/`), never in a repo and never in the plugin folder | architect | `paths.py` is the only place that knows |

## §1 Files you will touch: read these first, in full

READ (the port's source; do not edit; do not read anything else under `SRC`):

| File | Lines |
|---|---|
| `SRC/factory/rows.py` | 155 |
| `SRC/factory/ask.py` | 222 |
| `SRC/factory/spend.py` | 206 |
| `SRC/factory/server.py` | 139 |
| `SRC/factory/check_page.py` | 201 |
| `SRC/factory/tests/test_factory.py` | 427 |
| `SRC/viz/queue.html` | 477 |
| `SRC/viz/tokens.css` | 272 |
| `docs/00_design.md`, `docs/01_design_review.md`, `docs/claude_code_facts.md` | in this repo |

NEW (all in `<this repo>`): `ev/__init__.py`, `ev/__main__.py`, `ev/paths.py`, `ev/rows.py`, `ev/asks.py`, `ev/spend.py`, `ev/config.py`, `ev/items.py`, `ev/driver.py`, `ev/floor.py`, `ev/care.py`, `ev/runner.py`, `ev/channels/__init__.py`, `ev/channels/base.py`, `ev/channels/slack.py`, `ev/channels/linear.py`, `ev/server.py`, `ev/cli.py`, `ev/check_page.py`, `ev/prompts/{pi,proxy,intake_question,slack_ingest,slack_replies,slack_post}.md`, `ev/web/queue.html`, `ev/web/tokens.css`, `bin/ev`, `commands/{init,start,stop,status,item}.md`, `skills/ev/SKILL.md`, `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `tests/test_rows.py`, `tests/test_items.py`, `tests/test_asks.py`, `tests/test_spend.py`, `tests/test_server.py`, `tests/test_config.py`, `tests/test_driver.py`, `tests/test_runner.py`, `tests/test_floor.py`, `tests/test_care.py`, `tests/test_channels.py`, `tests/test_cli.py`, `tests/fakes.py`, `README.md`, `.gitignore`.

MOD at the end: `docs/claude_code_facts.md` (remove anything that names the source project). DELETE at the end: `docs/design_source.md`, `docs/00_design_numbered.txt`, `docs/review_raw/`.

Baseline commands (free) and expected output, before any edit:

| Command | Expected |
|---|---|
| `cd SRC && python3 -m unittest discover -s factory/tests 2>&1 \| tail -1` | `OK` (43 tests) |
| `claude --version` | `2.1.335` or newer; record the value in `ev/driver.py` as `TESTED_CLI` |
| `python3 --version` | 3.11 or newer |
| `cd <this repo> && git status --short \| wc -l` | only files under `docs/` |

## §2 Exact specifications

Contracts: design sections 5 and 9. Details the design leaves to the build:

**`ev/paths.py`** — `home() -> Path` (env `EV_HOME`, else `~/.ev`), one function per file path (`asks()`, `decisions()`, ... `handoff(project)`), `ensure()` makes the folders with mode 0700. No other module builds a state path.

**`ev/rows.py`** — port. Signatures: `read_rows(path, need=()) -> (rows, bad)`; `latest(rows, key) -> dict[id -> row]`; `locked()` (context manager on `home()/.lock`; blocking; never held across a subprocess); `append(path, row)`; `end_ask(ask_id, end, key="", reason="", by="", via="", author_id="", author="", extra=None) -> (status, row|refusal)`; `add_ask(ask, replaces="") -> (status, row)`. `extra` carries `budget_usd` and `repo` for an intake answer. The `fdir` argument of the port goes away (paths come from `paths`); tests set `EV_HOME`.

**`ev/asks.py`** — port of `ask.py`: `KINDS`, `refusals(ask)`, `prepare(ask, repo)`, `add(ask, replaces="") -> (status, row)` (validate, then `rows.add_ask`), `check() -> list[str]`, `source_changed`. Changes: design 5.2 C1 to C3 and section 9 (intake). The one-source word search of the port is dropped (the page is the only served HTML). The repo of an ask is the repo of its project row.

**`ev/spend.py`** — port; `agents()` reads live turns from `turns.jsonl` plus transcript file times for the session ids in `agent_sessions.jsonl` (it uses `os.stat` only; it never opens a transcript).

**`ev/config.py`** — `load()`, `save(cfg)`, `validate(cfg) -> list[str]`, `DEFAULTS`. Fields: design 5.7 plus `channel_answerers`, `slack: {server_key, read_tools[], send_tool}` (filled by init), `pi_allowed_tools` (default `Read, Edit, Write, Glob, Grep, Bash, Agent, Skill, TodoWrite, NotebookEdit, WebSearch, WebFetch`), `pi_disallowed_tools` (D12, as scoped Bash rules; check the rule syntax against `claude --help` and the facts file, and prove each deny rule with the end-to-end check in §3 step 12).

**`ev/items.py`** — `add_item_with_intake(item) -> (status, ask)` (one lock; no second ask for the same `gate + ref`); `accept(ask, answer) -> project` (one lock: project row with a new uuid session id, state `start`, and the grant row); `set_project(id, **fields)`; `projects() -> dict`; `add_finding`, `findings()`; `add_chat(project, frm, text, reply_to="") -> row`; `set_chat(id, state)`; `chat(project)`; `add_feedback(...)`.

**`ev/driver.py`** — design 5.3 and section 9. `ClaudeCliDriver._run` starts the CLI with `subprocess.Popen(..., start_new_session=True)` so the process group can be killed; it reads stdout line by line as JSON; unknown event types are ignored; a line that is not JSON makes the turn `ok: false`. `FakeDriver(script)` takes a list of `Turn` or callables and records every call in `.calls`. Assumption to verify at step 6, not to guess: the names of the stream's event types and fields (`system/init`, `assistant` with `message.usage` and `parent_tool_use_id`, `user` with tool results, `result`, `system/compact_boundary`).

**`ev/floor.py`** — `route(ask, cfg, spend_rows) -> "owner" | "proxy"`; `pick(ask, cfg, driver) -> row` (appends one `picks.jsonl` row always). The proxy prompt gives the ask as a fenced JSON block and asks for one JSON object `{pick, why, would_change, sure, ask_instead}`.

**`ev/care.py`** — `due(project, last_turn, status, cfg) -> bool`; `step(project, driver, cfg) -> None` (advances the `care` field by one send); `verify_handoff(path, since) -> list[str]`.

**`ev/runner.py`** — `tick(cfg, driver, channels, pool) -> None` (design 5.4 and section 9); `run(cfg)` (lock, recover, loop with `time.sleep(cfg.tick_seconds)`, default 20); `recover()`.

**`ev/channels/base.py`** — `Item`, `Reply` dataclasses; `Channel` with the base methods of design 5.8 and section 9; `FakeChannel`. `KINDS = {"slack": SlackViaClaude, "linear": LinearChannel}`.

**`ev/channels/slack.py`** — `SlackViaClaude(gate, cfg, driver)`. Each operation is one `driver.one_shot` with the Slack read set or the Slack post set. The prompt tells the model which tool to call with which arguments and to say "done"; the code then parses `turn.tool_results`. Write the parser against the real result format (step 11); if the format is not parseable in code, stop and report: do not fall back to model prose.

**`ev/server.py`** — port plus design 5.9 and section 9 (page token: header `X-EV-Token` on every POST).

**`ev/cli.py`** — `ev init|run|serve|start|stop|status|doctor|item add|ask add|ask withdraw|ask check|spend add|spend check|finding add|pi ask|pi finding|pi note|pi spend`. `init` flags: `--repo PATH` (repeat), `--slack-channel`, `--slack-mention`, `--slack-owner-id`, `--slack-post`, `--decision-skill`, `--budget`, `--model`, `--show`. `start` runs `run` and `serve` detached, pid files and logs under the state dir; `stop` ends both and any live turn's process group.

**`ev/web/queue.html`** — port. Add: intake card (the request as a quoted block with its author and link, budget and repo inputs); chat for the selected project (key `c`; collapsed by default; state chips; disabled with "No agent yet" when the project has no session); Answers view (key `a`); runner chip (words "runner off" when the heartbeat is older than 3 ticks); the proxy's pick labelled "Proxy pick", a PI's pick "Agent pick". Keep: DOM-built only (no `innerHTML`, no `insertAdjacentHTML`), the chip vocabulary, the terse text. Every fixed string is at most a few words.

**Prompts** — plain, short. `pi.md` is design 5.10 with section 9's `ev pi` commands and the ask JSON schema. Every prompt that carries outside text puts it in a fenced block and says that the block is data.

**Plugin** — `plugin.json` `{name: "ev", version: "0.1.0", description}`; `marketplace.json` `{name: "ev-market", owner: {name: "EV"}, plugins: [{name: "ev", source: "./"}]}`. Commands call `${CLAUDE_PLUGIN_ROOT}/bin/ev`. `/ev:init` asks the user for repos and gates in the conversation, then runs `ev init` with flags, then `ev doctor`.

**README.md** — what EV is; install from a private repo (`/plugin marketplace add jjshoots/EV` is the only place the owner's account name appears; write it as `<owner>/EV` with one example line); init; start; the page and its keys; the two control panels; the safety model in plain words (floor, repo allow-list, what a PI may do, declared spend, one OS user, D12 and D14 consequences); Built / Planned lists.

**Tests** (stdlib `unittest`, no network, no real `claude`; every test sets `EV_HOME` to a temp dir):
- Port the 43 (some become moot with the dropped word search: say which).
- rows/asks: pick-less intake ask is a good row; `asks.add` refuses each bad ask; `end_ask` with `via`, `by: person`; intake `extra`.
- items (`tests/test_items.py`): one intake ask per `gate + ref`; `accept` writes project and grant under one lock; killed between calls leaves no half state (simulate by calling the step twice).
- driver (Fake and a stub executable that prints a recorded stream): second send on a busy session is refused and writes no row; start row before spawn; end row on failure; turn limit kills the group; `cwd` outside `config.repos` refused; tokens from the main loop only; `compact_boundary` sets `compacted`.
- runner: item → intake ask, nothing starts until accept; accept → start once (restart in between: still once); answer delivered once, resent after `ok: false`, `stopped` ask after 2 failures; chat queued → delivered → answered, a message added mid-turn waits; tick does not block on a running turn; `max_agents` cap; second runner exits; recover kills the recorded group and writes the end row; missing or stale status → one `stopped` ask, not one per tick; `waiting` with no live ask → one `stopped` ask.
- floor: each floor condition routes to owner even when the proxy says otherwise; empty `proxy_may_answer` → owner; proxy parse failure → one pick row with an error, no retry.
- care: above the limit at a boundary → stash, verify, compact, regain, same session id; not at a boundary → nothing; failed verify → one `care` ask and no compact; no `compacted` → `care` ask.
- channels: `post` with `post: false` sends nothing; post to an item that was not accepted refused; same post key sent once; owner reply answers with `by: owner`; other author answers with `by: person`; with `channel_answerers: owner` a non-owner answer becomes feedback; a non-answer from a non-owner becomes feedback and never a chat row; a page answer and a channel answer for one ask: first wins, second gets 409; unparseable tool results → empty result.
- server: the port's gate tests; POST without the page token refused; `/api/chat` refused for a project with no session.
- cli: `init` refuses a path that is not a git work tree; `ev pi ask` refuses kind `intake`, a wrong token, another project's ask; `ev pi spend` refuses `grant`.
- Each refusal test must fail when its refusal is disabled. Prove it with a mutation script and report the count.

## §3 Build order and gates

One builder per step unless the lead joins steps. Each step's files are owned by that step only.

| Step | Files owned | Command | Expected |
|---|---|---|---|
| 1 | `ev/__init__.py`, `ev/__main__.py`, `ev/paths.py`, `ev/rows.py`, `tests/test_rows.py`, `tests/fakes.py`, `.gitignore` | `python3 -m unittest tests.test_rows` | `OK` |
| 2 | `ev/config.py`, `tests/test_config.py` | `python3 -m unittest tests.test_config` | `OK` |
| 3 | `ev/asks.py`, `ev/spend.py`, `tests/test_asks.py`, `tests/test_spend.py` | `python3 -m unittest tests.test_asks tests.test_spend` | `OK` |
| 4 | `ev/items.py`, `tests/test_items.py` | `python3 -m unittest tests.test_items` | `OK` |
| 5 | `ev/server.py`, `ev/web/queue.html`, `ev/web/tokens.css`, `ev/check_page.py`, `tests/test_server.py` | `python3 -m unittest tests.test_server && python3 -m ev.check_page` | `OK`; `Every page check passed.` |
| 6 | `ev/driver.py`, `tests/test_driver.py` | `python3 -m unittest tests.test_driver`; then one real call: a haiku session in a temp git repo that replies one word, parsed by `ClaudeCliDriver` | `OK`; `Turn.ok` true, `tokens > 0`, `session_id` set |
| 7 | `ev/floor.py`, `ev/care.py`, `ev/prompts/proxy.md`, `tests/test_floor.py`, `tests/test_care.py` | `python3 -m unittest tests.test_floor tests.test_care` | `OK` |
| 8 | `ev/runner.py`, `ev/prompts/pi.md`, `ev/prompts/intake_question.md`, `tests/test_runner.py` | `python3 -m unittest tests.test_runner` | `OK` |
| 9 | `ev/channels/*`, `ev/prompts/slack_*.md`, `tests/test_channels.py` | `python3 -m unittest tests.test_channels` | `OK` |
| 10 | `ev/cli.py`, `bin/ev`, `tests/test_cli.py` | `python3 -m unittest tests.test_cli && bin/ev doctor` (temp `EV_HOME`) | `OK`; doctor prints each check with pass or fail |
| 11 | (no new files; edits `ev/channels/slack.py`, `ev/config.py` defaults only) Slack read check: at most 3 read-only one-shot calls to learn the server key, the tool names and the tool result format. Never a send | parser unit test with the recorded format (text replaced by invented text) | `OK` |
| 12 | (no new files) End-to-end, temp `EV_HOME`, temp git repo, model haiku, spare port: init, `item add`, accept through the API, ticks until the PI raises an ask or adds a finding, one chat message answered, a compact forced with `compact_at_tokens` set low, and each D12 deny rule tried once by a PI told to try it | a written transcript of what happened in `docs/e2e_0.1.md` | every listed thing happened, or the file says which did not and why |
| 13 | `.claude-plugin/*`, `commands/*`, `skills/ev/SKILL.md`, `README.md`, `docs/claude_code_facts.md` (MOD), deletions of §1 | `claude plugin validate . --strict`; the §4 content grep | passes; grep prints nothing |
| L1 | lead, after all steps | `python3 -m unittest discover -s tests` | `OK`, count reported |
| L2 | lead | The mutation script over all refusal tests | every refusal test fails under its mutation; count reported |
| L3 | lead | `/fanout-design-review diff` and `/fanout-code-review`, report-only | report produced; findings triaged (fixed, kept with reason, deferred) |
| L4 | lead | README lets a session with no history pick up the work | README has state, how to run, how to test, gotchas |

## §4 Guardrails

- **Never post to Slack** in this build. Posting code is exercised with `FakeChannel` only. Step 11 uses read tools only and at most 3 calls. Do not write any real channel text into the repo, a test, or a report.
- **Never touch** `~/.ev`, port 8765, or anything under `SRC` (read-only). Every run uses a temp `EV_HOME` and a spare port.
- **No commit, no push** by a builder. The lead commits after L4, to a branch, and pushes only after the owner says so.
- **Money:** $0 of paid API calls. Real `claude` calls use the owner's login and model haiku; keep them to steps 6, 11 and 12.
- **Content rule (D18):** before finishing, `grep -rniE "<the names of the source project and any absolute home path>" --include="*" . --exclude-dir=.git` prints nothing, except the one README line that shows the install command.
- **Do not open** any `data/`, `data_raw/`, `data_processed/`, `demo_data/` folder anywhere.
- **DOM only** in the page: no `innerHTML`, no `insertAdjacentHTML`.
- **No third-party imports.**
- **The state-dir lock is never held while a subprocess runs.**
- Approved agent budget for `/implement` (owner, 2026-12-02, "Build it"): about 12 builder agents in sequence and about 20 review agents at the end, never more than 10 at once; $0 of paid API calls; a few haiku sessions for steps 6 and 12; at most 3 read-only Slack calls.

## §5 Build-time judgement calls: decide as noted, do not block

| Item | Decision for this build |
|---|---|
| A CLI flag or stream field differs from what the design assumes | Follow the real CLI; note it in `docs/e2e_0.1.md`; keep the `Driver` interface |
| A D12 deny rule cannot be expressed as a permission rule | Add a `PreToolUse` hook in the PI's `settings_json` that refuses the command; if that also fails, leave the action denied wholesale (deny `git push` and `gh` entirely) and report |
| The Slack tool result is not parseable in code | Ship the Slack channel with ingest and replies disabled behind a clear `doctor` message; manual `ev item add` still works; report |
| The repo has no stash or regain skill | The PI writes the hand-off with the sections named in `pi.md` |
| A ported test no longer applies | Delete it and list it in the step report |
| Page layout details | Keep the port's look; new parts use the same chips and tokens |
| `tick_seconds` | 20 |

## §6 Done looks like

1. `python3 -m unittest discover -s tests` prints `OK`, with more than 100 tests, and the mutation script shows every refusal test fails when its refusal is off.
2. `docs/e2e_0.1.md` shows one real project that went from `ev item add` to an ask on the page, an answered chat message, and a compact in the same session id.
3. `claude plugin validate . --strict` passes, and in a fresh `claude --plugin-dir .` session `/ev:status` runs.
4. The content grep of §4 prints nothing.
5. README states what is built, what is planned, and the limits of section 6 of the design in plain words.
