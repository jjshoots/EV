# Build brief — EV 0.4.4 "owner control"

v2 (2026-12-08) — step 6b (files, design 3.5) added; step 4 also owns `ev/driver.py` (talk tools) and loads `scope.md`; gate commands grep the summary lines; `N0` = 1070, mutations 734.
v1 (2026-12-08) — first brief, from `00_design.md` v2.

For a session with no history of the design talk. Read `00_design.md` (the why and the contracts
C1–C7, R1–R8, T1–T8, S1–S6) and `01_design_review.md` (settled points) first. This brief is the
what and the how. Repo: `/Users/jet/Projects/EV` (GitHub `jjshoots/EV`). EV is plain Python,
stdlib only, tests are `unittest`. The eluve-py2 `libs/` conventions do not apply here.

## §0 Rulings you must not re-litigate

| # | ruling (owner, 2026-12-08) | consequence in code |
|---|---|---|
| R1 | The agent asks; only the owner's answer closes. | status `done` raises a runner ask; `_plan` closes only on `by=owner` end rows |
| R2 | Restart by the Slack word `restart` or `ev restart <project>`; same id, thread, findings, session. | `items.restart()`, owner word in `_decide`, new CLI command |
| R3 | Any Markdown table an agent writes becomes a Slack table. | `markdown` block in `SlackViaApi._post`; the "no tables" prompt line of p5 is removed |
| R4 | Merge `p7-rulings-main` and `p5-readable-text` into `main` first. | step 0 |
| R5 | Unknowns are cleared with the owner early, scoped by a subagent. | scope pass |
| R6 | A thread close is the exact word `close` (or `stop`), handled by code. Free words do not close. | owner words in `_decide`; `ev pi answer` refuses closing keys |
| R7 | The scope pass runs before the go and the budget, in the talk. | `talk.md`, talk guard allows `Agent` |
| R8 | One test post in a throwaway thread of the gate channel is allowed (spike S0). | step 1 |
| — | Threat model: a mistaken agent, not a hostile one. The page token stays reachable by a local agent. | no work on `server.py` |
| — | Owner standing rules: Opus for build and review agents; the lead orchestrates and does not edit; fan-outs under 20 agents; one PR for the whole release. | `/implement` staffing |

## §1 Files you will touch — read these first, in full

Line counts are on 0.4.3 (`/Users/jet/Projects/EV-p7`); they change a little after the step-0 merge.

| file | lines | mark |
|---|---|---|
| `ev/runner.py` | 1514 | MOD |
| `ev/items.py` | 911 | MOD |
| `ev/cli.py` | 1164 | MOD |
| `ev/channels/base.py` | 391 | MOD |
| `ev/channels/slack_api.py` | 395 | MOD |
| `ev/asks.py` | 381 | MOD |
| `ev/checkpoint.py` | 269 | MOD |
| `ev/guard.py` | 921 | MOD |
| `ev/prompts/pi.md` | 91 | MOD |
| `ev/prompts/talk.md` | 44 | MOD |
| `ev/prompts/desk.md` | 31 | MOD |
| `ev/prompts/scope.md` | — | NEW |
| `tests/test_owner_words.py` | — | NEW |
| `tests/test_restart.py` | — | NEW |
| `tests/test_runner.py` (736), `test_live.py` (379), `test_cli.py` (547), `test_slack_api.py` (356), `test_channels.py` (589), `test_talk.py` (600), `test_guard.py` (444), `test_checkpoint.py`, `tests/mutations.json` | | MOD |
| `.claude-plugin/plugin.json`, `README.md` (162), `docs/00_design.md` | | MOD (version, docs) |
| `ev/rows.py` (319), `ev/channels/slack.py`, `ev/care.py`, `ev/driver.py`, `docs/claude_code_facts.md` | | READ |

**Baseline commands ($0), before any edit, after step 0:**

| command | expected |
|---|---|
| `git -C /Users/jet/Projects/EV status --short` | only `?? expts/` |
| `cd <worktree> && python3 -m unittest discover -s tests 2>&1 \| tail -3` | `OK`; record the test count as `N0` (1065 on 0.4.3 before the p5 merge) |
| `python3 tests/mutate.py 2>&1 \| tail -3` (read `tests/mutate.py` for its real flags first) | every mutation killed; record the count |

## §2 Exact specifications

### `ev/items.py`

```python
def close_project(project: str, kind: str, ref: str) -> None:
    # Body moved from runner.close (runner.py:990): event (keyed by ref), state row, withdraw live asks by=runner.
    # kind in ("done", "stopped"). Assumes the caller already proved the owner act (C1).

def restart(project: str, text: str, via: str, ref: str = "") -> tuple[int, dict]:
    # 409 when state not in CLOSED, or when config.resolve_repo fails for the row's repo
    # (an empty repo: resolve from the item's repo, as accept() does at items.py:259-293).
    # Under rows.locked(): row = state "start", repo, error "", restarted_at = rows.now();
    # withdraw live asks of the project (by="runner", reason "The project restarted.");
    # add_event(kind "restarted", text "The owner restarted the project.", ref f"restart:{id}:{restarted_at}");
    # add_chat(project, "owner", text or "The owner restarted the project.", via=via, ref=ref).
    # Returns (200, row).
```

- `EVENT_KINDS` += `"restarted"`.
- Finding text cap: 600 as today; 1500 when the text holds a table (a line that starts with `|`
  followed by a delimiter line `|---`). One helper `_has_table(text) -> bool`, used here and in
  `runner.close_post`.
- `now_state()` needs no change if it reads the state; check it and add a test.

### `ev/runner.py`

- `close()` (`:990`) becomes a one-line call to `items.close_project`. Keep the name: tests call it.
- `_plan` (`:859`), in this order:
  1. Stop/close scan (`:873-877`): for an ended ask of the project with `end == "answer"`,
     `end.get("by") == "owner"`, dated at or after `row.get("restarted_at", "")`: runner ask with
     key `stop` → `close(project, "stopped", f"close:{ask['id']}")`; kind `close`, `by == "runner"`,
     key `close_project` → `close(project, "done", f"close:{ask['id']}")`.
  2. Answer loop (`:897-916`): also skip end rows dated before `restarted_at`, and skip the keys
     `stop` and `close_project` whatever their `by` (an agent-recorded one is refused at the CLI, so
     this is defence only).
  3. Status check (`:934-938`): a status whose `_mtime` is before `restarted_at` is not fresh.
     `fresh and state == "done"` → `asks.ensure`-style raise (same call pattern as `_stopped`,
     `:466`) of a runner ask: kind `close`, ask `f"Project {project}: the agent says the work is
     finished. Close it?"`, why_now from the status `next` line, choices
     `[{"key": "close_project", "text": "Close the project.", "consequence": "The project is done. You can restart it later.", "usd": 0},
       {"key": "continue", "text": "Keep it open.", "consequence": "The agent goes on; say what is next in the thread.", "usd": 0}]`.
     Then `return None`. While that ask is live: no `continue` / `remind` turn (C5).
- `close_if_done` (`:1007`) → rename `ask_close_if_done`; it raises the same ask right after a
  turn, closes nothing, returns bool. Update the three call sites (`_send_job :683` and the live
  path; grep `close_if_done`).
- `_open_threads` (`:266`): delete the two lines that skip state `done` (`:276-277`).
- `_event_post` (`:1128`): kind `restarted` → the event text. The ask post of the runner close ask
  must end with: ``Reply `close` to close it, or say what to do next.``
- `close_post` (`:1099`): a finding with `_has_table`: its claim line (first line) in the list, the
  table after a blank line under the list, then `(sure: x)`. Room logic unchanged, counted with
  the blank lines.
- Cut sites `:1177` and `:1299`: `channels_module.base.cut_lines(body, MAX_POST - NOW_ROOM)`; when
  the cut body's last line starts with `|`, join the "Now:" line with `"\n\n"`.
- `first_prompt` (`:513`): when the row has no `talk_session_id`, add the scope order (S5): run one
  background subagent with the text of `ev/prompts/scope.md`, then one
  `ev pi question --scope --ask "<numbered list>" --why "<what the answers change>"`, then status
  `waiting`.

### `ev/channels/base.py`

```python
OWNER_WORDS = ("close", "stop", "restart")

def owner_word(text: str) -> tuple[str, str]:
    # ("close", rest) when the first line, stripped, lower-cased, minus one trailing "." or "!", is an
    # OWNER_WORD; else ("", text). rest = the lines after the first, stripped.

def cut_lines(text: str, room: int) -> str:
    # text when it fits; else the longest prefix that ends at a line end and fits in room;
    # a single line longer than room is cut at room (today's behaviour).
```

- `Channel` gets a class attribute `owner_words = False`; `SlackViaApi` sets `True` (it reads with
  the bot token and drops bot messages, `slack_api.py:212-216`). `SlackViaClaude`, `FakeChannel`:
  `False`; tests set it on the fake.
- `_decide` (`:301`), before the desk branch: when `owner` and `channel.owner_words` and `project`
  is not None and `owner_word(reply.text)[0]`:
  - `close` / `stop` and state in `("start", "run")` → `_reply_event(...)`, then
    `items.close_project(project_id, "done" | "stopped", f"word:{reply.ref}")`; outcome `"word"`.
  - `restart` and state in `items.CLOSED` → `items.restart(project_id, rest, channel.name,
    str(reply.ref))`; a 409 → post nothing, log, outcome `"word"`.
  - any other state (a `close` on a closed project, a `restart` on a running one, a talk project):
    fall through to today's routing; the agent or desk answers.
  - `handle_reply`'s docstring and its return values gain `"word"`; the runner's reply loop treats
    it like `"chat"`.
- `post()` (`:152`): `sent = cut_lines(body, MAX_POST)`; the signature is joined with `"\n\n"` when
  the last body line starts with `|`.

### `ev/channels/slack_api.py`

- `_post` (`:339`): payload = today's fields + `"blocks": [{"type": "markdown", "text": <body per
  the S0 escape rule>}]`. `text` stays `escape(mrkdwn(text))` (p5). On `SlackError` whose code
  starts with `invalid_blocks` or equals `msg_blocks_too_long`: log, send once more without
  `blocks`, return that result. Any other error: as today.
- Check how `SlackError` exposes Slack's `error` string (`slack_api.py:117-153`); add a field if it
  only has a message.

### `ev/asks.py`, `ev/cli.py`

- `asks`: a `question` ask may carry `scope: true`; then the text cap is `MAX_SCOPE_ASK = 2500`
  and at most one live scope question per project (it does not count against
  `MAX_LIVE_QUESTIONS`).
- `cli`: `ev pi question --scope` sets the flag. `ev pi answer`: refuse `--key stop` on a runner
  ask and `--key close_project`, text: ``only the owner closes: they type `close` or `stop` in the
  thread, or answer on the page. Tell them so.``
- `cli`: `ev restart <project> [--text "<what is next>"]` → `items.restart(project, text, "cli")`,
  prints the row's state or the 409 reason. `cmd_restart` and `cmd_ask_withdraw` (`:547`) start with
  a refusal when `EV_TOKEN` or `EV_DESK_TOKEN` is set: "only the owner runs this command".
- `cli`: the finding length check uses the `items` rule.
- `ev pi` command list in `pi.md:88` is unchanged (`question` is already on it).

### `ev/checkpoint.py`, `ev/guard.py`

- `checkpoint.due` (`:54`): the runner exclusion does not apply to kind `close` with a
  `close_project` choice.
- `guard.hook` (`:753`): with `talk`, the tool `Agent` (and `Task`, if that is the name the CLI
  sends; see `docs/claude_code_facts.md`) is allowed. Everything else as today.

### Prompts

- `talk.md` "Your first reply": before the reply, start one background subagent with the text of
  `ev/prompts/scope.md` plus the request; when it returns, write the reply. New item 4: "The scope
  list: every unknown that only the owner can answer, numbered, one line each, with your default.
  Then the assumptions you made yourself. A table is fine." Item 5: ask the owner to answer, or to
  say go (a go with no answers accepts the defaults). Replace "run no fan-out before the start"
  with "run only the one scope subagent before the start".
- `scope.md` (NEW, ≤ 25 lines): read-only; read the request and the repo; return only the table of
  S2; ≤ 15 rows; a row "answered by repo" must cite `path:lines`; no plan, no advice.
- `pi.md` "Close": "You cannot close the project. When the work is finished, write status `done`
  and end the turn: EV asks the owner. When the owner says in free words to wrap up, finish, write
  `done`, and say that they close it by typing `close`. EV refuses a close or stop answer from you."
  Remove `close` from the example's project-close reading: keep the round-close example but rename
  its key `close` → `end_round`.
- `pi.md` "Ask a follow-up question": add "After the scope answers (the talk before the start, or
  your scope question), decide open points yourself and record each with `ev pi note`. Ask only for
  a budget, a close, an act that is irreversible or touches something outside the repo, or a fact
  the scope pass could not have known."
- `pi.md`, `desk.md`: remove p5's "no tables"; add "A Markdown table is fine for results (at most
  8 columns); put a blank line before and after it."
- `desk.md`: "The owner closes with the word `close` and restarts with `restart`, typed alone on
  the first line; you never do either."

### Tests (synthetic fixtures; each new refusal test gets a row in `tests/mutations.json`)

- `test_owner_words.py`: exact word closes (`close` → done, `stop` → stopped); case and trailing
  `.`; "close it please" does not; "restart? what would it cost" does not; a collaborator's `close`
  does not; a non-owner's does not; `owner_words = False` gate does not; `restart` on a done and on
  a stopped project; rest lines become the chat text; `restart` on a running project falls through.
- `test_restart.py`: R1 409s; row fields kept (R2); live asks withdrawn; event ref unique across
  two restarts; an old `by=owner` stop answer does not re-close (R3); an old status `done` raises
  no ask; the first turn is the chat turn; an error-stopped project gets its repo and a start turn;
  a second close after a restart writes a second event and post (R6); `ev restart` refused with
  `EV_TOKEN` set; `ev ask withdraw` refused with `EV_TOKEN` set.
- `test_runner.py` / `test_live.py`: status `done` raises one close ask and closes nothing; a
  second tick raises no second ask; `by=owner` `close_project` closes; a `by=agent` one does not;
  `continue` is delivered to the PI; no remind turn while the ask is live; a PI round-close ask
  with key `end_round` or `close` closes nothing; done threads are in `_open_threads`.
- `test_cli.py`: `ev pi answer` refuses the two closing keys; `--scope` cap and one-live rule.
- `test_slack_api.py`: payload has the block and the fallback text; an `invalid_blocks` error leads
  to one text-only send; another error does not resend.
- `test_channels.py`: `cut_lines` cases; blank line before the signature after a table row.
- `test_runner.py`: `close_post` with a table finding; cut sites end at a line.
- `test_talk.py`, `test_guard.py`: the talk guard allows `Agent`, still refuses Write/Bash; the
  first-turn prompt has the scope order only when no talk happened.
- `test_checkpoint.py`: the runner close ask is due for review.

## §3 Build order and gates

| step | files owned | command | expected value |
|---|---|---|---|
| 0 merge | none of §1 (git only): new worktree `/Users/jet/Projects/EV-044` on branch `ev-044` from `main`; merge `p7-rulings-main`, then `p5-readable-text`; resolve the 6 conflicts (keep p7 code, p5 text) | `python3 -m unittest discover -s tests 2>&1 \| tail -3` | `OK`; count recorded as `N0` |
| 1 spike S0 | none (a scratch script outside the repo; result written to `expts/e261208_owner_control/docs/03_spike_s0.md`) | one `chat.postMessage` with the bot token to a new throwaway thread in the gate channel | tables render: yes/no; two tables: yes/no; the escape rule; **if no → stop, return to the owner** |
| 2 close + restart core | `ev/items.py`, `ev/runner.py`, `ev/checkpoint.py`, `tests/test_restart.py`, `tests/test_runner.py`, `tests/test_live.py`, `tests/test_checkpoint.py` | `python3 -m unittest tests.test_restart tests.test_runner tests.test_live tests.test_checkpoint 2>&1 \| tail -1` | `OK` |
| 3 owner words + posts | `ev/channels/base.py`, `ev/channels/slack_api.py`, `tests/test_owner_words.py`, `tests/test_channels.py`, `tests/test_slack_api.py` | `python3 -m unittest tests.test_owner_words tests.test_channels tests.test_slack_api 2>&1 \| tail -1` | `OK` |
| 4 CLI + asks + guard | `ev/cli.py`, `ev/asks.py`, `ev/guard.py`, `tests/test_cli.py`, `tests/test_guard.py`, `tests/test_talk.py` | `python3 -m unittest tests.test_cli tests.test_guard tests.test_talk tests.test_asks 2>&1 \| tail -1` | `OK` |
| 5 prompts | `ev/prompts/pi.md`, `ev/prompts/talk.md`, `ev/prompts/desk.md`, `ev/prompts/scope.md` | `grep -c "no tables" ev/prompts/*.md` ; `python3 -m unittest tests.test_care_skills tests.test_talk 2>&1 \| tail -1` | `0` for every file ; `OK` |
| 6b files (design 3.5 F1–F8; after steps 3 and 4) | `ev/channels/slack_api.py`, `ev/channels/base.py`, `ev/items.py`, `ev/cli.py`, `ev/runner.py`, `ev/paths.py`, `ev/prompts/pi.md`, `ev/prompts/desk.md`, `tests/test_files.py` | `python3 -m unittest tests.test_files 2>&1 \| grep -E "^(Ran\|OK\|FAILED)"` | `OK` |
| 6 mutations + version + docs | `tests/mutations.json`, `.claude-plugin/plugin.json`, `README.md`, `docs/00_design.md` | `python3 -m unittest discover -s tests 2>&1 \| tail -3` ; the mutation run | `OK`, count > `N0` ; every mutation killed |
| 7 lead: review | — | `/fanout-design-review diff` and `/fanout-code-review` (the `jet-skills:` variants, report-only) | reports produced; findings triaged into fixed / kept-with-reason / deferred |
| 8 lead: live check | — | `<new>/bin/ev doctor`; then in one test project: type `close`, then `restart`, then ask for a table | doctor OK; the project closes, restarts, the table renders |
| 9 lead: README | `expts/e261208_owner_control/README.md` | `/distill-readme` | README written |

Steps 2 and 3 share the seam `items.close_project` / `items.restart`: step 2 lands first; step 3
starts after it. Steps 4 and 5 can run in parallel with step 3. EV has no formatter config; there
is no format gate.

## §4 Guardrails

- **Do not restart the live runner during the build.** `ev stop` ends live PI turns. The ship flow
  (version bump, push, `claude plugin marketplace update ev-market`, `claude plugin update
  ev@ev-market`, `<old>/bin/ev stop`, `<new>/bin/ev doctor`, `<new>/bin/ev start`) runs only after
  the owner says so.
- **Slack:** the only real Slack call in the build is the one S0 post (R8). Tests use `FakeChannel`
  and the `api` seam; they never reach Slack.
- **Never edit `~/.ev/*`** (the live state) from the build. Tests set `EV_HOME` to a temp dir.
- **Git:** work in the worktree `/Users/jet/Projects/EV-044`; do not push `main`; one PR for the
  release; do not delete the other worktrees or branches.
- `/Users/jet/Projects/EV` sits on `p5-readable-text` with untracked `expts/`; leave it as it is.
- No cache keys exist. Rows are append-only: never rewrite a row file in a migration.
- Slack thread text may hold patient data (owner ruling 2026-12-03); the S0 post holds none.
- **Agent budget approved by the owner: see the last line of this section.** Projected: 5 Opus
  builders (steps 2–6, one at a time or two in parallel), 1 Sonnet for step 0, about 12 review
  agents in step 7. Under 20 in total.
- Approved figure: owner go 2026-12-08, mid-session: "When you're done, push an merge, then
  deploy, and restart EV". That covers the build, the push, the merge to `main`, the plugin update
  and the runner restart (live PI turns end). Agents: under 20, Opus builders.

## §5 Build-time judgement calls — decide as noted, do not block

| item | decision for this build |
|---|---|
| Does the PreToolUse hook fire for a subagent's tool calls under `claude -p`? | Check `docs/claude_code_facts.md` and one fake-driver test. If it cannot be shown, give the scout the tool list in its prompt and state the limit in the README; do not block. |
| The tool name for subagents (`Agent` vs `Task`) | Allow both in the talk guard. |
| `close` typed on a `talk` project | Falls through to the talk agent (a drop is `ev pi answer --key drop`, unchanged). |
| `stop` word vs the `stop` choice on a runner ask | Both close as `stopped`; the word needs no live ask. |
| A `continue` answer recorded by the PI from the thread | Allowed (not a closing key). |
| Old running projects whose PI prompt predates 0.4.4 | The appended system prompt is re-read each turn (check `driver.py`); if it is not, the first post-upgrade prompt carries one line: "You can no longer close the project; see your contract." |
| Queued chat of a long-stopped project is delivered at a restart | Accept; the restart text comes last in the batch. |
| Finding table cap (1500) too small in practice | Keep; the PI can post a longer table as a reply. Revisit with data. |
| Does `question_post` cut a 2500-char scope question? | Read `runner.py` `question_post`; if it cuts below 2500, use `cut_lines` there too. |
| Page shows the runner close ask | It is a normal ask with two choices; no web change. Add one test in `test_server.py` if the page lists choice keys. |

## §6 Done looks like

1. `python3 -m unittest discover -s tests` is `OK` with more than `N0` tests, and every mutation in
   `tests/mutations.json` is killed.
2. In a test: a PI status `done` leaves the project in `run` with one live close ask; only a
   `by=owner` answer or the owner word `close` moves it to `done`; `ev pi answer --key
   close_project` is refused.
3. In a test: `items.restart` on a `done` project returns `(200, row)` with the same `session_id`
   and `thread`, state `start`, and the next plan is the chat turn; an old stop answer does not
   re-close it.
4. `docs/03_spike_s0.md` records the real Slack result, and a table written by an agent renders as
   a table in the live check (step 8).
5. `ev/prompts/talk.md` orders the scope pass before the go; `expts/e261208_owner_control/README.md`
   and the memory file `ev-research-runner.md` name the shipped state.
