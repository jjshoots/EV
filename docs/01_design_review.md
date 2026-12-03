# Design review of `00_design.md` v1 (2026-12-02)

`/fanout-design-review` on the design document, adapted as `/architect` Phase 4 says. Pre-pass tools do not apply to markdown; reviewers got the repo facts of section 2.

**How it ran.** 8 lenses on Opus (contract, granularity, extensibility, complexity, semantics, reuse, security, liveness). The refuter wave did not run: the lead agent failed on a network error (HTTP 403 from the API gateway) while starting it. The architect took the lens findings as filed, read each against the design, and judged them by hand. So no finding here was refuted by an independent agent. Raw: `review_raw/lens_*.md`, `review_raw/groups_wave1.md`.

| Lens | Filed (blocking / major / minor) | Taken | Not taken |
|---|---|---|---|
| contract | 1 / 6 / 1 | 8 | 0 |
| granularity | 0 / 6 / 2 | 7 | 1 (Linear stub is dead code: kept, the owner asked for the seam) |
| extensibility | 0 / 6 / 2 | 6 | 2 (gate kind-to-class map: left to the build brief; Linear stub) |
| complexity | 0 / 8 / 0 | 8 | 0 |
| semantics | 3 / 5 / 0 | 8 | 0 |
| reuse | 0 / 5 / 3 | 6 | 2 (`CLAUDE_PLUGIN_DATA` as the state dir: no, state must outlive an uninstall; `check_page.py`: port it, said in the brief) |
| security | 3 / 5 / 0 | 8 | 0 |
| liveness | 3 / 5 / 0 | 8 | 0 |

Many findings repeat across lenses. By unit, what survived and where it went (all in section 9 of the design, v2):

| Unit | Severity | What | Edit |
|---|---|---|---|
| K1, R4, G5 | blocking | A pick-less intake ask is a bad line under the ported rules and makes every read fail; the table named the unchecked writer | `ASK_NEED` drops `pick`; intake fields defined; writer is `asks.add` |
| S2, L1, L5, C5, K7, L6 | blocking | "Delivered" counted failed or refused turns; a kill mid-turn caused a second send into one session | Start and end rows; delivered = end row ok; refused send writes nothing; chat ids captured before send |
| S3, X2 | blocking | The owner's identity came from model output that read untrusted text | Facts come from tool result events parsed in code; fail closed |
| X1, E4, S6, X8 | blocking | One-shot calls that read untrusted text had send tools and PI tools; a PI inherited the owner's connectors and settings | Four fixed option sets; strict empty MCP for a PI; server key learned at init |
| X3, C8 | blocking | A non-owner reply could reach a PI as the owner's steering | Feedback file; only owner replies become chat |
| L2, S8 | blocking | Two-row steps under separate locks; start not idempotent | One locked call per step; session id before start |
| L3 | blocking | Two runners at once | `runner.lock` |
| L4, C1, C2, C6, C7, L7, L8 | major | Lock order; tick join; care multi-send; repeated runner asks; stale or missing status; silent stall | Runner section of 9 |
| C3, C4 | major | Floor order; proxy call retried each tick | `route` and `pick` split; one pick row per ask |
| K2, K3, E2, G1, G2, K5, E3, E1, G4, E5 | major | Writers contradict the import graph; driver and post signatures too thin | Signatures and import rule in 9 |
| K4, R3, S4 | major | `via` missing from `end_ask`; short reply to an interrupt | `via` added; one question back |
| X4, X5, X6, X7 | major | A PI could name any project, write grants, end any ask; any local process could post an answer | `ev pi` with project token; page token; stated as limits |
| R5, S5, S7 | major | The CLI's own compact can fire mid-turn; token count could be a subagent's | PreCompact hook and rolling hand-off; main-loop usage |
| G6, R1 | major | The active-agents count lost its owner | `spend.agents` stays |

No lens was miscalibrated for a document: every lens had findings that changed the design.

Input on the open rows: reviewers showed that O3 (post as the owner) and O4 raise the cost of an injection, because a read call with send tools would post as the owner. The fix (read calls have read tools only) is in. The owner then ruled O1 to O4 (D11 to D14).
