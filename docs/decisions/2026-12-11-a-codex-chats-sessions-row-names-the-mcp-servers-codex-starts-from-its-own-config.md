# A Codex chat's Sessions tab row names the MCP servers Codex starts from its own config

Summary: On the Sessions tab a Codex runtime's session row names, under the session's name, the MCP servers Codex starts from its own `config.toml` layers (and the `CODEX_CONFIG` the runtime gets) beside Kiro Crew's; past 32 names it says how many more, a runtime that starts none shows no line, and the row's memory and process figures already count them.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-11

## Decision

On the Sessions tab, the row of a session on a Codex runtime names, in a line under the session's name, the MCP servers Codex starts from its own configuration for that runtime (the user's `config.toml`, the project `.codex/config.toml` layers Codex trusts, and the `CODEX_CONFIG` the runtime gets), beside the servers Kiro Crew mounts; past 32 names the line ends with how many more there are, a runtime that starts none shows no line, and the row's memory and process figures already include those servers.

## Why

- These servers are often the largest per-session memory cost of a Codex chat, and nothing on the dashboard said they exist or where they come from.
- Names only, read from the config files the runtime starts from; no command line is read, so the row cannot show per-server memory.
- Not chosen here: a setting to skip those servers for ordinary chats. It is the same choice on every harness, which is tracked on its own issue and needs a design sign-off from a maintainer.
- Not chosen: placing the names in the memory breakdown, which groups by category, not by session.

## Evidence

- Maintainer decision: https://github.com/kirodotdev/KiroCrew/issues/23522#issuecomment-7607594346
- Issue: https://github.com/kirodotdev/KiroCrew/issues/23522
