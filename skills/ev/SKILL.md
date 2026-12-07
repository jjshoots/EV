---
name: ev
description: Use when the user asks what EV is doing, wants to add a research item, asks how to answer an ask, or when a question needs long research that EV should run instead of this session.
---

# EV

EV runs research projects with headless agents. It shows the owner only the decisions that need them.

## Words

- Owner: the person who installs EV and decides.
- Item: one request for research, before it is accepted. Example: "Tide tables".
- Project: one accepted item. It has one repo, one budget and one PI.
- PI: the agent that runs one project. It is a headless Claude Code session.
- Ask: one thing that needs a decision.
- Finding: one result of a project, one line, with its source.
- Gate: a place items come from, such as a Slack channel or a Claude session. Manual entry always works.
- Runner: the program that moves everything. It is code. It holds no model context.
- Proxy: one short model call that applies the owner's decision skill to one ask.

## Commands

- `/ev:init` sets up the repos and the gates.
- `/ev:start` starts the runner and the page server.
- `/ev:stop` stops them.
- `/ev:status` shows what EV is doing.
- `/ev:item` adds a research item.

## The `ev` program

- `ev status` shows the runner, the projects and the live asks.
- `ev item add --text "..."` adds an item. Example: "Bridge loads".
- `ev ask check` checks an ask file before it is sent.
- `ev spend check` shows the spend against the budget.
- `ev doctor` checks the setup.
- `ev restart <project> --text "..."` restarts a done or stopped project. Only the owner runs it.

## Hand research to EV from this session

EV gives every session five tools: `ev_request`, `ev_status`, `ev_reply`, `ev_findings` and `ev_asks`.

Call `ev_request` and do not do the research yourself when one of these is true:

- The question needs long work in a repo: many steps, experiments, or more than this turn can hold.
- The work can spend money on paid API calls. The owner must set a budget first.
- The user asks to "give this to EV" or to "start a research project".

Do the work yourself when you can answer it now with a few reads or one short command.

How to call it:

- `question`: one clear research question. Example: "Is the north pier tide table still right after the dredging?"
- `repo`: the absolute path of the repo to work in. It must be a repo the owner named at `/ev:init`.
- `why`: why it matters and what is known so far. The owner reads it.
- `budget_usd`: a proposed budget. The owner sets the real one.

After the call:

- Tell the user the item id and that it waits for the owner to accept it on EV's page.
- Do not wait for the result in the same turn. Do not poll in a loop. The research can take hours.
- In a later turn, call `ev_status` with the item id. When it says done, call `ev_findings`.
- `ev_asks` shows the asks that wait for the owner. It only reads.

## Follow-up questions

EV or its agent can ask one free-text question about a request. Example: "Which pier does the request mean: north or south?"

When you made the request with `ev_request`:

- Call `ev_status` with the item id. Read `questions`: each has `ask_id`, `question` and `why`.
- If you know the answer from the user or from the repo, call `ev_reply` with the `ask_id` and the `text`. If you do not know, ask the user first. Do not guess.
- `ev_reply` answers only a follow-up question of a request that a Claude session made. It cannot answer a decision, and it cannot accept a request.
- `ev_status` also returns `updates` and a `cursor`. Pass the cursor as `since` at the next call to get only what is new.

When you are a PI (an agent that EV runs):

- Ask a follow-up question when a missing fact would change the plan and you cannot find it in the repo. Do not guess the fact.
- Do not ask what you can find or decide yourself. Ask one question at a time.
- Run `ev pi question --ask "<question>" --why "<what the answer changes>"`. Then end the turn with status `waiting`.

## State

State lives in the state dir. That is `$EV_HOME`, and the default is `.ev` in the home folder. State never lives in a repo.

## Rules

- Never answer a decision for the owner. The owner answers on the page or in the gate. A follow-up question of your own request is the one thing you may answer, with `ev_reply`. No tool accepts your own request, and you must not look for another way to accept it.
- Never edit a state file by hand. Use the `ev` commands.
- Nothing starts until the owner accepts the intake ask.
- Only the owner closes or restarts a project: on the page, or with the word `close`, `stop` or `restart` alone on the first line of a thread message. An agent that thinks the work is done asks.
- To answer an ask, tell the owner to open the page that `ev status` prints.
