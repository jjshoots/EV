# Claude Code facts for the chat and for context care

Read from the official documentation by a helper on 2026-12-02. The lead did not open the pages. These features change often: check again before a build.

Findings from the official docs (code.claude.com, fetched 2026-12-02). Where a doc is silent I say "not documented."

A1. Talking to a session
- `claude -p --resume <id> "msg" --output-format stream-json --verbose` or `--continue` works. `--input-format stream-json` exists, but I could not confirm the stdin message schema. Use the SDK for that. https://code.claude.com/docs/en/headless , https://code.claude.com/docs/en/cli-reference
- SDK: `resume` option, plus streaming input (`ClaudeSDKClient.query()` or an async-generator prompt). https://code.claude.com/docs/en/agent-sdk/sessions , https://code.claude.com/docs/en/agent-sdk/streaming-input
- Remote Control connects claude.ai or the mobile app to a local session. No API for your server is documented. https://code.claude.com/docs/en/remote-control
- Cross-session messaging (v2.1.224+) uses the `SendMessage` and `ListAgents` tools and `/list-agents`. Same-machine delivery uses an inbox socket exported as `CLAUDE_CODE_MESSAGING_SOCKET` with `CLAUDE_CODE_MESSAGING_TOKEN`. The socket accepts an auth line `{"type":"auth","token":"..."}`. The message body format beyond that is not documented. `-p` sessions bind the socket unless `--bare`. For an unattended worker, set `crossSessionInbound: "accept"` in `--settings`. Slash commands in messages arrive as plain text and do not run. https://code.claude.com/docs/en/cross-session-messaging
- Hooks: UserPromptSubmit (`prompt`; can block; `additionalContext`). Stop (`last_assistant_message`; exit 2 or `decision: "block"` keeps the conversation going; `additionalContext`). SessionStart (`source`: startup, resume, clear, compact, fork; `additionalContext`, `initialUserMessage`). No hook is documented as delivering a queued message. Stop-with-block is the nearest turn-boundary injection. https://code.claude.com/docs/en/hooks

A2. Conflicts and fork
- Resuming one session from two terminals or two `-p` runs writes to one transcript. Later resumes can lose messages from one of them. The docs say to add `--fork-session` to each command. https://code.claude.com/docs/en/sessions
- `--fork-session` with `--resume` or `--continue` gives a new session ID and leaves the original unchanged. SDK equivalents are `forkSession` and `fork_session`.
- `--session-id <uuid>` lets you choose the ID up front.
- If the target is a running background session, `claude -p --resume` sends the prompt to it and attaches. With output-reading flags such as `--output-format json`, it sends nothing and exits 1.

A3. Queueing into a busy session
- SDK streaming input: a message sent during tool calls reaches Claude after those calls finish. If the turn ends first, a new turn starts. https://code.claude.com/docs/en/agent-sdk/streaming-input
- Queued messages carry across `--max-turns` limits. Other raw stdin cases are not documented.

A4. Permissions for a headless resumed session
- With nothing setting a mode, `-p` runs start in Manual mode (v2.1.302+), which denies prompts. Options: `--allowedTools "Read,Edit,Bash"`, `--permission-mode acceptEdits|dontAsk|auto`, `--permission-prompts none`, or `--permission-prompt-tool`.
- `-p --resume` does not restore the old permission mode, except plan mode. https://code.claude.com/docs/en/headless , https://code.claude.com/docs/en/sessions#permission-mode-on-resume

B5. Context fullness
- Use the status line field `context_window.used_percentage`. It is computed from input_tokens + cache_creation_input_tokens + cache_read_input_tokens of the last API call, against the full window. Related fields: `context_window.total_input_tokens`, `context_window.context_window_size`, `context_window.current_usage` (null after /compact). https://code.claude.com/docs/en/statusline
- `/context` gives an interactive breakdown. `-p --output-format json` reports usage and cost. Transcript JSONL usage fields exist, but the entry format is internal and may change.

B6. Compaction under program control
- `/compact [instructions]` is documented for interactive use. Sending `/compact` through `-p` or stream-json is not documented.
- PreCompact: matcher `manual` or `auto`. Input fields are `trigger` and `custom_instructions` (null for auto). Exit-0 stdout becomes summary instructions (capped at 10,000 characters). Exit 2 or `decision: "block"` blocks it. A hook cannot make the agent write a file. The hook command can write the file itself from `transcript_path`.
- PostCompact: input `trigger` and `compact_summary`. It cannot block.
- SessionStart with source `compact` can inject `additionalContext` after compaction.
- Agent-initiated compaction is not documented. https://code.claude.com/docs/en/hooks , https://code.claude.com/docs/en/context-window

B7. Auto-compact threshold
- Env var `CLAUDE_CODE_AUTO_COMPACT_WINDOW=<tokens>`. It takes precedence over `--autocompact <auto|tokens>`, `/autocompact`, and the `autoCompactWindow` settings key. Minimum 100K.
- On 1M models the default is `auto`, which is 400K and compacts near 367K used. `-p` and SDK sessions also default to `auto`. `/autocompact 1M` restores the full window. `CLAUDE_CODE_DISABLE_1M_CONTEXT=1` caps at 200K. `DISABLE_COMPACT` disables compaction. https://code.claude.com/docs/en/model-config

B8. Hand-off file versus compact in place
- No recommended pattern for long autonomous runs is documented. The documented tools are `/clear` between unrelated tasks, `/compact <focus>`, subagents for large reads, `--fork-session`, and the SessionStart hook. https://code.claude.com/docs/en/context-window , https://code.claude.com/docs/en/sessions

Gaps to verify by testing: the `--input-format stream-json` schema, the inbox socket's message format, and whether `/compact` works under `-p`.


# Part 2: plugin packaging, Agent SDK, headless connectors (same day, same caveats)

Sources are the docs pages cited inline. Items marked "not documented" were not found on the pages I read.

**A. Plugin packaging**

1. **Layout** (repo root is the plugin; `marketplace.json` points at it):
```
.claude-plugin/plugin.json
.claude-plugin/marketplace.json
skills/  commands/  hooks/  bin/  scripts/
```
- `plugin.json`: only `name` is required (kebab-case). Minimal: `{"name": "my-tool", "version": "0.1.0", "description": "..."}`
- `marketplace.json`: required `name`, `owner` (with `owner.name`), `plugins` (each entry needs `name` and `source`). Minimal: `{"name": "my-tool-market", "owner": {"name": "you"}, "plugins": [{"name": "my-tool", "source": "./"}]}`
- Keep the entry name equal to the `plugin.json` name. Avoid reserved names (for example `claude-*`, `anthropic-*`, `claude-plugins-official`).
- `"source": "./"` is documented for a plugin at the marketplace root ([marketplace reference](https://code.claude.com/docs/en/plugins/marketplace-reference.md)). Validate it before publishing.
- **Private repo:** supported. No token field exists. Users need git access on their machine: SSH key, or `gh auth login` then `gh auth setup-git`. Background auto-update needs a stored credential; `GITHUB_TOKEN` alone does not authenticate it. Users without an SSH key set `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` ([host guide](https://code.claude.com/docs/en/plugins/host-marketplace.md)).

2. **Locations:** `skills/<name>/SKILL.md`, `commands/*.md`, `hooks/hooks.json`, `bin/` (added to the Bash PATH). Scripts can live anywhere in the plugin ([manifest reference](https://code.claude.com/docs/en/plugins/manifest-reference.md)).
- `${CLAUDE_PLUGIN_ROOT}` works in hook commands, MCP and LSP config, and skill/agent Markdown bodies. It is not set in the Bash tool environment.
- `${CLAUDE_PLUGIN_DATA}` exists: `~/.claude/plugins/data/<id>/`, kept across plugin updates, deleted on uninstall unless `--keep-data`.

3. **Yes.** `userConfig` in `plugin.json`, prompted when the plugin is enabled. Fields: `type` (string, number, boolean, directory, file), `title`, `description` (required); optional `required`, `default`, `options`, `multiple`, `sensitive`, `min`, `max`. Sensitive values go to the secure store. Reference them as `${user_config.KEY}` in MCP/LSP config and skill/agent content, or as `CLAUDE_PLUGIN_OPTION_<KEY>` in hook environments.
```json
"userConfig": {"api_token": {"type": "string", "title": "API token", "description": "Token", "sensitive": true}}
```

4. `claude plugin validate ./my-tool` (add `--strict` to fail on warnings). Local testing: `claude --plugin-dir ./my-tool`, or add the local marketplace with `claude plugin marketplace add ./my-marketplace` and install `my-tool@my-marketplace`. Run `/reload-plugins` to pick up edits ([marketplace guide](https://code.claude.com/docs/en/plugins/create-marketplace.md)).

**B. Agent SDK (Python)**

5. Package `claude-agent-sdk`; import from `claude_agent_sdk`. Minimum Python version: not documented on the pages I read. The Claude Code binary is bundled ([agent loop](https://code.claude.com/docs/en/agent-sdk/agent-loop.md)).
- **Auth:** the quickstart uses an API key. The [overview](https://code.claude.com/docs/en/agent-sdk/overview.md) says: "Unless previously approved, Anthropic does not allow third party developers to offer claude.ai login or rate limits for their products, including agents built on the Claude Agent SDK." Subscription login with the SDK is not documented. Use `ANTHROPIC_API_KEY` unless Anthropic confirms otherwise for your use.

6. Minimal sketch:
```python
opts = ClaudeAgentOptions(cwd="/path/to/project", allowed_tools=["Read", "Grep"],
    permission_mode="default",
    system_prompt={"type": "preset", "preset": "claude_code", "append": "Your rules."},
    setting_sources=["project"], resume=saved_id)  # saved_id from an earlier run
async with ClaudeSDKClient(options=opts) as client:
    await client.query("first"); async for m in client.receive_response(): ...
```
- Session ID: read `ResultMessage.session_id`. The `session_id` option must be a UUID and cannot be combined with `resume` unless `fork_session` is set ([sessions](https://code.claude.com/docs/en/agent-sdk/sessions.md)).
- Second message during a running turn: the agent loop page mentions queued mid-loop input in streaming mode, but I did not confirm the exact Python call. The documented fallback is `interrupt()`, drain with `receive_response()`, then `query()`. ([python](https://code.claude.com/docs/en/agent-sdk/python.md))
- Resume in a new process: `resume=<id>` works on the same machine while the transcript exists under `~/.claude/projects/`.
- Usage: `ResultMessage.usage` (`input_tokens`, `output_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`) covers the main loop only. `model_usage` includes subagents. A direct "context fill" field is not documented.

7. Send `/compact` as a prompt string. The argument form (`/compact <instructions>`) is not documented. The boundary is a `SystemMessage` with `subtype == "compact_boundary"` ([agent loop](https://code.claude.com/docs/en/agent-sdk/agent-loop.md)).

8. `cwd` sets the working directory. `add_dirs` adds directories. Deny rules go in `disallowed_tools`, which accepts scoped rules such as `"Edit(/secrets/**)"` (`/` is relative to the working directory, `//` is absolute) and `"Bash(rm *)"`. Deny rules run before the permission mode. `can_use_tool` runs only when no earlier step decides, so use a `PreToolUse` hook to check auto-approved calls ([permissions](https://code.claude.com/docs/en/agent-sdk/permissions.md)). Hooks can be passed in code as `hooks={...}`. This is not an OS sandbox.

9. `mcp_servers` accepts a dict, path, or string. In-process servers use `create_sdk_mcp_server`. Per [MCP docs](https://code.claude.com/docs/en/mcp.md), claude.ai connectors rank above plugin servers in `claude -p` and Agent SDK sessions. They must be enabled in claude.ai, and OAuth cannot run in `-p` or SDK runs, so sign in first from an interactive `/mcp`. Confirm in the `system/init` event's `mcp_servers`.

**C. Headless**

10. Yes, per the same MCP docs. Allow them with a glob: `--allowedTools "mcp__<server>__*"`. Allow rules accept globs after a literal `mcp__<server>__` prefix ([permissions](https://code.claude.com/docs/en/agent-sdk/permissions.md)). The exact connector server key is not documented. Read it from the `system/init` event (`--output-format stream-json --verbose`). Do not use `--bare`, which skips everything except `--mcp-config` servers. `--permission-mode dontAsk` denies anything not allowed, and connectors your organization set to `ask` are denied ([headless](https://code.claude.com/docs/en/headless.md)).

## Lead decision from part 2

The documentation does not say the Agent SDK can use a Claude Code subscription login; it points to an API key. So the runner drives the installed `claude` CLI in headless mode (`claude -p --resume <id> --output-format stream-json`), which the lead tested on 2026-12-02 (including `/compact <instructions>`). The driver is one interface so an SDK driver can replace it.
