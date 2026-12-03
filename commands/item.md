---
description: Add a research item by hand
argument-hint: "<what to research>"
allowed-tools: Bash
---

The request text is: $ARGUMENTS

If the text is empty, ask the user for it and wait.

Otherwise run `"${CLAUDE_PLUGIN_ROOT}/bin/ev" item add --text "<the text>"` with the Bash tool. Pass the text as one quoted argument. Escape any quote marks inside it. Show the output as it is.

Tell the user that the item becomes an intake ask on the page. Nothing starts until the owner accepts it.
