# Spike S0 — does Slack's `markdown` block render tables for the EV bot?

Run 2026-12-08 by the lead. One `chat.postMessage` with the bot token to the gate channel
`C0CP36Z9R2P`, message ts `1796661426.578659` (a top-level bot post; EV ignores its own bot
messages). Payload: `text` = a short fallback, `blocks = [{"type": "markdown", "text": <body>}]`.
Then one `conversations.history` read of that message. The script was a scratch file outside the
repo; the body is quoted below so the run can be repeated.

Body: a bold line; `A & B, 1 < 2, 3 > 2`; `A &amp; B, 1 &lt; 2`; a mention `<@U…>`; a Slack link
`<https://example.com|slack label>`; a Markdown link; `*italic*` and a code span; a 3-column table
with `---:` alignment; a blank line and a sentence; a second 2-column table with the lines
`Now: running.` and `Posted by EV test` straight after its last row (no blank line).

## Result (strong: read back from Slack's stored message)

| question | answer | evidence |
|---|---|---|
| Does a Markdown table become a real Slack table? | yes | stored blocks are `rich_text, table, rich_text, table`; rows and cells match |
| Two tables in one message? | yes | two `table` blocks stored, post `ok: true` |
| Column alignment (`---:`)? | kept | `column_settings: [{}, {align: right}, {align: right}]` |
| `**bold**`, `*italic*`, code span, Markdown link? | rendered natively | styles `bold`, `italic`, `code`; a `link` element |
| Raw `&`, `<`, `>`? | shown as written | `A & B, 1 < 2, 3 > 2` |
| HTML entities (`&amp;`, `&lt;`)? | decoded to the literal character | `A & B, 1 < 2` |
| `<@U…>` and `<url\|label>` written raw? | live: a `user` element and a `link` element | so raw agent text can ping people |
| A plain line straight after a table row? | **it becomes a table row** | the second table has rows `["Now: running.", " "]` and `["Posted by EV test", " "]` |
| What does a read return as `text`? | the fallback `text`, not the block content | `"EV table test (spike S0). Fallback text."` |

Not tested: what the Slack app shows on screen (the stored `table` blocks are Slack's own table
element); whether `&lt;@U…&gt;` stays literal (inferred from `1 &lt; 2` → literal `<`).

## Decisions for the build

1. **Variant A.** `SlackViaApi._post` sends one `markdown` block. EV has no table parser.
2. **Block text = `escape(text)`** (the same three escapes as today), with **no** `mrkdwn()`
   conversion: the block reads Markdown itself, and the escapes keep today's rule that agent text
   cannot ping or link through Slack's `<…>` syntax. `text` (fallback) stays `escape(mrkdwn(text))`.
3. **T5 is required:** a blank line must precede the "Now:" line and the signature when the body
   ends with a table row.
4. A blocks post reads back with the fallback `text`. On the API path EV drops its own posts by
   bot id, so nothing depends on that text.
