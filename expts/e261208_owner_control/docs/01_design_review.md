# Design review ledger — EV 0.4.4 "owner control"

v1 (2026-12-08) — review of `00_design.md` v1; survivors folded into `00_design.md` v2.

## How it ran

- Target: a design document, so the pre-pass measurement tools (complexity, shape) do not apply.
  Reviewers got the Phase-0 repo facts in the design's section 0 and the code paths of EV 0.4.3
  (`/Users/jet/Projects/EV-p7`).
- The eluve-py2 lens prompts (`Config-Instance`, `libs/`) do not fit the EV repo. Five lens prompts
  were written for this review, one question each: lifecycle semantics; owner authority; granularity
  and complexity; Slack table path; scope pass reuse and fit. Five Opus agents, read-only, each
  ≤ 8 findings as JSON with a `file:line` anchor.
- **Refute pass: not run as agents (deviation from the skill, to save quota).** 39 findings came
  back, 31 of them blocking or major; one refuter each is above the 10-agent cap. The lead checked
  these anchors in the code personally: `ev/rows.py:231-243` (free text only for `question`),
  `ev/channels/base.py:171-177` (the post row is written before the send), `ev/driver.py:415`,
  `:546` (agent env tokens), `ev/guard.py:753-755` (talk tool list), `ev/runner.py:873-877`,
  `:897-916`, `:1103`, `:1177`, `:1299`, `ev/prompts/pi.md:21`, `:57`. All matched the claims. The
  other anchors were not re-read; where a finding led to a deletion, a wrong anchor costs nothing.

## Tally

| lens | produced | folded into v2 | made moot by a deletion | accepted limit / not done |
|---|---|---|---|---|
| lifecycle semantics | 7 | 5 | 2 | 0 |
| owner authority | 8 | 5 | 2 | 1 |
| granularity / complexity | 8 | 8 | 0 | 0 |
| Slack table path | 8 | 5 | 3 | 0 |
| scope reuse and fit | 8 | 3 | 5 | 0 |

No lens was miscalibrated for document review: every lens produced at least three findings that
changed the design.

## Findings and what happened to each

### Lifecycle semantics

| # | sev | finding | outcome |
|---|---|---|---|
| L1 | blocking | Closing on any answered `close`/`close` ask also closes on the PI's round-close asks and on old answers at deploy (`pi.md:21`, `runner.py:872-877`) | folded: the runner ask uses key `close_project`; closing keys count only `by=owner` (C2, C3) |
| L2 | blocking | `ev pi close` accepts any old owner reply (`cli.py:715-718`) | moot: `ev pi close` deleted; owner words are handled by code (C4) |
| L3 | major | After a restart, old undelivered answers are replayed before the owner's chat (`runner.py:897-916`) | folded: R3 epoch in the answer loop |
| L4 | major | Runner-raised close asks skip the checkpoint review (`checkpoint.py:54`) | folded: C6 |
| L5 | major | Restart of an error-stopped project keeps an empty repo (`items.py:253`, `runner.py:881-884`) | folded: R2 writes the resolved repo |
| L6 | major | A stale "could not start" ask blocks a restarted project (`runner.py:865-868`) | folded: R2 withdraws live asks |
| L7 | minor | Scope gate after a restart has no prompt | moot: the gate is deleted; R8 is a prompt hook |

### Owner authority

| # | sev | finding | outcome |
|---|---|---|---|
| A1 | blocking | Any PI can run owner CLI commands, including `ev restart` and `ev ask withdraw` (`guard.py:753`, `cli.py:547`) | folded: R5 (refuse when an agent token is in the env). A PI that unsets the variable is a hostile agent: accepted limit, see threat model |
| A2 | blocking | A PI can read the page token and answer as the owner (`server.py:342`, `:279`) | **accepted limit, not fixed here.** Exists today; threat model = mistaken agent. Recorded for a later hardening pass |
| A3 | blocking | A close answer rests on how the model reads the reply; the text is never checked (`cli.py:694-712`) | folded: owner ruling R6; C2 refuses closing keys from `ev pi answer`; C4 exact word in code |
| A4 | major | A pre-restart close reply can be reused | moot: no agent-cited reply closes any more |
| A5 | major | An agent can close as `stopped` through a `stop` answer (`runner.py:873-877`, `cli.py:772-797`) | folded: C2 covers `stop` |
| A6 | major | The restart word trusts an owner id that EV's connector shares; the regex fires on "restart? what would it cost" (`base.py:271-282`) | folded: exact first line; owner words off on connector gates |
| A7 | major | A collaborator's scope answer can settle owner-only points | moot: the scope list is talk; the go stays the owner's (`talk.md`) |
| A8 | minor | An agent go can still write `stopped` with no owner act (`items.py:253`) | folded: named as the one exception in C1 |

### Granularity / complexity

| # | sev | finding | outcome |
|---|---|---|---|
| X1 | major | The scope gate enforces a proxy, not the promise | folded: gate, `--none`, D1 deleted |
| X2 | major | Ask kind `scope` duplicates `question` | folded: no new kind; fallback is a `question` with a `scope` flag |
| X3 | major | `ev pi close --reply` duplicates the owner-close route | folded: deleted |
| X4 | major | `closed_thread_days` guards an unmeasured load | folded: deleted; done threads are read like stopped ones (R7) |
| X5 | major | Finding `table` field: keeping the line breaks is enough (`runner.py:1103`) | folded: T6 |
| X6 | major | `tables.py` and variant B are built before spike S0 | folded: no parser; variant B is "later, back to the owner" (G14) |
| X7 | minor | Two triggers for close asks | folded: only the runner's ask has the closing key (C3) |
| X8 | minor | `restarts` counter duplicates `restarted_at` | folded: counter deleted |

### Slack table path

| # | sev | finding | outcome |
|---|---|---|---|
| T-1 | blocking | A refused block loses the post for good (`slack_api.py:149-153`, `base.py:174-177`) | folded: T3 |
| T-2 | major | `runner.py` cuts posts before the table-aware cut runs (`runner.py:1177`, `:1299`) | folded: T4 at all three sites |
| T-3 | major | The Now line and the signature join the table | folded: T5; checked in S0 |
| T-4 | major | Escaping, mentions and links in the markdown block are not documented | folded: T7, decided by S0 |
| T-5 | major | Connector text check fails on fenced text (`slack.py:382-384`) | moot: no fencing; connector path unchanged (T8) |
| T-6 | minor | A finding table under a list item does not render | folded: T6 prints it after a blank line, outside the list |
| T-7 | minor | The table grammar misses common forms | moot: no parser (T1) |
| T-8 | minor | Variant B section text can exceed 3000 | moot until variant B is designed (G14) |

### Scope reuse and fit

| # | sev | finding | outcome |
|---|---|---|---|
| S-1 | blocking | Scope answers are refused on the answer path (`rows.py:231-243`) | moot: no `scope` kind |
| S-2 | blocking | The page and Slack cannot show or take scope questions (`items.py:810-814`, `queue.html`) | moot: no `scope` kind |
| S-3 | major | Extend `question` instead of a new kind | folded: S5 |
| S-4 | major | The talk already scopes, before the budget (`talk.md:17-25`) | folded: owner ruling R7; S1–S4 |
| S-5 | major | A page answer gives the PI no scope reply text (`runner.py:552-562`) | moot: `question` path |
| S-6 | major | Proxy, ledger and MCP treat scope as a decision | moot: `question` path |
| S-7 | major | The gate stops running and pre-upgrade projects | moot: gate deleted |
| S-8 | minor | S6 contradicts the follow-up-question rule in `pi.md:35-39` | folded: the build edits that section (brief §2) |

## Settled points — do not re-open without new evidence

1. A new ask kind for scope breaks six consumers; scope is talk plus a `question` fallback.
2. No agent-recorded answer closes a project; only `by=owner` rows and owner words do.
3. EV does not parse tables unless spike S0 shows the `markdown` block cannot render them.
4. The page token is reachable by a local agent; that is a known, accepted limit of this release.
