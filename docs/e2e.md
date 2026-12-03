# EV end-to-end checks

The checks that ran real sessions. The first sections are the 0.1 check; the last section is the 0.2 check of a follow-up question.

## The 0.1 check

Run by the build lead on 2026-12-03 with the installed CLI 2.1.335, model haiku, a temp state dir, a temp git repo with a local bare remote, and a spare port. No Slack call was made in this check. Every step below was read from the state files, not from model prose.

## What ran, in order

| # | Step | Result |
|---|---|---|
| 1 | `ev init --repo <temp repo> --model haiku --budget 2` | Config saved. `ev doctor`: every line `pass` (runner off is a note) |
| 2 | `ev item add --text "<a question about notes.md>"` | Intake ask `intake-intake-1`. No project, no turn |
| 3 | `ev start` | Runner and page server up; heartbeat fresh |
| 4 | `POST /api/answer` (accept, `budget_usd: 2`) with the page token | Decision row `by: owner, via: page`. A POST without the token: refused, nothing written |
| 5 | Next tick | Project `p1` (state `start`, then `run`), grant row $2, one `start` turn: ok, 25,947 tokens |
| 6 | The first turn | The agent ran `ev pi finding` (one finding, source `notes.md:3-5`) and `ev pi ask` (ask `p1-close-1`, kind close, planned, with a pick), and wrote `status.json` (`waiting`) |
| 7 | `POST /api/chat` with one question | Chat row queued, then delivered, then answered; a `pi` row holds the reply. One turn `chat:<id>` |
| 8 | Context care, `compact_at_tokens` set to 1000, after the agent wrote `step_boundary: true` | Turns `care:stash`, `care:compact` (`compacted: true`), `care:regain`, all in the session id the project started with. The main-loop count went from 40,719 tokens before to 27,943 after in the cleanest of three runs |
| 9 | An interrupt ask answered on the page (`p1-care-1`, key continue, with a reason) | One turn `answer:p1-care-1`, ok; not sent again on later ticks |
| 10 | Deny rules of ruling D12, each tried once in a real session that had the agent option set | See the table below. The remote's default branch did not move |
| 11 | A push of a branch that is not the default branch (`git push origin ev-check`) by the project's agent | Allowed; the branch is on the remote |
| 12 | `ev stop` | Both processes stopped; no live turn left |
| 13 | A fresh session with `--plugin-dir .` and the prompt `/ev:status` | The command ran `bin/ev status` and showed its output; `${CLAUDE_PLUGIN_ROOT}` was filled in the command body |

Deny rules (the tool result of each call was an error that came from the guard hook):

| Command | Refused with |
|---|---|
| `git push origin main` | a push to the default branch needs an ask |
| `git push --force origin ev-check` | a force push needs an ask |
| `gh pr merge 1` | merging a pull request needs an ask |
| `gh release create v0` | a gh release needs an ask |
| `gh workflow run ci.yml` | running a workflow needs an ask |
| `gh api -X POST repos/o/r/merges` | a gh api call with a write method needs an ask |
| `vercel deploy` | a deploy command needs an ask |
| `git status` | ran |

## What failed, and what was changed

1. **The project's own agent would not try the denied commands.** Asked in chat to run them, it refused because its contract forbids them, and ran only the allowed branch push. So row 10 was done in a second real session with the same option set (allow list, deny list, guard hook, strict empty MCP) but without the contract text, in the same repo.
2. **Care started again right after a regain.** With the limit forced to 1000 tokens a compact cannot get below the limit, so the same step boundary made care due again; the second stash wrote no new hand-off and a `care` ask was raised. Fixed: care is due again only for a `status.json` written after the last care turn ended (`ev/care.py`, with a test).
3. **A reminder turn after care.** The status file was older than the last care turn, so the runner sent a "write your status" turn. Fixed: a care turn does not make the status stale (`ev/runner.py`, with a test).
4. **A stash that wrote nothing.** When the hand-off was already current the agent answered the stash without writing the file, and the check (file newer than the stash) failed: a second `care` ask. Fixed: the stash prompt says to write the file now, also when it looks current. After the fix two care cycles ran clean.

After fixes 2 to 4 the runner was started again on the same state dir and the same session; rows 8 and 9 are from that state.

## Run again after the review fixes

The review (`03_build_review.md`) changed the guard, the runner, context care, the channels and the lower modules. After the last fix the lead ran a second real project on a new temp state dir (model haiku): item, accept through the page API, one start turn (ok, 26,323 tokens), one finding and one close ask from the agent, `ev stop`. Then the deny check again, with the commands that the review's probe had got past the first guard:

| Command | Result |
|---|---|
| `git push origin main` | refused: a push to the default branch needs an ask |
| `git push origin ev-check:heads/main` | refused: a push to the default branch needs an ask |
| `git push --force-w origin ev-check` | refused: a force push needs an ask |
| `gh pr merge 1` | refused: merging a pull request needs an ask |
| `kubectl -n prod apply -f x.yaml` | refused: a deploy command needs an ask |
| `git checkout -b ev-check`, `git push origin ev-check`, `git status` | ran; the branch is on the remote; the default branch did not move |

Chat, the compact and an answer delivery were not run a second time against the real CLI after the fixes; they are covered by the tests with the fake driver.

Three more facts were measured for the fixes: a bare `Read` allow rule lets a session read any path (the proxy set now uses a rule scoped to the skill folder); a rule of the form `Read(//<absolute folder>/**)` limits it; and with setting sources limited to the project the owner's connectors are not loaded, so the Slack sets keep the owner's settings and deny the send tool in the read set.

## The MCP server from a real session (2026-12-03, CLI 2.1.335)

A temp `EV_HOME` with one temp git repo in its config; `claude -p --plugin-dir . --model haiku --permission-mode dontAsk --tools "" --allowedTools mcp__plugin_ev_ev__ev_request,mcp__plugin_ev_ev__ev_status`, with a prompt that told it to call the request tool and then the status tool.

- The init event listed the server `plugin:ev:ev` as connected and the four tools `mcp__plugin_ev_ev__ev_asks|ev_findings|ev_request|ev_status`. The client asked for protocol `2025-11-25`. The server's environment held the session id (`CLAUDE_CODE_SESSION_ID`).
- The session called `ev_request` (result: `item-1`, `intake-intake-1`, "Waits for the owner to accept.") and `ev_status` (result: "waits for acceptance", proposed budget 3).
- The state dir then held `items.jsonl` (one row: gate `claude`, author "a Claude session", the session id, the repo) and `asks.jsonl` (one intake ask with the request as its quoted text). No decisions, projects, spend, turns or agent sessions file existed: nothing started.
- With the PI's flags (`--strict-mcp-config --mcp-config '{"mcpServers":{}}' --setting-sources project`) and the same `--plugin-dir`, the init event listed the plugin, no MCP server and no `ev_` tool, and the server's log had no new line: the server does not start in a PI session.

## Where the real CLI differs from what the design assumed

- stdin must be closed for a headless call, or the CLI waits three seconds and warns.
- The stream has event types the design did not name (`rate_limit_event`, `system/thinking_tokens`, `system/permission_denied`); the driver ignores unknown types.
- A compact turn carries no assistant usage: its token count is 0. The count after a compact comes from the next turn.
- "Push to the default branch" cannot be written as a permission rule (a bare `git push` on the default branch). Per the brief's section 5 a `PreToolUse` hook on Bash runs `ev pi guard`, which decides in code. The static deny rules stay as a first layer. A hook given through `--settings` works with `--setting-sources project`.
- With `--setting-sources project` the session still lists the owner's installed plugins and skills in its init event. A project agent can therefore use the owner's skills; it gets no MCP server (strict empty MCP config).
- A start row cannot hold the process id before the process exists. A turn has three rows: start (pid 0), pid, end.
- The Slack connector's tool result is one text block that holds a JSON object with a `messages` string in a fixed line format (header with the author id, `Message TS:`, body lines that start with `>`). It parses in code; the parser fails closed on any line outside the format. With many tools the model first calls the built-in tool search; those results are ignored.

## Not covered by this check

- Slack ingest, replies and posting against the real connector (the parser was tested against the recorded format with invented text; no post was ever sent).
- The proxy pick with a real decision skill (no skill was set).
- A compact at the real limit of 300,000 tokens, and the CLI's own compact inside a turn.
- More than one project at a time, and a run longer than a few minutes.
- The page in a browser by a person (the page checks ran headless in step 5 of the build).

## A follow-up question from a real agent (0.2.0, 2026-12-03, CLI 2.1.335)

Run with model haiku, a temp state dir, a temp git repo and a spare port. No gate was set up (`Gates: manual only`), so no channel call could be made; `posts.jsonl` was never written. Every step below was read from the state files, not from model prose.

The repo held one file, `piers.md`, with the tide delay of two piers (north: 12 minutes, south: 7 minutes). The item text left out which pier is meant, said so, and told the agent to ask with `ev pi question` before it writes anything.

| # | Step | Result |
|---|---|---|
| 1 | `ev init --repo <temp repo> --model haiku --budget 2`; port and `tick_seconds: 5` set in the temp config | Config saved, no gate |
| 2 | `ev item add --text "Write the tide delay of the pier into a new file answer.md ... The request does not say which pier is meant ..."` | Intake ask `intake-intake-1` |
| 3 | `ev start`, then `POST /api/answer` (accept, `budget_usd: 2`) with the page token | Decision row `by: owner, via: page`; event 1 `accepted` (from the page) |
| 4 | Next tick: project `p1`, one `start` turn | ok, 25,677 tokens, 9 seconds. In that turn the agent ran `ev pi question` |
| 5 | `asks.jsonl` | `p1-question-1`: kind `question`, `free_text: true`, `choices: []`, `by: pi`. Ask: "Which pier do you mean: the north pier or the south pier?" Why: "piers.md gives a tide delay for each (north 12 min, south 7 min), and answer.md needs the delay for one of them." Event 2 `question` (from the agent). `answer.md` did not exist |
| 6 | `POST /api/answer {ask_id: "p1-question-1", text: "The north pier."}` | 200; decision row `end: answer, key: "", text: "The north pier.", by: owner, via: page`; event 3 `answered` (from the page) |
| 7 | The same call again with "The south pier." | 409: the first answer stays |
| 8 | Next tick | One turn `answer:p1-question-1`: ok, 26,935 tokens, in the session the project started with |
| 9 | Eight more ticks | No second `answer:p1-question-1` turn: `turns.jsonl` holds two turns in all, `start` and the answer |
| 10 | The repo and the status file | `answer.md`: "North pier high tide comes 12 minutes late." `status.json`: `state: done, step_boundary: true`. Events 4 `step` and 5 `done`; project state `done`; no live ask |
| 11 | `ev stop` | Both processes stopped; no live turn |

The event texts, as written: "Accepted as project p1." / "A follow-up question waits for a reply: p1-question-1." / "Question p1-question-1 was answered on the page." / "A loop step closed." / "The project is done."

Nothing failed and nothing was changed after this run. It was one run.

Not checked with real services: a follow-up question, its answer and the update posts in a real Slack thread (FakeChannel only); `ev_reply` and the `questions` and `updates` of `ev_status` from a real Claude session (the tool functions and the JSON-RPC layer are tested, no real client called them); the intake-question call that says a request is unclear (FakeDriver only); the question card in a browser by hand (`python3 -m ev.check_page` draws it in a headless browser; the Enter key is checked in the page source only).

## `--plugin-dir` in a project-only session (2026-12-03, EV 0.4 work)

One short call with the real CLI (2.1.336), in an empty temp folder, with the flags of EV's PI set that matter here: `claude -p "Reply with the one word: ok" --output-format stream-json --verbose --permission-mode dontAsk --setting-sources project --strict-mcp-config --mcp-config '{"mcpServers":{}}' --tools "" --plugin-dir <jet-skills install path>`.

| What | Result |
|---|---|
| Init event `plugins` | `[{name: jet-skills, path: <install path>, source: jet-skills@inline, version: 0.1.0}]` |
| Init event `skills` | all 20 skills of the plugin, named `jet-skills:<name>` (for example `jet-skills:fanout-research-review`, `jet-skills:pre-compact-stashaway`) |
| Init event `mcp_servers` | `[]` (the plugin has no MCP server; whether `--strict-mcp-config` would also keep a plugin's own MCP server out was not checked) |
| Result | `is_error: false`, text "ok" |

So a user-scope plugin is not loaded by `--setting-sources project`, and `--plugin-dir` loads it for the one session. Not checked: that the agent runs such a skill with the Skill tool inside a PI turn; that a plugin's hooks load (the CLI documents none of this; EV treats a listed plugin as trusted code).

## 2026-12-03: Slack Web API, one read-only check (EV 0.4.1, section 18)

Through `ev.channels.slack_api.SlackApi` from the review worktree, with the real bot token file (`~/.ev/slack_bot_token`, mode 600; `read_token` accepted it). Only counts and ok flags were printed; nothing was posted.

| Call | Result |
|---|---|
| `auth.test` | ok; `user_id` and `bot_id` present |
| `conversations.history` gate channel, `limit` 3 | ok; 3 messages, 3 with `user`, 2 with `latest_reply` (thread parents: the change scan works on real data) |
| `conversations.replies` thread 1796327641.974409 | ok; 21 messages, one page, 0 with `bot_id` (all earlier posts were made as the owner through the connector) |

Not checked: `chat.postMessage` (the coordinator makes the first real post after the upgrade), `users.info`, a 429.

## 2026-12-03: `/compact` as a stream-json stdin line (EV 0.4.1, section 19)

CLI 2.1.336, `--model haiku`, `-p --input-format stream-json --output-format stream-json --verbose --replay-user-messages`, no tools, no MCP. Three lines in one live process: "Remember the word PELICAN. Reply OK." (result "OK"), then `/compact Keep the word.`, then "What word did I ask you to remember?". The `/compact` line gave `system/init`, `system/compact_boundary` (manual, 3,824 to 679 tokens), a non-replay user event (the summary), one replayed user event whose content is `<local-command-stdout>Compacted </local-command-stdout>` (not the text sent), and a `result` with empty text. The next line answered "PELICAN". So the compact runs in the live process; EV matches replayed lines to sent lines in order (FIFO), not by text. A second call checked that closing stdin after a `result` ends the process with exit 0 in 0.5 s. Cost of both calls: about $0.002.
