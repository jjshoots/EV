# e261208 owner control — EV 0.4.4

Design and build record of EV 0.4.4. Owner asks (2026-12-08): EV cannot close a project; a closed
project can restart; results print as tables in Slack; EV clears unknowns with the owner before the
work starts; EV reads and sends files in its Slack threads.

**State: built, tests green, shipped as 0.4.4.** Not yet checked on a real project in Slack.

| file | what |
|---|---|
| `docs/00_design.md` | contracts (close, restart, tables, scope, files), rulings R1–R9 |
| `docs/01_design_review.md` | design review ledger and settled points |
| `docs/02_build_brief.md` | the build brief |
| `docs/03_spike_s0.md` | real Slack test of the `markdown` block |
| `docs/04_build_review.md` | gates, findings fixed, known limits |

How the owner uses it: type `close` or `stop` alone on the first line of a thread message to close;
`restart` (plus what is next on the lines below) to restart, or `ev restart <project>`; agents may
write Markdown tables; attach files in the thread, and the agent sends files with `ev pi upload`.

Next: run one real project end to end and check the five behaviours; rule on the file defaults.
