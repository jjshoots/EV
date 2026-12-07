# Build review ledger — EV 0.4.4 "owner control"

v1 (2026-12-08). Build of `02_build_brief.md` v2 on branch `ev-044`.

## Gates (run by the lead after the last fix)

| gate | value |
|---|---|
| `python3 -m unittest discover -s tests` | `Ran 1198 tests`, `OK` (baseline after the merge: 1070) |
| `python3 tests/mutate.py` | `815 mutations over 738 refusal tests: 815 killed, 0 problems.` (baseline 734) |
| Spike S0 on real Slack | tables render; see `03_spike_s0.md` |
| Bot scopes (`auth.test` header) | `files:read`, `files:write` present |

## How the review ran (deviation from the brief)

The brief names `/fanout-design-review` and `/fanout-code-review`. To keep agents under 20 for the
session, two Opus judges ran in their place: one invariants judge that wrote and ran probes
(`scratchpad/probes/p1..p6`, not kept in the repo), one code judge with five lenses (between
builders, lock and I/O, dead code, prompt vs code, fail closed). No refute pass: 7 of 15 findings
were reproduced by a probe; the lead accepted the other 8 from their code anchors.

## Fixed (all in this build)

| # | finding | fix |
|---|---|---|
| A | A PI ask with choice key `stop` / `close_project`: the owner's answer vanished | `asks` refuses those keys on a non-runner ask; the skip applies to runner asks only |
| B | An old in-flight turn raised a close ask after a restart | `ask_close_if_done` skips a turn that started before `restarted_at` |
| C | An owner's `.html` file was reported as "missing scope" | `mimetype` / `filetype` carried on `Reply.files` |
| D | A refused `restart` word posted nothing | one post "Not restarted: <reason>" |
| E | The bot token followed a redirect to another host | redirect handler uses `_slack_url` |
| F | Two restarts in one second shared an event ref | ref gains a counter |
| G | `` `close` `` copied from EV's own post was not a word | one pair of marks around the word is accepted |
| H | The project stalled when the owner answered a close ask in free words | a fresh non-`done` status withdraws the runner close ask |
| I | Lines after `close` / `stop` were dropped; files of a close message were downloaded | reason kept as an answered owner chat row; no download for close/stop |
| J | Talk guard allowed `Agent` with any parameters | background and isolation refused |
| K, L | Prompt and code disagreed (scope order; table rows; blocked folders) | texts aligned |
| M | "Reply `close`" shown on gates that read no owner words | page link there |
| N | Two definitions of the close key; a one-line wrapper | one `items.CLOSE_KEY`; wrapper removed |
| O | One vacuous test, two guards with no test | tests fixed and added |

## Kept with reason

| item | why |
|---|---|
| `runner._with_now` table branch | its output differs from `_signed_body` alone (cut length) |
| `Agent` in `guard.TALK_TOOLS` | `test_review_c` requires the guard and driver lists to be equal |

## Deferred / known limits

| item | note |
|---|---|
| A local agent can reach the page token and answer as the owner | threat model = mistaken agent; hardening pass later |
| Does the PreToolUse hook run for the scout subagent's tool calls? | not shown; the scout is limited by its tool list either way |
| Page: restart button, table rendering (G13) | not asked |
| File caps (20 MB, 10 per message), `files/` folder, owner + collaborators only | the lead's defaults, **not owner-approved** |
| Live check of owner words, restart, scope pass and files on real Slack | not run in the build; first real project is the check |
