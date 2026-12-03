---
description: Set up EV: choose the repos it may work in and the gates it reads
argument-hint: "[--show]"
allowed-tools: Bash
---

Set up EV. Never invent a value the user did not give. Ask in the conversation.

If the user asked for `--show`, run `"${CLAUDE_PLUGIN_ROOT}/bin/ev" init --show` with the Bash tool, show the output as it is, and stop.

Otherwise ask for these, one group at a time:

1. The repos EV may work in. Each is an absolute path. Each must be a git work tree.
2. The gates. For a Slack gate: the channel, the mention text, the owner's Slack user id, and whether EV may post there. The default is no.
3. Optional: the path of the decision skill, the default budget in dollars, and the model.

Then run `"${CLAUDE_PLUGIN_ROOT}/bin/ev" init` with the Bash tool. Use these flags:

- `--repo PATH` (repeat it for each repo)
- `--slack-channel`, `--slack-mention`, `--slack-owner-id`
- `--slack-post` (only if the user said yes)
- `--decision-skill`, `--budget`, `--model` (only if the user gave them)

Then run `"${CLAUDE_PLUGIN_ROOT}/bin/ev" doctor` and report each check, with its result, in plain words. If a check fails, say what to fix.
